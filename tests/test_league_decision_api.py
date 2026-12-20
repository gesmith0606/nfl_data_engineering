"""Tests for the shared read-only league decision result (GIQ web review P1).

My Week, ``/waivers?horizon=week`` and the Advisor's ``/decision`` lookup
answer from one weekly result keyed by league, user, roster snapshot,
scoring, season, week and board file. All I/O is mocked through the
fixtures of ``tests/test_my_week_api.py`` — no network, no repo parquets.
"""

from __future__ import annotations

from contextlib import ExitStack
from typing import Any, Dict, Optional
from unittest.mock import patch

import pytest

from tests.test_my_week_api import (
    LEAGUE_ID,
    SEASON,
    USER_ID,
    WEEK,
    _LEAGUE,
    _ROSTERS,
    _make_weekly_df,
    _patch_all,
    client,
)
from web.api.services import league_decision as svc

# Re-use the autouse cache-clearing fixture from the My Week suite.
from tests.test_my_week_api import clear_league_cache  # noqa: F401


def _get(path: str, params: Optional[Dict[str, Any]] = None, rosters=None, **kw):
    merged = {"user_id": USER_ID, "season": SEASON, "week": WEEK}
    merged.update(params or {})
    merged = {k: v for k, v in merged.items() if v is not None}
    with ExitStack() as stack:
        for cm in _patch_all(**kw):
            stack.enter_context(cm)
        if rosters is not None:
            stack.enter_context(
                patch(
                    "web.api.routers.sleeper_user.get_league_rosters",
                    return_value=rosters,
                )
            )
        return client.get(f"/api/league/{LEAGUE_ID}{path}", params=merged)


def _expire_cache() -> None:
    import web.api.routers.sleeper_user as mod

    mod._CACHE.clear()


def _board(**cols: Any):
    df = _make_weekly_df()
    for k, v in cols.items():
        df[k] = v
    return df


_BOARD_FILE = "projections_half_ppr_20261215_093000.parquet"


# ---------------------------------------------------------------------------
# One result across surfaces
# ---------------------------------------------------------------------------


class TestSharedResult:
    def test_my_week_waivers_and_decision_share_one_key(self):
        df = _board(board_file=_BOARD_FILE)
        mw = _get("/my-week", weekly_df=df).json()
        wv = _get("/waivers", {"horizon": "week"}, weekly_df=df.copy()).json()
        dc = _get("/decision", weekly_df=df.copy()).json()
        assert mw["basis"]["key"] == wv["basis"]["key"] == dc["basis"]["key"]
        # Same ranking: My Week's targets are the head of the waiver list.
        mw_ids = [t["sleeper_player_id"] for t in mw["waiver_targets"]]
        wv_ids = [t["sleeper_player_id"] for t in wv["targets"]]
        assert mw_ids == wv_ids[: len(mw_ids)]

    def test_basis_carries_provenance(self):
        basis = _get("/my-week", weekly_df=_board(board_file=_BOARD_FILE)).json()[
            "basis"
        ]
        assert basis["platform"] == "sleeper"
        assert basis["league_id"] == LEAGUE_ID
        assert basis["season"] == SEASON and basis["week"] == WEEK
        assert basis["source"] == "weekly_board"
        assert basis["board_file"] == _BOARD_FILE
        assert basis["data_timestamp"] == "2026-12-15T09:30:00"
        assert basis["decision_rule"]
        # Taxi Rookie (S10) has no weekly row: named as a missing input.
        assert "projection:S10" in basis["missing_inputs"]
        assert basis["fallback_reason"] is None

    def test_non_half_ppr_board_reports_its_fallback(self):
        basis = _get("/my-week", weekly_df=_board(published_format="ppr")).json()[
            "basis"
        ]
        assert "ppr board" in basis["fallback_reason"]

    def test_unknown_board_format_reports_rebuild(self):
        basis = _get("/my-week", weekly_df=_board(published_format=None)).json()[
            "basis"
        ]
        assert "rebuilt" in basis["fallback_reason"]

    def test_key_changes_with_the_roster_snapshot(self):
        before = _get("/my-week").json()["basis"]
        moved = [dict(r) for r in _ROSTERS]
        moved[1] = dict(moved[1], players=["S20", "F1"])  # rival adds Jordan Love
        _expire_cache()  # Sleeper reads are TTL-cached; simulate expiry
        after = _get("/my-week", rosters=moved).json()["basis"]
        assert before["roster_snapshot"] != after["roster_snapshot"]
        assert before["key"] != after["key"]

    def test_position_filter_slices_the_shared_ranking(self):
        df = _board()
        full = _get("/waivers", {"horizon": "week"}, weekly_df=df).json()
        rb = _get(
            "/waivers", {"horizon": "week", "position": "RB"}, weekly_df=df.copy()
        ).json()
        assert rb["basis"]["key"] == full["basis"]["key"]
        assert [t["sleeper_player_id"] for t in rb["targets"]] == [
            t["sleeper_player_id"] for t in full["targets"] if t["position"] == "RB"
        ]


class TestNoWeeklyAnswer:
    def test_missing_board_is_named_not_substituted(self):
        mw = _get("/my-week", weekly_df=None).json()
        assert mw["mode"] == "preseason"
        assert mw["basis"]["source"] == "none"
        assert mw["basis"]["missing_inputs"] == ["weekly_board"]
        wv = _get("/waivers", {"horizon": "week"}, weekly_df=None).json()
        assert wv["mode"] == "unavailable"
        assert wv["basis"]["key"] == mw["basis"]["key"]

    def test_decision_unavailable_without_board(self):
        dc = _get("/decision", {"player": "Josh Allen"}, weekly_df=None).json()
        assert dc["available"] is False
        assert dc["player"]["status"] == "unavailable"
        assert "aren't available" in dc["message"]


# ---------------------------------------------------------------------------
# Leagues with different scoring
# ---------------------------------------------------------------------------


class TestScoringSwitch:
    def test_te_premium_league_gets_a_different_result(self):
        half = _get("/decision", {"player": "Sam LaPorta"}).json()
        prem_league = dict(_LEAGUE)
        prem_league["scoring_settings"] = dict(
            _LEAGUE["scoring_settings"], bonus_rec_te=1.0
        )
        _expire_cache()  # a different league read, as after the TTL
        prem = _get("/decision", {"player": "Sam LaPorta"}, league=prem_league).json()
        assert half["basis"]["scoring_hash"] != prem["basis"]["scoring_hash"]
        assert half["basis"]["key"] != prem["basis"]["key"]
        # 6 receptions x +1.0 TE premium.
        assert prem["player"]["projected_points"] == pytest.approx(
            half["player"]["projected_points"] + 6.0
        )


# ---------------------------------------------------------------------------
# "Would he start for me?" / "What would I bid?"
# ---------------------------------------------------------------------------


class TestPlayerVerdict:
    def _verdict(self, name: str) -> Dict[str, Any]:
        return _get("/decision", {"player": name}).json()["player"]

    def test_benched_starter_is_flagged(self):
        v = self._verdict("Josh Allen")
        assert v["status"] == "starter"
        assert v["slot"] == "QB"
        # Hurts is the QB set in Sleeper.
        assert v["currently_started"] is False
        assert "start him" in v["explanation"]

    def test_bench_player_names_the_starter_he_trails(self):
        v = self._verdict("Jalen Hurts")
        assert v["status"] == "bench"
        assert v["compared_to"] == "Josh Allen"
        assert v["compared_points"] == pytest.approx(24.0)

    def test_free_agent_who_would_not_start(self):
        v = self._verdict("Jordan Love")  # 22.0 < Allen 24.0
        assert v["status"] == "free_agent"
        assert "would not start" in v["explanation"]

    def test_free_agent_who_would_start(self):
        v = self._verdict("Rachaad White")  # 16.0 > Breece Hall 14.0
        assert v["status"] == "free_agent"
        assert "would start" in v["explanation"]

    def test_rostered_elsewhere(self):
        assert self._verdict("Patrick Mahomes")["status"] == "rostered_elsewhere"

    def test_own_player_without_projection_is_unavailable(self):
        assert self._verdict("Taxi Rookie")["status"] == "unavailable"

    def test_unknown_player(self):
        assert self._verdict("Nobody Atall")["status"] == "not_found"

    def test_bid_is_never_invented(self):
        dc = _get("/decision", {"player": "Rachaad White"}).json()
        assert dc["bid"]["available"] is False
        assert dc["bid"]["amount"] is None
        assert "unknown" in dc["bid"]["reason"]

    def test_non_member_is_404(self):
        assert _get("/decision", {"user_id": "NOPE"}).status_code == 404


# ---------------------------------------------------------------------------
# Platform capabilities
# ---------------------------------------------------------------------------


class TestCapabilities:
    def test_three_platforms_with_explicit_statuses(self):
        resp = client.get("/api/league/capabilities")
        assert resp.status_code == 200
        caps = {
            c["platform"]: {f["feature"]: f for f in c["capabilities"]}
            for c in resp.json()
        }
        assert set(caps) == {"sleeper", "espn", "yahoo"}
        for platform, feats in caps.items():
            # Demand is unknown everywhere — never zero / supported.
            assert feats["competition_demand"]["status"] == "unknown"
            assert feats["writes"]["status"] == "unsupported"
            assert feats["bid_recommendation"]["status"] == "unsupported"
            for f in feats.values():
                assert f["status"] in {"supported", "partial", "unsupported", "unknown"}
        assert caps["sleeper"]["roster_import"]["status"] == "supported"
        assert caps["sleeper"]["free_agent_pool"]["status"] == "partial"
        assert caps["sleeper"]["transaction_history"]["status"] == "unsupported"
        assert caps["espn"]["free_agent_pool"]["status"] == "unsupported"
        assert caps["yahoo"]["roster_import"]["status"] == "partial"


class TestBasisHelpers:
    def test_board_timestamp(self):
        assert svc.board_timestamp(_BOARD_FILE) == "2026-12-15T09:30:00"
        assert svc.board_timestamp("weird.parquet") is None
        assert svc.board_timestamp(None) is None

    def test_scoring_hash_is_order_independent(self):
        assert svc.scoring_hash({"a": 1, "b": 2}) == svc.scoring_hash({"b": 2, "a": 1})
