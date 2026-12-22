"""
Tests for GET /api/news/most-added (NFL Pulse): Sleeper's 24-hour trending
adds, read from the newest stored Bronze snapshot.
"""

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(_PROJECT_ROOT / "src"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from web.api.main import app  # noqa: E402
from web.api.services import news_service  # noqa: E402

client = TestClient(app)


def _item(name, adds, player_id="00-0000001", position="RB", team="SEA"):
    return {
        "sleeper_player_id": "1",
        "resolved_player_id": player_id,
        "player_name": name,
        "team": team,
        "position": position,
        "trending_count": adds,
    }


def _snapshot(root, season, stamp, items):
    path = root / "sleeper" / f"season={season}" / f"sleeper_news_{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    fetched = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:00:00+00:00"
    path.write_text(json.dumps({"fetched_at": fetched, "items": items}))
    return path


def test_newest_snapshot_by_filename_across_seasons(tmp_path, monkeypatch):
    monkeypatch.setattr(news_service, "_BRONZE_SENTIMENT_DIR", tmp_path)
    _snapshot(tmp_path, 2026, "20261222_121441", [_item("New Guy", 100)])
    # Written later (newer mtime) but named older: the name decides.
    _snapshot(tmp_path, 2025, "20260201_120000", [_item("Old Guy", 900)])

    out = news_service.get_most_added()

    assert [p["player_name"] for p in out["players"]] == ["New Guy"]
    assert out["fetched_at"] == "2026-12-22T12:00:00+00:00"
    assert out["source"] == "sleeper"
    assert out["lookback_hours"] == 24


def test_sorted_by_adds_with_unresolved_id_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(news_service, "_BRONZE_SENTIMENT_DIR", tmp_path)
    _snapshot(
        tmp_path,
        2026,
        "20261222_121441",
        [
            _item("Second", 50),
            _item("Rookie", 80, player_id=None, position="QB", team="LV"),
            _item("", 999),
            _item("Nobody Added", 0),
        ],
    )

    players = news_service.get_most_added()["players"]

    assert players == [
        {
            "player_id": None,
            "player_name": "Rookie",
            "team": "LV",
            "position": "QB",
            "adds": 80,
        },
        {
            "player_id": "00-0000001",
            "player_name": "Second",
            "team": "SEA",
            "position": "RB",
            "adds": 50,
        },
    ]
    assert len(news_service.get_most_added(limit=1)["players"]) == 1


def test_unreadable_newest_snapshot_falls_back_with_its_own_age(tmp_path, monkeypatch):
    monkeypatch.setattr(news_service, "_BRONZE_SENTIMENT_DIR", tmp_path)
    _snapshot(tmp_path, 2026, "20261221_121450", [_item("Yesterday", 10)])
    _snapshot(tmp_path, 2026, "20261222_121441", []).write_text("{not json")

    out = news_service.get_most_added()

    assert [p["player_name"] for p in out["players"]] == ["Yesterday"]
    assert out["fetched_at"] == "2026-12-21T12:00:00+00:00"


@pytest.mark.parametrize("fetched_at", [None, "yesterday", 1766404800])
def test_snapshot_without_a_usable_time_falls_back(tmp_path, monkeypatch, fetched_at):
    monkeypatch.setattr(news_service, "_BRONZE_SENTIMENT_DIR", tmp_path)
    _snapshot(tmp_path, 2026, "20261221_121450", [_item("Yesterday", 10)])
    newest = _snapshot(tmp_path, 2026, "20261222_121441", [])
    newest.write_text(
        json.dumps({"fetched_at": fetched_at, "items": [_item("Undated", 99)]})
    )

    out = news_service.get_most_added()

    assert [p["player_name"] for p in out["players"]] == ["Yesterday"]


def test_no_snapshot_is_empty_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(news_service, "_BRONZE_SENTIMENT_DIR", tmp_path)

    resp = client.get("/api/news/most-added")

    assert resp.status_code == 200
    assert resp.json() == {
        "source": "sleeper",
        "lookback_hours": 24,
        "fetched_at": None,
        "players": [],
    }


def test_endpoint_returns_players_and_bounds_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(news_service, "_BRONZE_SENTIMENT_DIR", tmp_path)
    _snapshot(tmp_path, 2026, "20261222_121441", [_item("A", 5), _item("B", 7)])

    resp = client.get("/api/news/most-added?limit=1")

    assert resp.status_code == 200
    assert resp.json()["players"][0]["player_name"] == "B"
    assert client.get("/api/news/most-added?limit=0").status_code == 422
