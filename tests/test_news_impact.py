"""Before/after projection around a news event (web/api/services/news_impact_service)."""

from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from web.api.main import app
from web.api.services import news_impact_service as svc


def _board(root: Path, stamp: str, rows, scoring="half_ppr", week=15, season=2026):
    d = root / f"season={season}" / f"week={week}"
    d.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(
        rows,
        columns=["player_id", "player_name", "position", "recent_team", "projected_points"],
    )
    df["is_bye_week"] = False
    df["injury_status"] = None
    df.to_parquet(d / f"projections_{scoring}_{stamp}.parquet")


STAR = ("A", "Star RB", "RB", "DET")
BACKUP = ("B", "Backup RB", "RB", "DET")
OTHER_TEAM = ("C", "Other RB", "RB", "GB")


def _impact(root, **kw):
    return svc.get_player_impact(
        "A", 2026, 15, event=kw.pop("event", "ruled_out"),
        event_at=kw.pop("event_at", "2026-12-17T12:00:00+00:00"),
        projections_dir=root, **kw,
    )


def test_known_beneficiary_with_two_dated_boards(tmp_path):
    _board(tmp_path, "20261216_100000", [STAR + (15.0,), BACKUP + (6.0,), OTHER_TEAM + (20.0,)])
    _board(tmp_path, "20261218_100000", [STAR + (0.0,), BACKUP + (12.5,), OTHER_TEAM + (20.0,)])
    r = _impact(tmp_path)
    assert r.impact_status == "estimated"
    assert (r.subject.before.points, r.subject.after.points) == (15.0, 0.0)
    assert r.subject.before.as_of.startswith("2026-12-16T10:00:00")
    assert r.beneficiary.player_id == "B"  # same team + position, not GB's RB
    assert (r.beneficiary.before.points, r.beneficiary.after.points) == (6.0, 12.5)
    assert "inference" in r.beneficiary_basis


def test_questionable_has_no_beneficiary(tmp_path):
    _board(tmp_path, "20261216_100000", [STAR + (15.0,), BACKUP + (6.0,)])
    _board(tmp_path, "20261218_100000", [STAR + (11.0,), BACKUP + (7.0,)])
    r = _impact(tmp_path, event="questionable")
    assert r.impact_status == "estimated" and r.beneficiary is None


def test_unknown_impact_when_no_board_after_story(tmp_path):
    _board(tmp_path, "20261216_100000", [STAR + (15.0,), BACKUP + (6.0,)])
    r = _impact(tmp_path)
    assert r.impact_status == "not_estimated"
    assert r.subject.after is None and r.beneficiary.after is None  # no implied zero
    assert "since this story" in r.reason


def test_unknown_impact_when_no_baseline(tmp_path):
    _board(tmp_path, "20261218_100000", [STAR + (0.0,), BACKUP + (12.5,)])
    r = _impact(tmp_path)
    assert r.impact_status == "not_estimated"
    assert "no baseline" in r.reason


def test_no_board_or_no_publish_time(tmp_path):
    assert _impact(tmp_path).impact_status == "not_estimated"
    _board(tmp_path, "20261218_100000", [STAR + (1.0,)])
    r = _impact(tmp_path, event_at=None)
    assert r.impact_status == "not_estimated" and "publish time" in r.reason


def test_endpoint_validates_event():
    client = TestClient(app)
    assert client.get(
        "/api/news/player-impact/A?season=2026&week=15&event=bogus"
    ).status_code == 422
