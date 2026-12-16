"""ESPN bid history must read over the .env cookies before it opens a browser.

Weeks 13 and 15 2026: the Playwright profile was logged out, the cookies were
valid, and La Liga still printed "no transaction history -- no bids computed".
"""

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "waiver_wire", REPO / "scripts" / "waiver_wire.py"
)
ww = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ww)


def _payload():
    return {
        "settings": {"acquisitionSettings": {"acquisitionBudget": 100}},
        "teams": [{"id": 1, "transactionCounter": {"acquisitionBudgetSpent": 78}}],
        "transactions": [],
    }


def test_cookies_are_used_and_the_browser_is_never_opened(monkeypatch):
    from src import espn_league

    calls = []

    def fetch_league(league_id, season, views=None, cookies=None, scoring_period=None):
        calls.append((tuple(views), scoring_period, cookies))
        return _payload()

    def no_browser():
        raise AssertionError("the browser must not be opened when cookies exist")

    monkeypatch.setattr(espn_league, "cookies_from_env", lambda: {"espn_s2": "x"})
    monkeypatch.setattr(espn_league, "fetch_league", fetch_league)
    monkeypatch.setattr(ww, "shared_browser", no_browser)

    _moves, faab, payload, _tx = ww.espn_player_moves("1493260", 2026, 1, 2, {}, {})

    assert faab == 22
    assert payload["settings"]["acquisitionSettings"]["acquisitionBudget"] == 100
    assert calls[0][0] == ("mSettings", "mTeam", "mRoster")
    assert [c[1] for c in calls[1:]] == [0, 1, 2]
    assert all(c[2] == {"espn_s2": "x"} for c in calls)


def test_without_cookies_it_still_falls_back_to_the_browser(monkeypatch, capsys):
    from src import espn_league

    monkeypatch.setattr(espn_league, "cookies_from_env", lambda: {})

    def no_browser():
        raise RuntimeError("profile logged out")

    monkeypatch.setattr(ww, "shared_browser", no_browser)
    moves, faab, payload, _tx = ww.espn_player_moves("1493260", 2026, 1, 2, {}, {})
    assert (moves, faab, payload) == ({}, 0, {})
    assert "ESPN demand history unavailable" in capsys.readouterr().out
