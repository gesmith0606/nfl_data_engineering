"""Regression tests for audit 2026-12-20 findings 1, 2 (workflow part) and 4.

Finding 1: the Tuesday pipeline built week W's board before week W's consensus
feed was ingested. Finding 2: a failed ppr/standard derivation ended green.
Finding 4: Sunday refreshes committed after the day's only deploy.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_same_week_consensus as feed  # noqa: E402
import check_served_snapshot as served  # noqa: E402

WORKFLOWS = Path(".github/workflows")
NOW = datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc)


def _touch(root: Path, layer: str, week_dir: str, name: str) -> None:
    path = root / feed.LAYER_DIRS[layer] / "season=2026" / week_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")


# --- finding 1: same-week consensus check -------------------------------


def test_prior_week_snapshot_does_not_satisfy_the_check(tmp_path: Path) -> None:
    """The week-15 failure: only week 14's feed was on disk."""
    _touch(tmp_path, "bronze", "week=14", "sleeper_20261208_141350.parquet")
    problems = feed.check(str(tmp_path), 2026, 15, ["bronze"], 6.0, NOW)
    assert len(problems) == 1 and "no consensus file" in problems[0]


def test_stale_same_week_snapshot_fails_then_fresh_one_passes(tmp_path: Path) -> None:
    """Sunday's capture is filed under the upcoming week, so week=15 can
    exist on Tuesday and still predate the weekend's games."""
    _touch(tmp_path, "bronze", "week=15", "sleeper_20261213_120500.parquet")
    stale = feed.check(str(tmp_path), 2026, 15, ["bronze"], 6.0, NOW)
    assert len(stale) == 1 and "captured" in stale[0]

    _touch(tmp_path, "bronze", "week=15", "sleeper_20261215_090500.parquet")
    assert feed.check(str(tmp_path), 2026, 15, ["bronze"], 6.0, NOW) == []


def test_both_layers_are_required_and_unpadded_weeks_are_found(tmp_path: Path) -> None:
    _touch(tmp_path, "bronze", "week=5", "sleeper_20261215_090500.parquet")
    problems = feed.check(str(tmp_path), 2026, 5, ["bronze", "silver"], 6.0, NOW)
    assert len(problems) == 1 and problems[0].startswith("silver")

    _touch(
        tmp_path, "silver", "week=05", "external_projections_20261215_090700.parquet"
    )
    assert feed.check(str(tmp_path), 2026, 5, ["bronze", "silver"], 6.0, NOW) == []


def test_feed_cli_exit_codes(tmp_path: Path) -> None:
    args = ["--season", "2026", "--week", "15", "--root", str(tmp_path)]
    assert feed.main(args) == 1


# --- finding 4: served snapshot check ------------------------------------


def _board(root: Path, week: int, name: str) -> None:
    path = root / "data" / "gold" / "projections" / "season=2026" / f"week={week}"
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_bytes(b"")


def test_expected_board_is_newest_half_ppr_by_filename(tmp_path: Path) -> None:
    _board(tmp_path, 13, "projections_half_ppr_20261201_092334.parquet")
    _board(tmp_path, 13, "projections_half_ppr_20261206_165012.parquet")
    _board(tmp_path, 13, "projections_ppr_20261207_000000.parquet")
    _board(tmp_path, 12, "projections_half_ppr_20261124_091500.parquet")
    board = served.expected_board(str(tmp_path))
    assert board is not None
    assert (board.season, board.week) == (2026, 13)
    assert board.name == "projections_half_ppr_20261206_165012.parquet"


def test_tuesday_board_served_after_a_sunday_refresh_is_not_current() -> None:
    expected = served.Board(
        2026, 13, "20261206_165012", "projections_half_ppr_20261206_165012.parquet"
    )
    assert not served.is_current(
        "projections_half_ppr_20261201_092334.parquet", expected
    )
    assert not served.is_current(None, expected)
    assert not served.is_current("projections_ppr_20261206_165012.parquet", expected)
    assert served.is_current(expected.name, expected)
    # main moved on after this checkout: a newer served board is fine.
    assert served.is_current("projections_half_ppr_20261206_170000.parquet", expected)


def test_wait_polls_until_the_rebuilt_image_answers() -> None:
    expected = served.Board(
        2026, 13, "20261206_165012", "projections_half_ppr_20261206_165012.parquet"
    )
    answers = iter(
        [None, "projections_half_ppr_20261201_092334.parquet", expected.name]
    )
    ticks = iter(range(100))
    got = served.wait_for_snapshot(
        expected,
        lambda: next(answers),
        timeout_s=50,
        interval_s=1,
        sleep=lambda _s: None,
        clock=lambda: next(ticks),
    )
    assert got == expected.name


def test_wait_gives_up_at_the_deadline_with_the_old_board() -> None:
    expected = served.Board(
        2026, 13, "20261206_165012", "projections_half_ppr_20261206_165012.parquet"
    )
    old = "projections_half_ppr_20261201_092334.parquet"
    ticks = iter(range(100))
    got = served.wait_for_snapshot(
        expected,
        lambda: old,
        timeout_s=3,
        interval_s=1,
        sleep=lambda _s: None,
        clock=lambda: next(ticks),
    )
    assert got == old and not served.is_current(got, expected)


# --- workflow wiring -------------------------------------------------------


@pytest.fixture(scope="module")
def weekly() -> dict:
    return yaml.safe_load((WORKFLOWS / "weekly-pipeline.yml").read_text())


def _steps(doc: dict, job: str) -> list:
    return doc["jobs"][job]["steps"]


def _index(steps: list, fragment: str) -> int:
    return next(i for i, s in enumerate(steps) if fragment in s.get("name", ""))


def test_weekly_fetches_the_feed_before_building_the_board(weekly: dict) -> None:
    job = next(
        name
        for name, body in weekly["jobs"].items()
        if any(s.get("id") == "gold_projections" for s in body.get("steps", []))
    )
    steps = _steps(weekly, job)
    feed_i = _index(steps, "same-week external projections")
    assert feed_i < _index(steps, "Gold — generate projections")
    assert feed_i < _index(steps, "Sanity check — weekly projections")
    run = steps[feed_i]["run"]
    assert "ingest_external_projections_sleeper.py" in run
    assert "check_same_week_consensus.py" in run
    assert "for attempt in 1 2 3" in run
    assert "gh issue create" in run

    commit = steps[_index(steps, "Commit Gold projections")]["run"]
    assert "git add data/bronze/external_projections/" in commit
    assert "git add data/silver/external_projections/" in commit


def test_failed_derivation_can_no_longer_finish_green(weekly: dict) -> None:
    job = next(
        name
        for name, body in weekly["jobs"].items()
        if any(s.get("id") == "derive_scoring_boards" for s in body.get("steps", []))
    )
    steps = _steps(weekly, job)
    derive = next(s for s in steps if s.get("id") == "derive_scoring_boards")
    assert "|| echo" not in derive["run"]

    gate_i = _index(steps, "ppr + standard boards were derived")
    gate = steps[gate_i]
    assert "steps.derive_scoring_boards.outcome != 'success'" in gate["if"]
    assert "exit 1" in gate["run"]
    assert not gate.get("continue-on-error")
    # The half_ppr board still publishes: the gate sits after the commit.
    assert gate_i > _index(steps, "Commit Gold projections")


def test_sunday_refresh_dispatches_a_deploy_when_it_pushed() -> None:
    doc = yaml.safe_load((WORKFLOWS / "sunday-refresh.yml").read_text())
    assert doc["permissions"]["actions"] == "write"
    steps = _steps(doc, "refresh")
    commit_i = _index(steps, "Commit refreshed projections")
    assert steps[commit_i]["id"] == "commit_refresh"
    assert "pushed=true" in steps[commit_i]["run"]
    trigger_i = _index(steps, "Trigger backend refresh")
    assert trigger_i > commit_i
    trigger = steps[trigger_i]
    assert trigger["if"] == "steps.commit_refresh.outputs.pushed == 'true'"
    assert "gh workflow run deploy-web.yml --ref main" in trigger["run"]
    assert not trigger.get("continue-on-error")


def test_deploy_verifies_the_served_board_and_stops_hiding_push_failures() -> None:
    text = (WORKFLOWS / "deploy-web.yml").read_text()
    doc = yaml.safe_load(text)
    assert "workflow_dispatch" in doc[True]  # PyYAML reads the `on:` key as True
    steps = _steps(doc, "deploy-backend")
    verify_i = _index(steps, "Verify the served weekly board")
    assert verify_i > _index(steps, "Probe bridge /api/health")
    assert "check_served_snapshot.py" in steps[verify_i]["run"]
    assert not steps[verify_i].get("continue-on-error")

    refresh = steps[_index(steps, "Refresh HF Spaces bridge")]["run"]
    assert 'grep -v "credential" || true' not in refresh
    assert "Push to the HF Space was rejected" in refresh
