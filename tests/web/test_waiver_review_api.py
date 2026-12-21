"""Tests for the read-only waiver review page API (GIQ web review P3).

All Sleeper HTTP, projection and replay I/O is patched or written to tmp_path;
nothing hits the network. Reuses the synthetic league from test_my_week_api.
"""

from __future__ import annotations

import csv
from contextlib import ExitStack
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from tests.test_my_week_api import (
    LEAGUE_ID,
    USER_ID,
    SEASON,
    WEEK,
    _LEAGUE,
    _ROSTERS,
    _patch_all,
)
from web.api.main import app
from web.api.routers import waiver_review as wr

client = TestClient(app)
MOD = "web.api.routers.waiver_review"


@pytest.fixture(autouse=True)
def clear_cache() -> Any:
    import web.api.routers.sleeper_user as su

    su._CACHE.clear()
    yield
    su._CACHE.clear()


def _faab_league() -> Dict[str, Any]:
    league = dict(_LEAGUE)
    league["settings"] = {"waiver_type": 2, "waiver_budget": 100}
    return league


def _faab_rosters() -> List[Dict[str, Any]]:
    rosters = [dict(r) for r in _ROSTERS]
    rosters[0]["settings"] = {"waiver_budget_used": 30}
    rosters[1]["settings"] = {"waiver_budget_used": 5}
    return rosters


_USERS = [
    {"user_id": USER_ID, "display_name": "Gforceee"},
    {"user_id": "OTHER_OWNER", "display_name": "Rival"},
]

_TX = [
    {
        "type": "waiver",
        "status": "complete",
        "roster_ids": [2],
        "adds": {"X": 2},
        "settings": {"waiver_bid": 12},
    },
    {
        "type": "waiver",
        "status": "complete",
        "roster_ids": [1],
        "adds": {"Y": 1},
        "settings": {"waiver_bid": 4},
    },
    {
        "type": "waiver",
        "status": "failed",
        "roster_ids": [1],
        "adds": {"Z": 1},
        "settings": {"waiver_bid": 50},
    },
]


def _get(
    path: str = "",
    params: Optional[Dict[str, Any]] = None,
    league: Optional[Dict[str, Any]] = None,
    rosters: Optional[List[Dict[str, Any]]] = None,
    tx: Any = None,
    **kw: Any,
):
    merged = {"user_id": USER_ID, "season": SEASON, "week": WEEK}
    merged.update(params or {})
    with ExitStack() as st:
        for cm in _patch_all(league=league, **kw):
            st.enter_context(cm)
        if rosters is not None:
            st.enter_context(
                patch(
                    "web.api.routers.sleeper_user.get_league_rosters",
                    return_value=rosters,
                )
            )
        st.enter_context(
            patch("web.api.routers.sleeper_user.get_league_users", return_value=_USERS)
        )
        st.enter_context(
            patch(
                f"{MOD}.fetch_sleeper_json",
                side_effect=lambda url, timeout=None: [] if tx is None else tx,
            )
        )
        return client.get(f"/api/league/{LEAGUE_ID}/waiver-review{path}", params=merged)


class TestClaimTable:
    def test_rows_use_the_shared_weekly_ranking(self):
        data = _get().json()
        assert data["mode"] == "weekly"
        names = [c["add"]["player_name"] for c in data["claims"]]
        assert names == ["Jordan Love", "Rachaad White", "Romeo Doubs"]
        assert [c["priority"] for c in data["claims"]] == [1, 2, 3]
        assert "never files" in data["review_only_note"]

    def test_lineup_gain_is_best_lineup_delta_after_the_drop(self):
        claims = {c["add"]["player_name"]: c for c in _get().json()["claims"]}
        assert claims["Jordan Love"]["lineup_gain"] == pytest.approx(0.0)
        assert claims["Rachaad White"]["lineup_gain"] == pytest.approx(8.0)
        assert claims["Romeo Doubs"]["lineup_gain"] == pytest.approx(1.0)
        drop = claims["Rachaad White"]["drop"]
        assert drop["player_name"] == "Garrett Wilson"
        assert claims["Rachaad White"]["drop_reason"] == "weakest_bench"

    def test_shared_drop_and_conditional_order(self):
        data = _get().json()
        assert data["shared_drops"][0]["priorities"] == [1, 2, 3]
        assert data["claims"][0]["conditional_note"] is None
        assert "#1, #2" in data["claims"][2]["conditional_note"]

    def test_open_roster_spot_needs_no_drop(self):
        league = dict(_LEAGUE)
        league["roster_positions"] = list(_LEAGUE["roster_positions"]) + ["BN"] * 3
        c = _get(league=league).json()["claims"][1]
        assert c["drop"] is None and c["drop_reason"] == "open_roster_spot"

    def test_unvalidated_fields_are_explicitly_unavailable(self):
        data = _get().json()
        c = data["claims"][0]
        assert c["bid"]["state"] == "not_applicable"  # not a FAAB league
        assert c["bid"]["amount"] is None
        assert c["confidence"]["available"] is False
        assert c["competition"]["available"] is False
        assert data["win_probability"]["available"] is False
        assert c["add"]["ceiling"] == pytest.approx(30.8)

    def test_faab_league_pricing_unavailable_and_room_bids_observed(self):
        data = _get(league=_faab_league(), rosters=_faab_rosters(), tx=_TX).json()
        assert data["budget"] == {
            "waiver_type": "faab",
            "faab_budget": 100,
            "faab_used": 30,
            "faab_left": 70,
            "waiver_priority": None,
        }
        assert data["claims"][0]["bid"]["state"] == "unavailable"
        room = data["room_bids"]
        assert room["available"] is True
        # Two winning bids per week x 10 weeks; failed claims never count.
        assert room["n"] == 20 and room["median"] == pytest.approx(8.0)
        assert "not a bid recommendation" in room["label"]
        me = next(t for t in data["teams"] if t["is_me"])
        assert me["faab_left"] == 70

    def test_unreadable_transaction_log_is_unavailable_not_zero(self):
        data = _get(league=_faab_league(), rosters=_faab_rosters(), tx={}).json()
        assert data["room_bids"]["available"] is False
        assert data["room_bids"]["n"] == 0

    def test_transaction_history_has_a_total_time_budget(self):
        clock = {"t": 0.0}
        calls: List[Any] = []

        def slow(url: str, timeout: Any = None):
            calls.append(timeout)
            clock["t"] += 4.0  # each week's read takes 4 s
            return _TX

        with ExitStack() as st:
            st.enter_context(patch(f"{MOD}._clock", lambda: clock["t"]))
            st.enter_context(patch(f"{MOD}._TX_BUDGET_S", 10.0))
            for cm in _patch_all(league=_faab_league()):
                st.enter_context(cm)
            st.enter_context(
                patch(
                    "web.api.routers.sleeper_user.get_league_rosters",
                    return_value=_faab_rosters(),
                )
            )
            st.enter_context(
                patch(
                    "web.api.routers.sleeper_user.get_league_users",
                    return_value=_USERS,
                )
            )
            st.enter_context(patch(f"{MOD}.fetch_sleeper_json", side_effect=slow))
            data = client.get(
                f"/api/league/{LEAGUE_ID}/waiver-review",
                params={"user_id": USER_ID, "season": SEASON, "week": WEEK},
            ).json()
        # Stops once the budget is spent; never more than 10 weeks requested.
        assert len(calls) == 3
        # Each request's timeout fits inside what is left of the budget.
        assert all(t is not None and t <= 10.0 for t in calls)
        assert calls[-1] <= 2.0 + 1e-9
        assert data["claims"]  # the claim table still returns
        room = data["room_bids"]
        assert room["available"] is False and room["n"] == 0
        assert "time" in room["reason"]
        # FAAB left comes from roster settings, so it is still shown.
        me = next(t for t in data["teams"] if t["is_me"])
        assert me["faab_left"] == 70
        # The partial read is not cached as complete: a later, fast read
        # gets the full log.
        full = _get(league=_faab_league(), rosters=_faab_rosters(), tx=_TX).json()
        assert full["room_bids"]["available"] is True
        assert full["room_bids"]["n"] == 20

    def test_missing_board_is_unavailable(self):
        data = _get(weekly_df=None).json()
        assert data["mode"] == "unavailable"
        assert data["unavailable_reason"] == "weekly_board_missing"
        assert data["claims"] == []

    def test_user_not_in_league_is_404(self):
        assert _get(params={"user_id": "STRANGER"}).status_code == 404

    def test_router_exposes_no_write_methods(self):
        methods = {m for r in wr.router.routes for m in r.methods}
        assert methods == {"GET"}


class TestPlayerDetail:
    def test_detail_sections_and_unavailable_states(self):
        import pandas as pd

        log = pd.DataFrame(
            [
                {
                    "week": w,
                    "opponent": "DAL",
                    "targets": 3.0,
                    "carries": 12.0,
                    "receptions": 2.0,
                    "fantasy_points": 10.0,
                }
                for w in range(1, 12)
            ]
        )
        sched = pd.DataFrame(
            [
                {"week": 10, "home_team": "TB", "away_team": "NO"},
                {"week": 11, "home_team": "ATL", "away_team": "TB"},
                {"week": 9, "home_team": "TB", "away_team": "CAR"},
            ]
        )
        news = [
            {
                "title": "White gets the work",
                "source": "rss",
                "url": "https://x",
                "published_at": "2024-11-05T12:00:00Z",
            },
            {"title": "undated", "published_at": None},
        ]
        with (
            patch("src.game_archive.get_player_game_log", return_value=log),
            patch("src.game_archive._load_schedules", return_value=sched),
            patch("web.api.services.news_service.get_player_news", return_value=news),
        ):
            data = _get("/player/F2").json()
        assert [g["week"] for g in data["usage"]] == [5, 6, 7, 8, 9]
        assert [o["week"] for o in data["upcoming"]] == [10, 11]
        assert data["upcoming"][1] == {
            "week": 11,
            "opponent": "ATL",
            "home_away": "away",
        }
        assert len(data["news"]) == 1  # undated items are not shown
        assert data["expected_duration"]["available"] is False
        assert data["competing_roster_needs"]["available"] is False

    def test_no_gsis_id_says_why(self):
        import pandas as pd

        empty = pd.DataFrame(columns=["week", "home_team", "away_team"])
        with patch("src.game_archive._load_schedules", return_value=empty):
            data = _get("/player/S6").json()  # registry entry without gsis_id
        assert data["upcoming"] == [] and data["upcoming_unavailable"]
        assert data["usage"] == [] and "no NFL id" in data["usage_unavailable"]


# ---------------------------------------------------------------------------
# Private history
# ---------------------------------------------------------------------------

_HIST_COLS = [
    "league",
    "week",
    "priority",
    "add",
    "rec_source",
    "rec_verdict",
    "rec_rank",
    "model_bid",
    "model_bid_source",
    "record_generated_at",
    "agreed_bid",
    "agreed_drop",
    "edit_notes",
    "edited_by",
    "edit_reason",
    "claim_filed_at",
    "ledger_bid",
    "ledger_drop",
    "platform_bid",
    "platform_drop",
    "result",
    "result_detail",
    "rival_bids",
    "winner_bid",
]


def _hist_row(**kw: Any) -> Dict[str, Any]:
    row = {c: "" for c in _HIST_COLS}
    row.update(league="mantis", week="7")
    row.update({k: str(v) for k, v in kw.items()})
    return row


def _write_history(tmp_path, rows) -> None:
    d = tmp_path / f"season={SEASON}"
    d.mkdir(exist_ok=True)
    with (d / "decisions.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=_HIST_COLS)
        w.writeheader()
        w.writerows(rows)


_ROWS = [
    # Uncontested claim: archived advice, manager raised the bid, won alone.
    _hist_row(
        priority=1,
        add="Uncontested Guy",
        rec_source="archived",
        rec_verdict="STARTS",
        rec_rank=1,
        model_bid=3,
        agreed_bid=5,
        edited_by="manager",
        edit_reason="raised",
        platform_bid=5,
        claim_filed_at="2024-11-05T01:00Z",
        result="won",
    ),
    # Lost bid: rivals outbid us.
    _hist_row(
        priority=2,
        add="Lost Guy",
        rec_source="none",
        platform_bid=10,
        claim_filed_at="2024-11-05T01:01Z",
        result="lost to higher bid",
        rival_bids="25/12",
        winner_bid=25,
    ),
    # Invalidated fallback: the shared drop was used by claim 1.
    _hist_row(
        priority=3, add="Fallback Guy", platform_bid=2, result="invalidated fallback"
    ),
    # Unknown outcome: kept separate.
    _hist_row(
        priority=4,
        add="Pending Guy",
        ledger_bid=1,
        result="UNKNOWN (ledger last says PENDING)",
    ),
    # Another league's row never leaks.
    _hist_row(league="la_liga", add="Other League", result="won"),
]


def _history(
    tmp_path, cookie: Optional[str] = USER_ID, enabled: bool = True, users=_USERS
):
    _write_history(tmp_path, _ROWS)
    env = {wr.HISTORY_DIR_ENV: str(tmp_path)} if enabled else {}
    c = TestClient(app)
    if cookie:
        c.cookies.set("sleeper_user_id", cookie)
    with ExitStack() as st:
        st.enter_context(patch.dict("os.environ", env, clear=False))
        if not enabled:
            import os

            os.environ.pop(wr.HISTORY_DIR_ENV, None)
        for cm in _patch_all():
            st.enter_context(cm)
        st.enter_context(
            patch("web.api.routers.sleeper_user.get_league_users", return_value=users)
        )
        return c.get(
            f"/api/league/{LEAGUE_ID}/waiver-review/history",
            params={"user_id": USER_ID, "season": SEASON},
        )


class TestHistory:
    def test_separates_stages_and_unknown_outcomes(self, tmp_path):
        data = _history(tmp_path).json()
        assert data["available"] is True
        by = {r["add"]: r for r in data["decisions"]}
        assert set(by) == {"Uncontested Guy", "Lost Guy", "Fallback Guy"}
        assert [r["add"] for r in data["unknown_outcomes"]] == ["Pending Guy"]

        u = by["Uncontested Guy"]
        assert u["outcome_kind"] == "won_uncontested"
        assert u["original_advice"]["model_bid"] == 3
        assert u["manager_edit"]["bid"] == 5
        assert u["submitted"]["bid"] == 5

        lost = by["Lost Guy"]
        assert lost["outcome_kind"] == "lost_bid"
        assert lost["original_advice"] is None  # no record before filing
        assert lost["rival_bids"] == [25, 12] and lost["winner_bid"] == 25

        assert by["Fallback Guy"]["outcome_kind"] == "invalidated_fallback"

    def test_ledger_only_win_has_unknown_competition(self, tmp_path):
        # A win known only from our own filing ledger: no platform record,
        # so empty rival_bids is not evidence of zero rivals.
        row = _hist_row(
            priority=5,
            add="Ledger Guy",
            ledger_bid=4,
            result="won",
            result_detail="ledger",
        )
        _write_history(tmp_path, _ROWS + [row])
        assert wr.history_row(row).outcome_kind == "won_competition_unknown"
        platform = _hist_row(
            add="Seen Guy", result="won", result_detail="platform: processed"
        )
        assert wr.history_row(platform).outcome_kind == "won_uncontested"

    def test_disabled_server_serves_nothing(self, tmp_path):
        data = _history(tmp_path, enabled=False).json()
        assert data["available"] is False and data["decisions"] == []

    def test_needs_matching_session_cookie(self, tmp_path):
        assert _history(tmp_path, cookie=None).status_code == 403
        assert _history(tmp_path, cookie="SOMEONE_ELSE").status_code == 403

    def test_rival_member_of_the_league_is_refused(self, tmp_path):
        users = [{"user_id": USER_ID, "display_name": "NotTheOwner"}]
        assert _history(tmp_path, users=users).status_code == 403


def test_classify_outcome_buckets():
    # Uncontested only when the platform's bid history was observed.
    assert wr.classify_outcome("won", "", observed=True) == "won_uncontested"
    assert wr.classify_outcome("won", "") == "won_competition_unknown"
    assert wr.classify_outcome("won", "3") == "won_contested"
    assert wr.classify_outcome("lost on tie", "5") == "lost_bid"
    assert wr.classify_outcome("not observed", "") == "unknown"
    assert wr.classify_outcome("no site record", "") == "unknown"


# ---------------------------------------------------------------------------
# Dynasty drops: chosen on FantasyCalc value, never on one week's points
# ---------------------------------------------------------------------------


def _dynasty_league(drop_bn: int = 0) -> Dict[str, Any]:
    league = dict(_LEAGUE)
    league["settings"] = {"type": 2}
    positions = list(_LEAGUE["roster_positions"])
    for _ in range(drop_bn):
        positions.remove("BN")
    league["roster_positions"] = positions
    return league


def _val(v: int, rank: int) -> Dict[str, Any]:
    return {"value": v, "rank": rank, "trend30": 0}


# Garrett Wilson (S8) projects 0 this week (bye) but is worth the most.
_VALUES = {
    "S2": _val(6000, 40),
    "S8": _val(9000, 12),
    "S9": _val(7000, 30),
    "S10": _val(3000, 150),
    "S11": _val(500, 400),
}


def _dynasty_get(values, tmp_path, league=None, rosters=None):
    with ExitStack() as st:
        fetch = st.enter_context(
            patch("src.league_context.fetch_dynasty_values", return_value=values)
        )
        st.enter_context(patch("src.league_context._CACHE_DIR", tmp_path))
        resp = _get(league=league or _dynasty_league(), rosters=rosters)
    return resp, fetch


def _claim(data: Dict[str, Any], name: str) -> Dict[str, Any]:
    return next(c for c in data["claims"] if c["add"]["player_name"] == name)


class TestDynastyDrops:
    def test_high_value_bench_player_is_not_dropped(self, tmp_path):
        resp, fetch = _dynasty_get(dict(_VALUES), tmp_path)
        data = resp.json()
        white = _claim(data, "Rachaad White")
        assert white["drop"]["player_name"] == "Tyjae Spears"  # value 500
        assert white["drop_reason"] == "lowest_dynasty_value"
        assert white["drop_basis"] == "dynasty_value"
        assert white["drop_dynasty_value"] == 500
        assert white["drop_dynasty_rank"] == 400
        assert "FantasyCalc" in white["drop_consequence"]
        assert "not included" not in white["drop_consequence"]
        assert white["lineup_gain"] == pytest.approx(8.0)
        assert all(c["drop"]["player_name"] != "Garrett Wilson" for c in data["claims"])
        assert data["dynasty_values"]["available"] is True
        assert fetch.call_count == 1  # one value read per page load

    def test_projected_player_without_value_is_not_picked_first(self, tmp_path):
        values = {k: v for k, v in _VALUES.items() if k != "S11"}
        data = _dynasty_get(values, tmp_path)[0].json()
        drop = _claim(data, "Rachaad White")["drop"]
        # Spears has a projection but no value -> unknown, ranks after S10's 3000.
        assert drop["sleeper_player_id"] == "S10"

    def test_no_value_and_no_projection_ranks_lowest(self, tmp_path):
        values = {k: v for k, v in _VALUES.items() if k != "S10"}
        data = _dynasty_get(values, tmp_path)[0].json()
        white = _claim(data, "Rachaad White")
        assert white["drop"]["sleeper_player_id"] == "S10"
        assert white["drop_dynasty_value"] is None
        assert "no weekly" in white["drop_consequence"]

    def test_values_unavailable_proposes_no_drop(self, tmp_path):
        data = _dynasty_get({}, tmp_path)[0].json()
        assert data["dynasty_values"]["available"] is False
        for c in data["claims"]:
            assert c["drop"] is None
            assert c["drop_reason"] == "dynasty_values_unavailable"
            assert c["lineup_gain"] is None
            assert "Drop not proposed: dynasty values unavailable" in (
                c["drop_consequence"]
            )
        assert data["shared_drops"] == []

    def test_values_unavailable_with_open_spot_still_needs_no_drop(self, tmp_path):
        league = _dynasty_league()
        league["roster_positions"] = list(league["roster_positions"]) + ["BN"] * 3
        data = _dynasty_get({}, tmp_path, league=league)[0].json()
        c = _claim(data, "Rachaad White")
        assert c["drop_reason"] == "open_roster_spot"
        assert c["lineup_gain"] == pytest.approx(8.0)

    def test_fetch_error_never_raises(self, tmp_path):
        with ExitStack() as st:
            st.enter_context(
                patch(
                    "src.league_context.fetch_dynasty_values",
                    side_effect=RuntimeError("boom"),
                )
            )
            resp = _get(league=_dynasty_league())
        assert resp.status_code == 200
        assert resp.json()["claims"][0]["drop_reason"] == "dynasty_values_unavailable"

    def test_taxi_and_reserve_are_never_dropped(self, tmp_path):
        rosters = [dict(r) for r in _ROSTERS]
        rosters[0]["taxi"] = ["S11"]  # lowest value, but taxi
        rosters[0]["reserve"] = ["S9"]
        values = dict(_VALUES, S9=_val(1, 999))
        data = _dynasty_get(
            values, tmp_path, league=_dynasty_league(drop_bn=2), rosters=rosters
        )[0].json()
        drops = {c["drop"]["sleeper_player_id"] for c in data["claims"] if c["drop"]}
        assert drops == {"S10"}

    def test_redraft_league_keeps_weekly_basis(self):
        data = _get().json()
        white = _claim(data, "Rachaad White")
        assert white["drop"]["player_name"] == "Garrett Wilson"
        assert white["drop_basis"] == "weekly_projection"
        assert white["drop_dynasty_value"] is None
        assert data["dynasty_values"] is None
