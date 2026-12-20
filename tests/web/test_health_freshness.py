"""Unit tests for data freshness monitoring endpoint."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pytest

from web.api.routers import health_freshness
from web.api.routers.health_freshness import (
    FreshnessResponse,
    age_in_hours,
    extract_timestamp_from_filename,
    get_freshness,
    set_data_root,
)


@pytest.fixture
def tmp_data_root(tmp_path):
    """Create a temporary data directory structure and set it as the root."""
    root = tmp_path / "data"
    root.mkdir()

    # Create directory structure
    (root / "gold" / "projections").mkdir(parents=True)
    (root / "gold" / "predictions").mkdir(parents=True)
    (root / "gold" / "sentiment").mkdir(parents=True)
    (root / "bronze" / "odds_api" / "snapshots").mkdir(parents=True)
    (root / "external").mkdir(parents=True)

    # Set the root before the test runs
    set_data_root(root)

    yield root

    # Reset after test
    set_data_root(None)


def test_age_in_hours():
    """Test age_in_hours calculation."""
    now = datetime.now(tz=timezone.utc)

    # 1 hour ago
    one_hour_ago = now - timedelta(hours=1)
    assert abs(age_in_hours(one_hour_ago) - 1.0) < 0.01

    # 24 hours ago
    one_day_ago = now - timedelta(days=1)
    assert abs(age_in_hours(one_day_ago) - 24.0) < 0.01

    # 7 days ago
    one_week_ago = now - timedelta(days=7)
    assert abs(age_in_hours(one_week_ago) - 168.0) < 0.1


def test_extract_timestamp_from_filename():
    """Test filename timestamp extraction."""
    # Valid timestamp
    dt = extract_timestamp_from_filename("projections_20260606_123045.parquet")
    assert dt is not None
    assert dt.year == 2026
    assert dt.month == 6
    assert dt.day == 6
    assert dt.hour == 12
    assert dt.minute == 30
    assert dt.second == 45

    # Missing timestamp
    assert extract_timestamp_from_filename("no_timestamp.parquet") is None

    # Malformed timestamp
    assert extract_timestamp_from_filename("file_20260632_999999.parquet") is None


def test_freshness_no_data(tmp_data_root, monkeypatch):
    """Test freshness response when no data exists (off-season semantics).

    ``is_in_season`` is calendar-driven (Sep 1 - Feb 15), so pin it: from
    September this test otherwise flips to the in-season expectations below.
    """
    monkeypatch.setattr(health_freshness, "is_in_season", lambda: False)
    resp = get_freshness()

    assert isinstance(resp, FreshnessResponse)
    assert resp.overall_stale is True  # No projections or rankings
    assert resp.projections.stale is True
    assert resp.projections.age_hours is None
    assert resp.rankings.stale is True
    # Predictions, odds, and sentiment are in-season datasets — non-blocking
    # (stale=False) when missing off-season.
    assert resp.predictions.stale is False
    assert resp.odds.stale is False
    assert resp.sentiment.stale is False


def test_freshness_no_data_in_season(tmp_data_root, monkeypatch):
    """In-season the same missing datasets ARE stale (blocking thresholds)."""
    monkeypatch.setattr(health_freshness, "is_in_season", lambda: True)
    resp = get_freshness()

    assert resp.overall_stale is True
    assert resp.projections.stale is True
    assert resp.predictions.stale is True
    assert resp.odds.stale is True
    assert resp.sentiment.stale is True


def test_freshness_recent_projections(tmp_data_root, monkeypatch):
    """Test freshness when projections are recent (off-season flat scan).

    Pinned off-season: in season the check reads the expected week's board
    instead (see the finding-9 tests below).
    """
    monkeypatch.setattr(health_freshness, "is_in_season", lambda: False)
    # Create a fresh projection file
    now = datetime.now(tz=timezone.utc)
    filename = f"projections_{now.strftime('%Y%m%d_%H%M%S')}.parquet"
    proj_file = tmp_data_root / "gold" / "projections" / filename

    # Write empty parquet (just create file)
    proj_file.write_bytes(b"PAR1")  # Minimal parquet header

    resp = get_freshness()

    # Projections should be fresh (< 1 hour old)
    assert resp.projections.age_hours is not None
    assert resp.projections.age_hours < 1.0
    assert resp.projections.stale is False

    # But still stale overall (no predictions or rankings)
    assert resp.overall_stale is True


def test_freshness_stale_projections_preseason(tmp_data_root, monkeypatch):
    """Test staleness detection in preseason (7-day threshold)."""

    # Fake the season check to be preseason (April)
    def fake_is_in_season():
        return False

    monkeypatch.setattr(
        "web.api.routers.health_freshness.is_in_season",
        fake_is_in_season,
    )

    # Create projection file 8 days old
    old_time = datetime.now(tz=timezone.utc) - timedelta(days=8)
    filename = f"projections_{old_time.strftime('%Y%m%d_%H%M%S')}.parquet"
    proj_file = tmp_data_root / "gold" / "projections" / filename

    proj_file.write_bytes(b"PAR1")
    # Backdate the file
    import os

    os.utime(proj_file, (old_time.timestamp(), old_time.timestamp()))

    resp = get_freshness()

    # Should be stale
    assert resp.projections.age_hours is not None
    assert resp.projections.age_hours > 168  # > 7 days
    assert resp.projections.stale is True
    assert resp.overall_stale is True


def test_freshness_stale_projections_in_season(tmp_data_root, monkeypatch):
    """In season the expected week's board goes stale after one weekly cycle.

    The board is published weekly (Tuesday cron), so the threshold is 8 days,
    not the 26h used for daily datasets.
    """
    monkeypatch.setattr(health_freshness, "is_in_season", lambda: True)
    today = datetime.now(tz=timezone.utc).date()
    _write_schedule(
        tmp_data_root,
        today.year,
        {14: today - timedelta(days=6), 15: today + timedelta(days=2)},
    )
    old_time = datetime.now(tz=timezone.utc) - timedelta(days=9)
    _write_weekly_boards(tmp_data_root, today.year, 15, old_time)

    resp = get_freshness()

    assert resp.projections.age_hours is not None
    assert resp.projections.age_hours > 8 * 24
    assert resp.projections.stale is True
    assert resp.overall_stale is True


def test_freshness_rankings_json(tmp_data_root):
    """Test rankings freshness detection on JSON files."""
    rankings_file = tmp_data_root / "external" / "sleeper_rankings.json"

    rankings_file.write_text(json.dumps({"test": "data"}))

    resp = get_freshness()

    assert resp.rankings.age_hours is not None
    assert resp.rankings.age_hours < 1.0
    assert resp.rankings.stale is False


def test_freshness_odds_non_blocking_preseason(tmp_data_root, monkeypatch):
    """Test that odds are non-blocking (non-stale) in preseason."""

    def fake_is_in_season():
        return False

    monkeypatch.setattr(
        "web.api.routers.health_freshness.is_in_season",
        fake_is_in_season,
    )

    # No odds files at all
    resp = get_freshness()

    # Should be non-blocking -> stale=False
    assert resp.odds.stale is False
    # But overall should still be stale (projections/predictions/rankings)
    assert resp.overall_stale is True


def test_freshness_sentiment_non_blocking_in_season(tmp_data_root, monkeypatch):
    """Test that sentiment is non-blocking in-season when missing."""

    def fake_is_in_season():
        return True

    monkeypatch.setattr(
        "web.api.routers.health_freshness.is_in_season",
        fake_is_in_season,
    )

    # Add fresh projections and predictions for the expected week to pass
    # the blocking thresholds.
    now = datetime.now(tz=timezone.utc)
    today = now.date()
    _write_schedule(
        tmp_data_root,
        today.year,
        {14: today - timedelta(days=6), 15: today + timedelta(days=2)},
    )
    _write_weekly_boards(tmp_data_root, today.year, 15, now)
    _touch(
        tmp_data_root
        / "gold"
        / "predictions"
        / f"season={today.year}"
        / "week=15"
        / f"pred_{now.strftime('%Y%m%d_%H%M%S')}.parquet"
    )

    rank_file = tmp_data_root / "external" / "sleeper_rankings.json"
    rank_file.write_text("{}")

    resp = get_freshness()

    # Sentiment missing in-season IS stale, but it never blocks overall
    assert resp.sentiment.stale is True
    # Overall should be False (all blocking datasets present and fresh)
    assert resp.overall_stale is False


def test_freshness_response_json_serializable(tmp_data_root):
    """Test that the freshness response can be serialized to JSON."""
    resp = get_freshness()

    # Should be able to serialize
    json_str = resp.model_dump_json()
    assert json_str is not None

    # Should be able to deserialize
    parsed = json.loads(json_str)
    assert "projections" in parsed
    assert "overall_stale" in parsed
    assert "generated_at" in parsed


def test_freshness_generated_at_is_recent(tmp_data_root):
    """Test that generated_at timestamp is recent."""
    resp = get_freshness()

    generated = datetime.fromisoformat(resp.generated_at)
    now = datetime.now(tz=timezone.utc)

    # Should be within 1 second
    delta = abs((now - generated).total_seconds())
    assert delta < 1.0


def test_freshness_multiple_files_picks_newest(tmp_data_root, monkeypatch):
    """Test that multiple files are scanned and newest is selected (off-season)."""
    monkeypatch.setattr(health_freshness, "is_in_season", lambda: False)
    # Create 3 projection files at different times
    base_time = datetime.now(tz=timezone.utc)

    times = [
        base_time - timedelta(hours=3),
        base_time - timedelta(hours=1),  # Newest
        base_time - timedelta(hours=2),
    ]

    import os

    for i, t in enumerate(times):
        filename = f"proj_{i}_{t.strftime('%Y%m%d_%H%M%S')}.parquet"
        proj_file = tmp_data_root / "gold" / "projections" / filename
        proj_file.write_bytes(b"PAR1")
        os.utime(proj_file, (t.timestamp(), t.timestamp()))

    resp = get_freshness()

    # Should be ~1 hour old (the newest one)
    assert resp.projections.age_hours is not None
    assert 0.5 < resp.projections.age_hours < 1.5


def test_freshness_endpoint_integration():
    """Integration test: hit the actual endpoint via FastAPI test client."""
    pytest.importorskip("fastapi.testclient")

    from fastapi.testclient import TestClient

    from web.api.main import app

    client = TestClient(app)
    response = client.get("/api/health/freshness")

    assert response.status_code == 200
    data = response.json()

    assert "projections" in data
    assert "predictions" in data
    assert "rankings" in data
    assert "odds" in data
    assert "sentiment" in data
    assert "overall_stale" in data
    assert "generated_at" in data

    # Validate structure
    for dataset_name in [
        "projections",
        "predictions",
        "rankings",
        "odds",
        "sentiment",
    ]:
        dataset = data[dataset_name]
        assert "age_hours" in dataset or dataset["age_hours"] is None
        assert isinstance(dataset["stale"], bool)


# ---------------------------------------------------------------------------
# Audit 2026-12-20 finding 9: in season, check the EXPECTED week's board, and
# measure each dataset against its own job's cadence.
# ---------------------------------------------------------------------------


def _write_schedule(root: Path, season: int, weeks: dict) -> None:
    """Write a minimal schedule parquet: {week: gameday (date)}."""
    import pandas as pd

    sched_dir = root / "bronze" / "schedules" / f"season={season}"
    sched_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "game_type": ["REG"] * len(weeks),
            "week": list(weeks),
            "gameday": [d.isoformat() for d in weeks.values()],
        }
    ).to_parquet(sched_dir / "schedules_20260801_000000.parquet", index=False)


def _touch(path: Path, mtime: Optional[datetime] = None) -> Path:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"PAR1")
    if mtime is not None:
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))
    return path


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y%m%d_%H%M%S")


@pytest.fixture
def in_season_week15(tmp_data_root, monkeypatch):
    """In season; the schedule says week 15 is the upcoming week."""
    monkeypatch.setattr(health_freshness, "is_in_season", lambda: True)
    today = datetime.now(tz=timezone.utc).date()
    season = today.year
    _write_schedule(
        tmp_data_root,
        season,
        {14: today - timedelta(days=6), 15: today + timedelta(days=2)},
    )
    return season


def _write_weekly_boards(root: Path, season: int, week: int, made: datetime) -> None:
    week_dir = root / "gold" / "projections" / f"season={season}" / f"week={week}"
    for fmt in ("half_ppr", "ppr", "standard"):
        _touch(week_dir / f"projections_{fmt}_{_ts(made)}.parquet")


def test_fresh_clone_reports_expected_weekly_board_not_preseason(
    tmp_data_root, in_season_week15
):
    """A newer preseason file must not stand in for the week's board.

    Fresh-clone layout: every file shares one mtime (clone time). The weekly
    board for the expected week is 3 days old by its filename; the preseason
    file was written today. The check must report the weekly board, aged by
    its filename timestamp.
    """
    now = datetime.now(tz=timezone.utc)
    clone_time = now
    season = in_season_week15
    made = now - timedelta(days=3)
    week_dir = tmp_data_root / "gold" / "projections" / f"season={season}" / "week=15"
    for fmt in ("half_ppr", "ppr", "standard"):
        _touch(week_dir / f"projections_{fmt}_{_ts(made)}.parquet", clone_time)
    _touch(
        tmp_data_root
        / "gold"
        / "projections"
        / "preseason"
        / f"season={season}"
        / f"season_proj_half_ppr_{_ts(now)}.parquet",
        clone_time,
    )

    resp = get_freshness()

    assert resp.projections.newest_file == f"projections_half_ppr_{_ts(made)}.parquet"
    assert 71 < resp.projections.age_hours < 73
    # Weekly cadence: a 3-day-old board for the expected week is on time.
    assert resp.projections.stale is False


def test_missing_expected_weekly_board_is_stale_despite_fresh_preseason(
    tmp_data_root, in_season_week15
):
    """Week 14's board exists, week 15's doesn't: stale, never masked."""
    now = datetime.now(tz=timezone.utc)
    season = in_season_week15
    _write_weekly_boards(tmp_data_root, season, 14, now - timedelta(days=6))
    _touch(
        tmp_data_root
        / "gold"
        / "projections"
        / "preseason"
        / f"season={season}"
        / f"season_proj_half_ppr_{_ts(now)}.parquet"
    )

    resp = get_freshness()

    assert resp.projections.stale is True
    assert resp.projections.newest_file is None
    assert resp.projections.age_hours is None
    assert "week 15" in (resp.projections.detail or "")
    assert resp.overall_stale is True


def test_missing_derived_format_is_stale(tmp_data_root, in_season_week15):
    """half_ppr published but ppr/standard missing for the week: stale."""
    now = datetime.now(tz=timezone.utc)
    season = in_season_week15
    _touch(
        tmp_data_root
        / "gold"
        / "projections"
        / f"season={season}"
        / "week=15"
        / f"projections_half_ppr_{_ts(now)}.parquet"
    )

    resp = get_freshness()

    assert resp.projections.stale is True
    assert "ppr" in (resp.projections.detail or "")


def test_weekly_predictions_three_days_old_not_stale(tmp_data_root, in_season_week15):
    """Predictions run weekly (Tuesday cron): 3 days old is on schedule."""
    made = datetime.now(tz=timezone.utc) - timedelta(days=3)
    season = in_season_week15
    _touch(
        tmp_data_root
        / "gold"
        / "predictions"
        / f"season={season}"
        / "week=15"
        / f"predictions_{_ts(made)}.parquet"
    )

    resp = get_freshness()

    assert resp.predictions.stale is False
    assert 71 < resp.predictions.age_hours < 73


def test_weekly_predictions_zero_padded_week_dir(tmp_data_root, in_season_week15):
    """Prediction partitions exist as both week=7 and week=07."""
    made = datetime.now(tz=timezone.utc) - timedelta(days=1)
    season = in_season_week15
    today = made.date() + timedelta(days=1)
    _write_schedule(
        tmp_data_root,
        season,
        {6: today - timedelta(days=6), 7: today + timedelta(days=2)},
    )
    _touch(
        tmp_data_root
        / "gold"
        / "predictions"
        / f"season={season}"
        / "week=07"
        / f"predictions_{_ts(made)}.parquet"
    )
    assert get_freshness().predictions.stale is False


def test_weekly_predictions_for_previous_week_only_is_stale(
    tmp_data_root, in_season_week15
):
    """A fresh file for the wrong week does not satisfy the expected week."""
    made = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    season = in_season_week15
    _touch(
        tmp_data_root
        / "gold"
        / "predictions"
        / f"season={season}"
        / "week=14"
        / f"predictions_{_ts(made)}.parquet"
    )

    assert get_freshness().predictions.stale is True


def test_daily_dataset_30h_old_in_season_is_stale(tmp_data_root, in_season_week15):
    """Odds/sentiment are daily jobs: 30h without a file is stale."""
    old = datetime.now(tz=timezone.utc) - timedelta(hours=30)
    _touch(
        tmp_data_root / "bronze" / "odds_api" / "snapshots" / f"odds_{_ts(old)}.parquet"
    )
    _touch(tmp_data_root / "gold" / "sentiment" / f"sentiment_{_ts(old)}.parquet")

    resp = get_freshness()

    assert resp.odds.stale is True
    assert resp.sentiment.stale is True


def test_unresolvable_expected_week_reads_stale_not_500(tmp_path, monkeypatch):
    """A resolver failure must mark the weekly datasets stale, not raise."""
    from web.api.routers import health_freshness as hf

    def boom(_root):
        raise RuntimeError("schedule parquet unreadable")

    monkeypatch.setattr(hf, "expected_week", boom)
    monkeypatch.setattr(hf, "is_in_season", lambda: True)
    hf.set_data_root(tmp_path)
    try:
        resp = hf.get_freshness()
    finally:
        hf.set_data_root(None)
    weekly = [
        d for d in resp.model_dump().values() if isinstance(d, dict) and d.get("detail")
    ]
    assert weekly and all(d["stale"] for d in weekly)
    assert all("expected week unresolved" in d["detail"] for d in weekly)
