"""Player search by full name (web/api/services/projection_service.py)."""

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from web.api.main import app
from web.api.services import projection_service

client = TestClient(app)

STATS = [
    # id, full name, position, team, week, points
    ("00-1", "Josh Allen", "QB", "BUF", 1, 30.0),
    ("00-2", "Lamar Jackson", "QB", "BAL", 1, 25.0),
    ("00-3", "Keenan Allen", "WR", "LAC", 1, 10.0),
    ("00-3", "Keenan Allen", "WR", "CHI", 2, 10.0),
    ("00-4", "A.J. Brown", "WR", "NE", 1, 12.0),
    ("00-5", "Kenneth Walker III", "RB", "KC", 1, 11.0),
    ("00-6", "Josh Allen", "LB", "JAX", 1, 0.0),
]


@pytest.fixture(autouse=True)
def bronze(tmp_path, monkeypatch):
    players = tmp_path / "bronze" / "players"
    weekly = players / "weekly" / "season=2026"
    rosters = players / "rosters" / "season=2026"
    weekly.mkdir(parents=True)
    rosters.mkdir(parents=True)
    cols = ["player_id", "player_display_name", "position", "recent_team", "week"]
    # Newest week first: "latest team" must mean the week, not the row order.
    pd.DataFrame(STATS[::-1], columns=cols + ["fantasy_points_ppr"]).to_parquet(
        weekly / "player_weekly_20261222_091357.parquet"
    )
    pd.DataFrame(
        [("00-3", "Keenan Allen", "WR", "SEA"), ("00-7", "Bench Guy", "TE", "NYG")],
        columns=["player_id", "player_name", "position", "team"],
    ).to_parquet(rosters / "rosters_20260430_174712.parquet")
    monkeypatch.setattr(projection_service, "DATA_DIR", tmp_path)


def _ids(query, params="&season=2026&week=16"):
    resp = client.get(f"/api/players/search?q={query}{params}")
    assert resp.status_code == 200
    return [p["player_id"] for p in resp.json()]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("Josh Allen", ["00-1"]),  # full name; the linebacker is not listed
        ("J.Allen", ["00-1"]),  # the boards' short name
        ("lamar", ["00-2"]),  # partial, and not on the week's board
        ("AJ Brown", ["00-4"]),
        ("Kenneth Walker", ["00-5"]),
        ("allen", ["00-1", "00-3"]),  # most points first
        ("Bench Guy", ["00-7"]),  # on a roster, never played
        ("Nobody Real", []),
        ("...", []),
    ],
)
def test_search(query, expected):
    assert _ids(query) == expected


def test_team_is_the_latest_one_played_for():
    hit = client.get("/api/players/search?q=Keenan Allen&season=2026&week=16").json()[0]
    assert hit["team"] == "CHI"


def test_defaults_to_the_current_season(monkeypatch):
    class Now:
        season, week = 2026, 16

    monkeypatch.setattr("web.api.routers.players.get_current_week", lambda: Now)
    assert _ids("Lamar Jackson", params="") == ["00-2"]


def test_season_without_names_searches_the_board(monkeypatch):
    board = pd.DataFrame(
        [("00-9", "O.Timer", "GB", "QB")],
        columns=["player_id", "player_name", "team", "position"],
    )
    monkeypatch.setattr(projection_service, "_search_players_parquet", lambda *a: board)
    monkeypatch.setattr(projection_service, "is_db_enabled", lambda: False)
    assert _ids("timer", params="&season=2015&week=1") == ["00-9"]


def test_history_names_a_player_who_was_never_projected(monkeypatch):
    monkeypatch.setattr(
        projection_service, "get_player_projection_weeks", lambda *a: ({}, True)
    )
    monkeypatch.setattr(
        projection_service,
        "get_player_game_log",
        lambda *a: pd.DataFrame({"week": [1], "fantasy_points": [9.0]}),
    )
    out = projection_service.get_player_projection_history("00-2", 2026)
    assert (out["player_name"], out["team"], out["position"]) == (
        "Lamar Jackson",
        "BAL",
        "QB",
    )
