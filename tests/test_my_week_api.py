"""Tests for GET /api/league/{league_id}/my-week (weekly command center).

All Sleeper HTTP + projection I/O is mocked — these tests NEVER hit the
network or read repo Gold parquets. The synthetic weekly frame mirrors the
real weekly Gold schema: GSIS ``player_id``, abbreviated ``player_name``
("J.Allen"), unprefixed stat columns (post-loader rename), floor/ceiling,
``injury_status``, and ``is_bye_week``.

Coverage:
    - weekly mode 200: optimal starters, full display names, floor/ceiling
    - start/sit deltas vs the currently-set Sleeper lineup (net gain)
    - bye-week and Out flags on affected players
    - league re-scoring (TE premium changes weekly TE points + bands)
    - abbreviated-name fallback join (player without gsis_id)
    - weekly waiver targets: exclusion of rostered players, sort, upgrades_over
    - preseason mode: no weekly parquet → 200 + message + empty payload
    - current-week resolution when week param omitted (match and mismatch)
    - 400 non-numeric league_id, 404 user not in league
    - unmatched player_ids surfaced
"""

from __future__ import annotations

from contextlib import ExitStack
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from web.api.main import app
from web.api.models.schemas import CurrentWeekResponse

client = TestClient(app)

LEAGUE_ID = "1378522447686402048"
USER_ID = "997016529965223936"
SEASON = 2024
WEEK = 10

# ---------------------------------------------------------------------------
# Synthetic league — half-PPR baseline scoring, 7 starting slots
# ---------------------------------------------------------------------------

_HALF_PPR_SETTINGS: Dict[str, float] = {
    "rec": 0.5,
    "rec_yd": 0.1,
    "rec_td": 6.0,
    "rush_yd": 0.1,
    "rush_td": 6.0,
    "pass_yd": 0.04,
    "pass_td": 4.0,
    "pass_int": -2.0,
}

_LEAGUE: Dict[str, Any] = {
    "league_id": LEAGUE_ID,
    "name": "My Week Test League",
    "season": str(SEASON),
    "status": "in_season",
    "total_rosters": 2,
    "scoring_settings": dict(_HALF_PPR_SETTINGS),
    "roster_positions": ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "BN", "BN", "BN"],
    "settings": {},
}

# ---------------------------------------------------------------------------
# Synthetic Sleeper registry (raw form — served by load_sleeper_players)
# ---------------------------------------------------------------------------


def _reg(name: str, pos: str, team: str, gsis: Optional[str]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"full_name": name, "position": pos, "team": team}
    if gsis:
        entry["gsis_id"] = gsis
    return entry


_REGISTRY: Dict[str, Any] = {
    # --- user roster ---------------------------------------------------------
    "S1": _reg("Josh Allen", "QB", "BUF", "00-0001"),
    "S2": _reg("Jalen Hurts", "QB", "PHI", "00-0002"),
    "S3": _reg("Christian McCaffrey", "RB", "SF", "00-0003"),
    "S4": _reg("Breece Hall", "RB", "NYJ", "00-0004"),
    "S5": _reg("Justin Jefferson", "WR", "MIN", "00-0005"),
    # No gsis_id — exercises the abbreviated-name fallback join.
    "S6": _reg("Amon-Ra St. Brown", "WR", "DET", None),
    "S7": _reg("Sam LaPorta", "TE", "DET", "00-0007"),
    "S8": _reg("Garrett Wilson", "WR", "NYJ", "00-0008"),  # on bye
    "S9": _reg("Nick Chubb", "RB", "CLE", "00-0009"),  # Out
    "S10": _reg("Taxi Rookie", "RB", "DAL", None),  # no weekly row → unmatched
    "S11": _reg("Tyjae Spears", "RB", "TEN", "00-0011"),
    # --- other team's roster -------------------------------------------------
    "S20": _reg("Patrick Mahomes", "QB", "KC", "00-0020"),
    # --- free agents ---------------------------------------------------------
    "F1": _reg("Jordan Love", "QB", "GB", "00-0101"),
    "F2": _reg("Rachaad White", "RB", "TB", "00-0102"),
    "F3": _reg("Romeo Doubs", "WR", "GB", "00-0103"),
}

# ---------------------------------------------------------------------------
# Synthetic rosters — user starts a deliberately suboptimal lineup:
#   QB Hurts (Allen benched), RB Chubb (Out), WR G.Wilson (bye).
# ---------------------------------------------------------------------------

_ROSTERS: List[Dict[str, Any]] = [
    {
        "roster_id": 1,
        "owner_id": USER_ID,
        "starters": ["S2", "S3", "S9", "S5", "S8", "S7", "S4"],
        "players": [
            "S1",
            "S2",
            "S3",
            "S4",
            "S5",
            "S6",
            "S7",
            "S8",
            "S9",
            "S10",
            "S11",
        ],
    },
    {
        "roster_id": 2,
        "owner_id": "OTHER_OWNER",
        "starters": ["S20"],
        "players": ["S20"],
    },
]

# ---------------------------------------------------------------------------
# Synthetic weekly Gold frame (post-loader shape: unprefixed stat columns).
# Points are driven by rushing_yards = 10 × points so re-scoring under the
# half-PPR settings reproduces the fixture points exactly; Sam LaPorta uses
# receiving stats so the TE-premium test has receptions to bonus.
# ---------------------------------------------------------------------------


def _wk(
    gsis: Optional[str],
    name: str,
    pos: str,
    team: str,
    pts: float,
    bye: bool = False,
    injury: str = "Active",
    receptions: float = 0.0,
    receiving_yards: float = 0.0,
    receiving_tds: float = 0.0,
) -> Dict[str, Any]:
    rush_pts = pts - (receptions * 0.5 + receiving_yards * 0.1 + receiving_tds * 6.0)
    return {
        "player_id": gsis or "",
        "player_name": name,
        "position": pos,
        "team": team,
        "passing_yards": 0.0,
        "passing_tds": 0.0,
        "interceptions": 0.0,
        "rushing_yards": rush_pts * 10.0,
        "rushing_tds": 0.0,
        "receptions": receptions,
        "receiving_yards": receiving_yards,
        "receiving_tds": receiving_tds,
        "projected_points": pts,
        "projected_floor": round(pts * 0.6, 1),
        "projected_ceiling": round(pts * 1.4, 1),
        "injury_status": injury,
        "is_bye_week": bye,
        # Set by the real loader from the board's filename.
        "published_format": "half_ppr",
    }


_WEEKLY_ROWS: List[Dict[str, Any]] = [
    _wk("00-0001", "J.Allen", "QB", "BUF", 24.0),
    _wk("00-0002", "J.Hurts", "QB", "PHI", 18.0),
    _wk("00-0003", "C.McCaffrey", "RB", "SF", 20.0),
    _wk("00-0004", "B.Hall", "RB", "NYJ", 14.0),
    _wk("00-0005", "J.Jefferson", "WR", "MIN", 17.0),
    # Abbreviated multi-token surname — matched via the abbrev fallback.
    _wk("", "A.St. Brown", "WR", "DET", 15.0),
    _wk(
        "00-0007",
        "S.LaPorta",
        "TE",
        "DET",
        12.0,
        receptions=6.0,
        receiving_yards=60.0,
        receiving_tds=0.5,
    ),
    _wk("00-0008", "G.Wilson", "WR", "NYJ", 0.0, bye=True),
    _wk("00-0009", "N.Chubb", "RB", "CLE", 0.0, injury="Out"),
    _wk("00-0011", "T.Spears", "RB", "TEN", 8.0),
    _wk("00-0020", "P.Mahomes", "QB", "KC", 25.0),
    _wk("00-0101", "J.Love", "QB", "GB", 22.0),
    _wk("00-0102", "R.White", "RB", "TB", 16.0),
    _wk("00-0103", "R.Doubs", "WR", "GB", 9.0),
]


def _make_weekly_df() -> pd.DataFrame:
    return pd.DataFrame([dict(r) for r in _WEEKLY_ROWS])


# ---------------------------------------------------------------------------
# Fixtures / patch helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clear_league_cache() -> Any:
    """Clear the router's in-process TTL cache before and after each test."""
    import web.api.routers.sleeper_user as mod

    mod._CACHE.clear()
    yield
    mod._CACHE.clear()


def _patch_all(
    weekly_df: Optional[pd.DataFrame] = "default",  # type: ignore[assignment]
    league: Optional[Dict[str, Any]] = None,
    registry: Optional[Dict[str, Any]] = None,
    season_df: Optional[pd.DataFrame] = None,
):
    """Context managers patching all Sleeper + projection + ADP I/O.

    ``season_df`` feeds the preseason (season-horizon) board; ``None`` means
    no preseason parquet exists.
    """
    if isinstance(weekly_df, str):
        weekly_df = _make_weekly_df()
    return (
        patch(
            "web.api.routers.sleeper_user.get_league",
            return_value=dict(league or _LEAGUE),
        ),
        patch(
            "web.api.routers.sleeper_user.get_league_rosters",
            return_value=[dict(r) for r in _ROSTERS],
        ),
        patch(
            "web.api.routers.sleeper_user.load_sleeper_players",
            return_value=dict(registry or _REGISTRY),
        ),
        patch(
            "web.api.routers.sleeper_user._load_weekly_projections",
            return_value=weekly_df,
        ),
        patch(
            "web.api.routers.sleeper_user._load_projections",
            return_value=season_df,
        ),
        patch("web.api.routers.sleeper_user._load_adp", return_value={}),
    )


def _get_my_week(params: Optional[Dict[str, Any]] = None, **patch_kwargs):
    """Call the endpoint with all I/O patched; returns the response."""
    merged = {"user_id": USER_ID, "season": SEASON, "week": WEEK}
    merged.update(params or {})
    merged = {k: v for k, v in merged.items() if v is not None}
    with ExitStack() as stack:
        for cm in _patch_all(**patch_kwargs):
            stack.enter_context(cm)
        return client.get(f"/api/league/{LEAGUE_ID}/my-week", params=merged)


# ---------------------------------------------------------------------------
# Weekly mode
# ---------------------------------------------------------------------------


class TestMyWeekWeeklyMode:
    def test_200_weekly_mode_with_starters(self):
        resp = _get_my_week()
        assert resp.status_code == 200
        data = resp.json()
        assert data["mode"] == "weekly"
        assert data["season"] == SEASON
        assert data["week"] == WEEK
        assert data["message"] is None
        # 7 starting slots: QB, RB, RB, WR, WR, TE, FLEX
        assert len(data["optimal_starters"]) == 7

    def test_starters_show_full_names_not_abbreviated(self):
        data = _get_my_week().json()
        names = [s["player_name"] for s in data["optimal_starters"]]
        assert "Josh Allen" in names
        assert "J.Allen" not in names

    def test_starters_have_floor_ceiling_and_points(self):
        data = _get_my_week().json()
        qb = next(s for s in data["optimal_starters"] if s["slot"] == "QB")
        assert qb["player_name"] == "Josh Allen"
        assert qb["projected_points"] == pytest.approx(24.0)
        assert qb["floor"] == pytest.approx(14.4)
        assert qb["ceiling"] == pytest.approx(33.6)

    def test_abbrev_fallback_matches_multi_token_surname(self):
        """Amon-Ra St. Brown has no gsis_id; joins via 'astbrown' key."""
        data = _get_my_week().json()
        names = [s["player_name"] for s in data["optimal_starters"]]
        assert "Amon-Ra St. Brown" in names

    def test_unmatched_player_ids_surfaced(self):
        data = _get_my_week().json()
        assert data["unmatched_player_ids"] == ["S10"]

    def test_bench_has_weekly_points(self):
        data = _get_my_week().json()
        bench_names = {b["player_name"] for b in data["bench"]}
        # Hurts loses QB to Allen; Chubb (Out) and G.Wilson (bye) drop out.
        assert "Jalen Hurts" in bench_names
        hurts = next(b for b in data["bench"] if b["player_name"] == "Jalen Hurts")
        assert hurts["projected_points"] == pytest.approx(18.0)


# ---------------------------------------------------------------------------
# Start/sit deltas
# ---------------------------------------------------------------------------


class TestMyWeekChanges:
    def test_changes_net_gain(self):
        data = _get_my_week().json()
        changes = data["changes"]
        # Current: Hurts 18 + CMC 20 + Chubb 0 + JJ 17 + GWilson 0 + LaPorta 12
        #          + Hall 14 = 81
        # Optimal: Allen 24 + CMC 20 + Hall 14 + JJ 17 + ASB 15 + LaPorta 12
        #          + Spears 8 (FLEX) = 110
        assert changes["current_points"] == pytest.approx(81.0)
        assert changes["optimal_points"] == pytest.approx(110.0)
        assert changes["net_gain"] == pytest.approx(29.0)

    def test_to_start_lists_upgrades(self):
        data = _get_my_week().json()
        to_start = {p["player_name"] for p in data["changes"]["to_start"]}
        assert to_start == {"Josh Allen", "Amon-Ra St. Brown", "Tyjae Spears"}

    def test_to_bench_lists_downgrades_with_flags(self):
        data = _get_my_week().json()
        to_bench = data["changes"]["to_bench"]
        by_name = {p["player_name"]: p for p in to_bench}
        assert set(by_name) == {"Jalen Hurts", "Nick Chubb", "Garrett Wilson"}
        assert by_name["Nick Chubb"]["is_out"] is True
        assert by_name["Nick Chubb"]["injury_status"] == "Out"
        assert by_name["Garrett Wilson"]["is_bye_week"] is True

    def test_optimal_lineup_avoids_bye_and_out_players(self):
        data = _get_my_week().json()
        starter_names = {s["player_name"] for s in data["optimal_starters"]}
        assert "Nick Chubb" not in starter_names
        assert "Garrett Wilson" not in starter_names


# ---------------------------------------------------------------------------
# League re-scoring
# ---------------------------------------------------------------------------


class TestMyWeekLeagueScoring:
    def test_te_premium_raises_weekly_te_points(self):
        """Full PPR + TE premium: LaPorta 6 rec, 60 yd, 0.5 td →
        6×1.0 + 60×0.1 + 0.5×6 + 6×1.0 bonus = 21.0 (vs 12.0 half-PPR)."""
        league = dict(_LEAGUE)
        league["scoring_settings"] = {
            **_HALF_PPR_SETTINGS,
            "rec": 1.0,
            "bonus_rec_te": 1.0,
        }
        data = _get_my_week(league=league).json()
        te = next(s for s in data["optimal_starters"] if s["slot"] == "TE")
        assert te["player_name"] == "Sam LaPorta"
        assert te["projected_points"] == pytest.approx(21.0)

    def test_floor_ceiling_scale_with_rescoring(self):
        """Bands scale by the re-score ratio (21/12 for LaPorta)."""
        league = dict(_LEAGUE)
        league["scoring_settings"] = {
            **_HALF_PPR_SETTINGS,
            "rec": 1.0,
            "bonus_rec_te": 1.0,
        }
        data = _get_my_week(league=league).json()
        te = next(s for s in data["optimal_starters"] if s["slot"] == "TE")
        # Half-PPR bands were 7.2 / 16.8; ratio 21/12 = 1.75.
        assert te["floor"] == pytest.approx(12.6, abs=0.1)
        assert te["ceiling"] == pytest.approx(29.4, abs=0.1)


# ---------------------------------------------------------------------------
# Weekly waiver targets
# ---------------------------------------------------------------------------


class TestMyWeekWaivers:
    def test_targets_exclude_rostered_players(self):
        data = _get_my_week().json()
        target_names = {t["player_name"] for t in data["waiver_targets"]}
        assert "Patrick Mahomes" not in target_names  # other team's roster
        assert "Josh Allen" not in target_names  # user's roster
        assert target_names == {"Jordan Love", "Rachaad White", "Romeo Doubs"}

    def test_targets_sorted_by_weekly_points_desc(self):
        data = _get_my_week().json()
        pts = [t["projected_points"] for t in data["waiver_targets"]]
        assert pts == sorted(pts, reverse=True)
        assert data["waiver_targets"][0]["player_name"] == "Jordan Love"

    def test_upgrade_annotation(self):
        """Rachaad White (16.0) takes an RB slot, Breece Hall (14.0) moves to
        the FLEX and Tyjae Spears (8.0) is pushed out; Jordan Love (22.0)
        does not beat Josh Allen (24.0)."""
        data = _get_my_week().json()
        by_name = {t["player_name"]: t for t in data["waiver_targets"]}
        assert by_name["Rachaad White"]["upgrades_over"] == "Tyjae Spears"
        # The slot White himself starts in, not the one Spears vacated.
        assert by_name["Rachaad White"]["upgrade_slot"] == "RB"
        assert by_name["Jordan Love"]["upgrades_over"] is None
        assert by_name["Jordan Love"]["upgrade_slot"] is None

    def test_upgrade_fills_an_empty_starting_slot(self):
        """Two QB slots and one startable QB pair: with Josh Allen and Jalen
        Hurts both starting, a third QB slot stays empty, so Jordan Love
        starts without pushing anyone out."""
        league = dict(_LEAGUE)
        league["roster_positions"] = ["QB", "QB", "QB"] + [
            p for p in _LEAGUE["roster_positions"] if p != "QB"
        ]
        data = _get_my_week(league=league).json()
        love = {t["player_name"]: t for t in data["waiver_targets"]}["Jordan Love"]
        assert love["upgrades_over"] is None
        assert love["upgrade_slot"] == "QB"

    def test_upgrade_slot_is_legal_for_the_added_player(self):
        """WRRB_FLEX + REC_FLEX: adding an RB moves a WR into the REC_FLEX
        and benches a TE. The reported slot must be one the RB can fill."""
        league = dict(_LEAGUE)
        league["roster_positions"] = ["QB", "WRRB_FLEX", "REC_FLEX", "BN", "BN"]
        # Jefferson (WR, 15) and LaPorta (TE, 12) start; every other
        # rostered RB/WR projects 1.0; White (RB, 16) is the free agent.
        keep = {"J.Jefferson": 15.0, "S.LaPorta": 12.0}
        rows = []
        for r in _WEEKLY_ROWS:
            row = dict(r)
            if row["position"] in ("RB", "WR", "TE") and row["team"] != "TB":
                row["projected_points"] = keep.get(row["player_name"], 1.0)
            rows.append(row)
        data = _get_my_week(league=league, weekly_df=pd.DataFrame(rows)).json()
        white = {t["player_name"]: t for t in data["waiver_targets"]}["Rachaad White"]
        assert white["upgrades_over"] == "Sam LaPorta"
        assert white["upgrade_slot"] == "WRRB_FLEX"

    def test_upgrade_found_across_positions_through_flex(self):
        """A free-agent TE (10.0) does not beat the TE starter (LaPorta,
        12.0) but takes the FLEX from Tyjae Spears (8.0). The waiver review
        reports that add as a lineup gain, so My Week must flag it too."""
        registry = dict(_REGISTRY)
        registry["F4"] = _reg("Free Tight", "TE", "ATL", "00-0104")
        rows = [dict(r) for r in _WEEKLY_ROWS]
        rows.append(_wk("00-0104", "F.Tight", "TE", "ATL", 10.0))
        data = _get_my_week(registry=registry, weekly_df=pd.DataFrame(rows)).json()
        target = {t["player_name"]: t for t in data["waiver_targets"]}["Free Tight"]
        assert target["upgrades_over"] == "Tyjae Spears"
        assert target["upgrade_slot"] == "FLEX"

    def test_targets_capped_at_ten(self):
        data = _get_my_week().json()
        assert len(data["waiver_targets"]) <= 10


# ---------------------------------------------------------------------------
# Preseason mode
# ---------------------------------------------------------------------------


class TestMyWeekPreseasonMode:
    def test_no_weekly_data_returns_200_preseason(self):
        resp = _get_my_week(weekly_df=None)
        assert resp.status_code == 200
        data = resp.json()
        assert data["mode"] == "preseason"
        assert data["message"] is not None
        assert "Roster Report" in data["message"]
        assert data["optimal_starters"] == []
        assert data["bench"] == []
        assert data["waiver_targets"] == []
        assert data["changes"] is None

    def test_week_omitted_resolves_current_week(self):
        cw = CurrentWeekResponse(season=SEASON, week=WEEK, source="schedule")
        with ExitStack() as stack:
            for cm in _patch_all():
                stack.enter_context(cm)
            stack.enter_context(
                patch(
                    "web.api.routers.sleeper_user._get_current_week",
                    return_value=cw,
                )
            )
            resp = client.get(
                f"/api/league/{LEAGUE_ID}/my-week",
                params={"user_id": USER_ID, "season": SEASON},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["mode"] == "weekly"
        assert data["week"] == WEEK

    def test_week_omitted_offseason_mismatch_is_preseason(self):
        """Current week resolves to a different season → preseason mode."""
        cw = CurrentWeekResponse(season=2025, week=18, source="fallback")
        with ExitStack() as stack:
            for cm in _patch_all():
                stack.enter_context(cm)
            stack.enter_context(
                patch(
                    "web.api.routers.sleeper_user._get_current_week",
                    return_value=cw,
                )
            )
            resp = client.get(
                f"/api/league/{LEAGUE_ID}/my-week",
                params={"user_id": USER_ID, "season": SEASON},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["mode"] == "preseason"
        assert data["week"] is None


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


class TestMyWeekErrors:
    def test_400_non_numeric_league_id(self):
        resp = client.get(
            "/api/league/not-a-number/my-week", params={"user_id": USER_ID}
        )
        assert resp.status_code == 400

    def test_404_user_not_in_league(self):
        resp = _get_my_week(params={"user_id": "NOBODY"})
        assert resp.status_code == 404

    def test_422_week_out_of_range(self):
        resp = _get_my_week(params={"week": 25})
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# /waivers horizons — one weekly answer shared with My Week
# ---------------------------------------------------------------------------


def _season_row(name: str, pos: str, team: str, season_pts: float) -> Dict[str, Any]:
    """Preseason board row whose half-PPR re-score equals ``season_pts``."""
    return {
        "player_name": name,
        "position": pos,
        "team": team,
        "projected_season_points": season_pts,
        "passing_yards": 0.0,
        "passing_tds": 0.0,
        "interceptions": 0.0,
        "rushing_yards": season_pts * 10.0,
        "rushing_tds": 0.0,
        "receptions": 0.0,
        "receiving_yards": 0.0,
        "receiving_tds": 0.0,
    }


def _make_season_df() -> pd.DataFrame:
    """Preseason board whose free-agent order REVERSES the weekly one.

    Weekly: Love 22 > White 16 > Doubs 9.  Season: Doubs 250 > White 180 >
    Love 150.  Mahomes (rostered by the other team) outscores everyone in
    both and must never appear.
    """
    return pd.DataFrame(
        [
            _season_row("Jordan Love", "QB", "GB", 150.0),
            _season_row("Rachaad White", "RB", "TB", 180.0),
            _season_row("Romeo Doubs", "WR", "GB", 250.0),
            _season_row("Patrick Mahomes", "QB", "KC", 400.0),
            _season_row("Josh Allen", "QB", "BUF", 380.0),
        ]
    )


#: 25 extra free-agent RBs that all out-project every original free agent
#: this week, so the WR (Romeo Doubs, 9.0) sits outside the unfiltered top 20.
_EXTRA_RB_IDS = [f"X{i}" for i in range(25)]


def _crowded_registry() -> Dict[str, Any]:
    reg = dict(_REGISTRY)
    for i, pid in enumerate(_EXTRA_RB_IDS):
        reg[pid] = _reg(f"Extra Back{i}", "RB", "MIA", f"00-09{i:02d}")
    return reg


def _crowded_weekly_df() -> pd.DataFrame:
    rows = [dict(r) for r in _WEEKLY_ROWS]
    for i in range(len(_EXTRA_RB_IDS)):
        rows.append(_wk(f"00-09{i:02d}", f"E.Back{i}", "RB", "MIA", 40.0 - i * 0.5))
    return pd.DataFrame(rows)


def _get_waivers(params: Optional[Dict[str, Any]] = None, **patch_kwargs):
    merged: Dict[str, Any] = {"user_id": USER_ID, "season": SEASON, "week": WEEK}
    merged.update(params or {})
    merged = {k: v for k, v in merged.items() if v is not None}
    patch_kwargs.setdefault("season_df", _make_season_df())
    with ExitStack() as stack:
        for cm in _patch_all(**patch_kwargs):
            stack.enter_context(cm)
        return client.get(f"/api/league/{LEAGUE_ID}/waivers", params=merged)


def _names(data: Dict[str, Any]) -> List[str]:
    return [t["player_name"] for t in data["targets"]]


class TestWaiversHorizon:
    def test_week_and_season_orders_reverse(self):
        weekly = _get_waivers().json()
        assert weekly["horizon"] == "week"
        assert weekly["mode"] == "weekly"
        assert weekly["season"] == SEASON
        assert weekly["week"] == WEEK
        assert _names(weekly) == ["Jordan Love", "Rachaad White", "Romeo Doubs"]
        assert [t["projected_points"] for t in weekly["targets"]] == [22.0, 16.0, 9.0]
        assert all(t["projected_season_points"] is None for t in weekly["targets"])

        season = _get_waivers({"horizon": "season", "week": None}).json()
        assert season["horizon"] == "season"
        assert season["mode"] == "season"
        assert season["week"] is None
        assert _names(season) == ["Romeo Doubs", "Rachaad White", "Jordan Love"]
        assert all(t["projected_points"] is None for t in season["targets"])

    def test_rostered_players_never_appear(self):
        rostered = {"Patrick Mahomes", "Josh Allen", "Jalen Hurts"}
        for params in ({}, {"horizon": "season"}):
            data = _get_waivers(params).json()
            assert data["targets"], params
            assert rostered.isdisjoint(_names(data)), params

    def test_missing_weekly_board_is_unavailable_not_season(self):
        resp = _get_waivers(weekly_df=None)
        assert resp.status_code == 200
        data = resp.json()
        assert data["horizon"] == "week"
        assert data["mode"] == "unavailable"
        assert data["unavailable_reason"] == "weekly_board_missing"
        assert data["retryable"] is True
        assert data["week"] == WEEK
        assert data["message"]
        # The preseason board exists, but its numbers must not stand in.
        assert data["targets"] == []

    def test_position_filter_applies_before_truncation(self):
        crowded = dict(registry=_crowded_registry(), weekly_df=_crowded_weekly_df())
        unfiltered = _get_waivers(**crowded).json()
        assert len(unfiltered["targets"]) == 20
        assert "Romeo Doubs" not in _names(unfiltered)

        wr = _get_waivers({"position": "wr"}, **crowded).json()
        assert wr["position"] == "WR"
        assert _names(wr) == ["Romeo Doubs"]

        season_wr = _get_waivers({"horizon": "season", "position": "WR"}).json()
        assert _names(season_wr) == ["Romeo Doubs"]

    def test_my_week_targets_are_first_ten_of_weekly_waivers(self):
        crowded = dict(registry=_crowded_registry(), weekly_df=_crowded_weekly_df())
        my_week = _get_my_week(**crowded).json()
        waivers = _get_waivers(**crowded).json()
        keys = (
            "sleeper_player_id",
            "projected_points",
            "upgrades_over",
            "upgrade_slot",
        )
        mw = [tuple(t[k] for k in keys) for t in my_week["waiver_targets"]]
        wv = [tuple(t[k] for k in keys) for t in waivers["targets"]]
        assert len(mw) == 10
        assert wv[:10] == mw

    def test_default_horizon_is_week_in_season(self):
        cw = CurrentWeekResponse(season=SEASON, week=WEEK, source="schedule")
        with patch("web.api.routers.sleeper_user._get_current_week", return_value=cw):
            data = _get_waivers({"week": None}).json()
        assert data["horizon"] == "week"
        assert data["week"] == WEEK

    def test_default_horizon_is_season_offseason(self):
        cw = CurrentWeekResponse(season=2025, week=18, source="fallback")
        with patch("web.api.routers.sleeper_user._get_current_week", return_value=cw):
            data = _get_waivers({"week": None}).json()
        assert data["horizon"] == "season"
        assert data["mode"] == "season"

    def test_explicit_week_horizon_offseason_is_unavailable(self):
        cw = CurrentWeekResponse(season=2025, week=18, source="fallback")
        with patch("web.api.routers.sleeper_user._get_current_week", return_value=cw):
            data = _get_waivers({"week": None, "horizon": "week"}).json()
        assert data["mode"] == "unavailable"
        assert data["unavailable_reason"] == "no_current_week"
        assert data["retryable"] is False
        assert data["targets"] == []

    def test_unknown_position_is_422(self):
        assert _get_waivers({"position": "K"}).status_code == 422

    def test_user_not_in_league_is_404(self):
        assert _get_waivers({"user_id": "NOBODY"}).status_code == 404


# ---------------------------------------------------------------------------
# Review fixes: week resolution, published points, team codes
# ---------------------------------------------------------------------------

_FULL_PPR_LEAGUE: Dict[str, Any] = {
    **_LEAGUE,
    "scoring_settings": {**_HALF_PPR_SETTINGS, "rec": 1.0},
}


def _with_patched_current_week(cw: Any = None, exc: Optional[Exception] = None):
    kwargs: Dict[str, Any] = {"side_effect": exc} if exc else {"return_value": cw}
    return patch("web.api.routers.sleeper_user._get_current_week", **kwargs)


class TestWeekResolution:
    """Only a live schedule week inside 1-18 counts as the current week."""

    @pytest.mark.parametrize("source", ["fallback", "projections-fallback"])
    def test_same_season_fallback_is_not_a_current_week(self, source):
        # Offseason: get_current_week names the last week with data, same season.
        cw = CurrentWeekResponse(season=SEASON, week=15, source=source)
        with _with_patched_current_week(cw):
            my_week = _get_my_week({"week": None}).json()
            waivers = _get_waivers({"week": None}).json()
            explicit = _get_waivers({"week": None, "horizon": "week"}).json()
        assert my_week["mode"] == "preseason"
        assert my_week["week"] is None
        assert waivers["horizon"] == "season"
        assert waivers["mode"] == "season"
        assert explicit["mode"] == "unavailable"
        assert explicit["unavailable_reason"] == "no_current_week"

    def test_postseason_schedule_week_is_not_a_weekly_board(self):
        cw = CurrentWeekResponse(season=SEASON, week=20, source="schedule")
        with _with_patched_current_week(cw):
            data = _get_waivers({"week": None}).json()
        assert data["horizon"] == "season"

    def test_resolution_failure_is_retryable_unavailable(self):
        with _with_patched_current_week(exc=FileNotFoundError("no schedule")):
            waivers = _get_waivers({"week": None}).json()
            my_week = _get_my_week({"week": None}).json()
        # Not the offseason: no season list, and the caller is told to retry.
        assert waivers["horizon"] == "week"
        assert waivers["mode"] == "unavailable"
        assert waivers["unavailable_reason"] == "week_resolution_failed"
        assert waivers["retryable"] is True
        assert waivers["targets"] == []
        assert my_week["mode"] == "preseason"
        assert "try again" in my_week["message"]


def _published_only_weekly_df() -> pd.DataFrame:
    """Board plus two free agents whose published points differ from their stats.

    - Malik Willis: consensus_fallback row, 11.3 published, NO stat lines.
    - Jaylen Warren: anchored row, 15.0 published, stat lines worth 10.0
      half-PPR (4 receptions).
    """
    rows = [dict(r) for r in _WEEKLY_ROWS]
    willis = _wk("00-0201", "M.Willis", "QB", "MIA", 0.0)
    willis.update(
        projected_points=11.3,
        projected_floor=6.8,
        projected_ceiling=16.4,
        rushing_yards=0.0,
        projection_source="consensus_fallback",
    )
    warren = _wk("00-0202", "J.Warren", "RB", "PIT", 10.0, receptions=4.0)
    warren.update(projected_points=15.0, projected_floor=9.0, projected_ceiling=21.0)
    rows += [willis, warren]
    return pd.DataFrame(rows)


def _published_registry() -> Dict[str, Any]:
    reg = dict(_REGISTRY)
    reg["F4"] = _reg("Malik Willis", "QB", "MIA", "00-0201")
    reg["F5"] = _reg("Jaylen Warren", "RB", "PIT", "00-0202")
    return reg


class TestPublishedPointsKept:
    """League re-score = published points + scoring difference on the stats."""

    def _targets(self, league: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        # The router caches the re-scored board per league id; these tests
        # swap scoring under one id, so start each call cold.
        import web.api.routers.sleeper_user as mod

        mod._CACHE.clear()
        data = _get_waivers(
            league=league,
            registry=_published_registry(),
            weekly_df=_published_only_weekly_df(),
        ).json()
        return {t["player_name"]: t for t in data["targets"]}

    def test_row_without_stat_lines_keeps_published_points(self):
        for league in (_LEAGUE, _FULL_PPR_LEAGUE):
            willis = self._targets(league)["Malik Willis"]
            assert willis["projected_points"] == pytest.approx(11.3)
            assert willis["ceiling"] == pytest.approx(16.4)

    def test_published_points_plus_scoring_difference(self):
        # Half-PPR league = the board's format: published number unchanged.
        assert self._targets(_LEAGUE)["Jaylen Warren"][
            "projected_points"
        ] == pytest.approx(15.0)
        # Full PPR adds 4 rec x 0.5 = +2.0 to the PUBLISHED 15.0 (not to the
        # 10.0 the stat lines rebuild to); bands scale by 17/15.
        warren = self._targets(_FULL_PPR_LEAGUE)["Jaylen Warren"]
        assert warren["projected_points"] == pytest.approx(17.0)
        assert warren["ceiling"] == pytest.approx(23.8)

    def test_my_week_uses_the_same_points(self):
        data = _get_my_week(
            league=_FULL_PPR_LEAGUE,
            registry=_published_registry(),
            weekly_df=_published_only_weekly_df(),
        ).json()
        by_name = {t["player_name"]: t for t in data["waiver_targets"]}
        assert by_name["Malik Willis"]["projected_points"] == pytest.approx(11.3)
        assert by_name["Jaylen Warren"]["projected_points"] == pytest.approx(17.0)


class TestTeamCodeAliases:
    """Sleeper's LAR and the boards' LA are the same team."""

    def _registry(self) -> Dict[str, Any]:
        reg = dict(_REGISTRY)
        reg["F6"] = _reg("Blake Corum", "RB", "LAR", "00-0301")
        return reg

    def test_rams_free_agent_survives_weekly_tiebreak(self):
        rows = [dict(r) for r in _WEEKLY_ROWS]
        rows.append(_wk("00-0301", "B.Corum", "RB", "LA", 12.0))
        kwargs = dict(registry=self._registry(), weekly_df=pd.DataFrame(rows))
        assert "Blake Corum" in _names(_get_waivers(**kwargs).json())
        my_week = _get_my_week(**kwargs).json()
        assert "Blake Corum" in {t["player_name"] for t in my_week["waiver_targets"]}

    def test_rams_free_agent_survives_season_tiebreak(self):
        season_df = pd.concat(
            [
                _make_season_df(),
                pd.DataFrame([_season_row("Blake Corum", "RB", "LA", 120.0)]),
            ],
            ignore_index=True,
        )
        data = _get_waivers(
            {"horizon": "season"}, registry=self._registry(), season_df=season_df
        ).json()
        assert "Blake Corum" in _names(data)

    def test_different_teams_still_rejected(self):
        rows = [dict(r) for r in _WEEKLY_ROWS]
        rows.append(_wk("00-0301", "B.Corum", "RB", "DEN", 12.0))
        data = _get_waivers(registry=self._registry(), weekly_df=pd.DataFrame(rows))
        assert "Blake Corum" not in _names(data.json())
