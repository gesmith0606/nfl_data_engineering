"""Weekly boards carry the season/week of their partition (audit 2026-12-20, Finding 2).

The committed 2026 Week 15 half_ppr board had a null ``season`` on 391 of 396
rows, and the bye/injury invariants zeroed ``proj_season``/``proj_week`` on
sidelined rows. The derivation then raised on the first row's NaN season (so
ppr/standard were never written), the API served season 0, and the
completeness check accepted the lone half_ppr file as a full week.
"""

import sys
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import check_data_completeness as cdc  # noqa: E402
import generate_projections as gp  # noqa: E402
from scoring_derivation import derive_board, derive_week_dir  # noqa: E402
from web.api.routers import projections as projections_router  # noqa: E402
from web.api.services import projection_service as ps  # noqa: E402

SEASON = 2026
WEEK = 15
TS = "20261216_023816"


def _board(season_values=None) -> pd.DataFrame:
    """Three-row half_ppr board; ``season`` null except the fallback row."""
    if season_values is None:
        season_values = [None, None, float(SEASON)]
    return pd.DataFrame(
        {
            "player_id": ["wr", "qb", "te_fb"],
            "player_name": ["WR One", "QB One", "TE Fall"],
            "position": ["WR", "QB", "TE"],
            "recent_team": ["SF", "BUF", "DET"],
            "proj_season": [SEASON] * 3,
            "proj_week": [WEEK] * 3,
            "proj_receptions": [6.0, 0.0, 0.0],
            "projected_points": [15.0, 20.0, 5.0],
            "projected_floor": [8.0, 12.0, 2.0],
            "projected_ceiling": [24.0, 30.0, 9.0],
            "projection_source": ["hybrid", "heuristic", "consensus_fallback"],
            "position_rank": [1, 1, 1],
            "overall_rank": [2, 1, 3],
            "ranking_score": [15.0, 20.0, 5.0],
            "week": [WEEK] * 3,
            "season": pd.array(season_values, dtype="float64"),
        }
    )


def _week_dir(root: Path, season: int = SEASON, week: int = WEEK) -> Path:
    d = root / "gold" / "projections" / f"season={season}" / f"week={week}"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# scoring_derivation: partition is the source of truth
# ---------------------------------------------------------------------------


def test_null_season_board_derives_from_partition_keys():
    for fmt in ("ppr", "standard"):
        out = derive_board(_board(), fmt, season=SEASON, week=WEEK)
        assert out["season"].notna().all()
        assert set(out["season"].astype(int)) == {SEASON}
        assert set(out["week"].astype(int)) == {WEEK}


def test_derive_week_dir_parses_partition_from_path(tmp_path):
    d = _week_dir(tmp_path)
    _board().to_parquet(d / f"projections_half_ppr_{TS}.parquet", index=False)
    written = derive_week_dir(d)
    assert sorted(p.name for p in written) == [
        f"projections_ppr_{TS}.parquet",
        f"projections_standard_{TS}.parquet",
    ]
    for p in written:
        df = pd.read_parquet(p)
        assert set(df["season"].astype(int)) == {SEASON}
        assert set(df["week"].astype(int)) == {WEEK}


def test_conflicting_season_raises():
    bad = _board(season_values=[2025.0, None, float(SEASON)])
    with pytest.raises(ValueError, match="season"):
        derive_board(bad, "ppr", season=SEASON, week=WEEK)


def test_conflicting_week_raises():
    bad = _board()
    bad.loc[0, "week"] = 14
    with pytest.raises(ValueError, match="week"):
        derive_board(bad, "ppr", season=SEASON, week=WEEK)


def test_derive_board_without_partition_tolerates_null_first_row():
    # Callers that do not pass the partition (the Sunday refresh) used to
    # raise ValueError on int(NaN) from the first row.
    out = derive_board(_board(), "ppr")
    assert set(out["season"].dropna().astype(int)) <= {SEASON}


# ---------------------------------------------------------------------------
# generate_projections: invariants keep identifiers, writer stamps keys
# ---------------------------------------------------------------------------


def test_injury_and_bye_zeroing_keep_identifier_columns():
    df = _board()
    df["is_bye_week"] = [True, False, False]
    df["injury_multiplier"] = [1.0, 0.0, 1.0]
    out, revived_bye, resurrected = gp.enforce_sidelined_invariants(df)
    assert revived_bye == 1 and resurrected == 1
    for pid in ("wr", "qb"):
        row = out.set_index("player_id").loc[pid]
        assert row["projected_points"] == 0.0
        assert row["proj_receptions"] == 0.0
        assert row["proj_season"] == SEASON
        assert row["proj_week"] == WEEK
    # untouched row keeps its points
    assert out.set_index("player_id").loc["te_fb", "projected_points"] == 5.0


def test_stamp_partition_keys_fills_every_row():
    df = _board()
    df.loc[0, ["proj_season", "proj_week"]] = 0
    out = gp.stamp_partition_keys(df, SEASON, WEEK)
    for col, val in (
        ("season", SEASON),
        ("week", WEEK),
        ("proj_season", SEASON),
        ("proj_week", WEEK),
    ):
        assert out[col].notna().all()
        assert set(out[col].astype(int)) == {val}


# ---------------------------------------------------------------------------
# API: archived null-season rows serve the partition season, never 0
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    gold = tmp_path / "gold" / "projections"
    monkeypatch.setattr(ps, "GOLD_PROJECTIONS_DIR", gold)
    monkeypatch.setattr(ps, "is_db_enabled", lambda: False)
    app = FastAPI()
    app.include_router(projections_router.router, prefix="/api")
    c = TestClient(app)
    c.root = tmp_path
    return c


def test_api_serves_partition_season_for_null_season_board(client):
    d = _week_dir(client.root)
    board = _board()
    board = board.drop(columns=["proj_season"])  # keep only the null season col
    board.to_parquet(d / f"projections_half_ppr_{TS}.parquet", index=False)
    df = ps._get_projections_parquet(SEASON, WEEK, "half_ppr")
    assert df["season"].notna().all()
    assert set(df["season"].astype(int)) == {SEASON}
    assert set(df["week"].astype(int)) == {WEEK}

    body = client.get(
        f"/api/projections?season={SEASON}&week={WEEK}&scoring=half_ppr&limit=50"
    ).json()
    assert body["projections"]
    assert {p["season"] for p in body["projections"]} == {SEASON}


# ---------------------------------------------------------------------------
# Completeness: a week needs all three formats from one source run
# ---------------------------------------------------------------------------


def _check(tmp_path):
    with mock.patch.object(cdc, "DATA_ROOT", tmp_path):
        return cdc.check_latest_weekly_gold()


def test_completeness_fails_with_only_half_ppr(tmp_path):
    d = _week_dir(tmp_path)
    _board().to_parquet(d / f"projections_half_ppr_{TS}.parquet", index=False)
    result = _check(tmp_path)
    assert result.passed is False
    assert "ppr" in result.message and "standard" in result.message


def test_completeness_passes_with_three_formats_sharing_timestamp(tmp_path):
    d = _week_dir(tmp_path)
    _board().to_parquet(d / f"projections_half_ppr_{TS}.parquet", index=False)
    derive_week_dir(d)
    result = _check(tmp_path)
    assert result.passed is True, result.message


def test_completeness_fails_when_formats_come_from_different_runs(tmp_path):
    d = _week_dir(tmp_path)
    _board().to_parquet(d / f"projections_half_ppr_{TS}.parquet", index=False)
    derive_week_dir(d)
    # a newer half_ppr run whose derived formats were never written
    _board().to_parquet(d / "projections_half_ppr_20261217_090000.parquet", index=False)
    assert _check(tmp_path).passed is False


def test_completeness_fails_when_keys_disagree(tmp_path):
    d = _week_dir(tmp_path)
    _board().to_parquet(d / f"projections_half_ppr_{TS}.parquet", index=False)
    derive_week_dir(d)
    ppr = pd.read_parquet(d / f"projections_ppr_{TS}.parquet")
    ppr.iloc[:2].to_parquet(d / f"projections_ppr_{TS}.parquet", index=False)
    result = _check(tmp_path)
    assert result.passed is False
    assert "player" in result.message


def test_completeness_fails_on_conflicting_season(tmp_path):
    d = _week_dir(tmp_path)
    _board(season_values=[2025.0, None, None]).to_parquet(
        d / f"projections_half_ppr_{TS}.parquet", index=False
    )
    for fmt in ("ppr", "standard"):
        _board().to_parquet(d / f"projections_{fmt}_{TS}.parquet", index=False)
    result = _check(tmp_path)
    assert result.passed is False
    assert "season" in result.message
