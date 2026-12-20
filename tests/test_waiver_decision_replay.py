"""Tests for scripts/waiver_decision_replay.py (offline; the network is blocked)."""

from __future__ import annotations

import csv
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import waiver_decision_replay as replay  # noqa: E402

from src import waiver_decisions as wd  # noqa: E402

W1 = 1788840000000


@pytest.fixture
def no_network(monkeypatch):
    """Every way the replay could reach a site raises and is counted."""
    calls = []

    def blocked(*args, **kwargs):
        calls.append(args[:2])
        raise AssertionError(f"network attempted: {args[:2]}")

    import requests

    from src import espn_league, sleeper_http

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(sleeper_http, "fetch_sleeper_json", blocked)
    monkeypatch.setattr(replay.sleeper_http, "fetch_sleeper_json", blocked)
    monkeypatch.setattr(espn_league, "fetch_league", blocked)
    monkeypatch.setattr(requests, "get", blocked)
    monkeypatch.setattr(requests.Session, "request", blocked)
    return calls


@pytest.fixture
def private_data(monkeypatch, tmp_path):
    """No private working-tree data: an empty data root, no git history.

    Claims files, the ledger, waiver records, news, boards and the registry
    are uncommitted on George's machine; a clean checkout has none of them.
    Only a synthetic Mantis claim is supplied, so a decision row exists.
    """
    root = tmp_path / "private"
    (root / "data" / "draft").mkdir(parents=True)
    (root / "data" / "draft" / "claims_week12.yaml").write_text(
        "claims:\n"
        "  - {league: mantis, add: Kyle McCord, drop: Dalton Schultz, bid: 21,"
        " priority: 1}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(replay, "DATA_ROOT", root)
    monkeypatch.setattr(replay, "GIT_HISTORY", False)
    return root


def test_offline_run_on_a_clean_cache_never_touches_the_network(
    no_network, private_data, tmp_path
):
    out = tmp_path / "replay"
    assert replay.main(["--season", "2026", "--no-network", "--out", str(out)]) == 0
    assert no_network == []
    first = {
        f: (out / f).read_bytes()
        for f in ("coverage.csv", "decisions.csv", "misses.csv")
    }
    assert replay.main(["--season", "2026", "--no-network", "--out", str(out)]) == 0
    assert no_network == []
    for f, data in first.items():
        assert (out / f).read_bytes() == data, f
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "mantis: UNKNOWN (--no-network; Sleeper cache incomplete" in summary
    assert "la_liga: ESPN outcomes UNKNOWN (--no-network and no ESPN cache)" in summary
    assert "registry: not cached" in summary
    # Mantis actuals could not be loaded: blank, never a scoreless zero
    with (out / "decisions.csv").open(encoding="utf-8") as fh:
        mantis = [r for r in csv.DictReader(fh) if r["league"] == "mantis"]
    assert [r["add"] for r in mantis] == ["Kyle McCord"]
    assert all(r["p4"] == "" and r["p4_weeks"] == "0" for r in mantis)
    assert all(r["points_note"].startswith("actuals unavailable") for r in mantis)


def test_one_league_never_loads_mantis_and_counts_stay_in_scope(
    no_network, private_data, tmp_path, monkeypatch
):
    def boom(self):
        raise AssertionError("setup_mantis ran for --league feetball")

    monkeypatch.setattr(replay.ReplayRun, "setup_mantis", boom)
    rec_dir = private_data / "data/waivers/reports/mantis/season=2026/week=10"
    rec_dir.mkdir(parents=True)
    (rec_dir / "report_20261110_010000.json").write_text(
        json.dumps(
            {
                "league": "mantis",
                "week": 10,
                "generated_at": "2026-11-10T01:00:00+00:00",
                "candidates": [],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "fb"
    argv = ["--season", "2026", "--no-network", "--league", "feetball"]
    assert replay.main(argv + ["--through-week", "5", "--out", str(out)]) == 0
    summary = (out / "summary.md").read_text(encoding="utf-8")
    # a Mantis week-10 record is outside a Feetball weeks 1-5 replay
    assert "- records: 0 files" in summary
    assert "- claims YAML weeks []" in summary
    assert "mantis:" not in summary.split("## Reconciliation")[1].split("##")[0]


def test_partial_sleeper_cache_is_not_enough_offline(tmp_path):
    cache = tmp_path / "sleeper"
    cache.mkdir()
    (cache / "league.json").write_text("{}", encoding="utf-8")
    assert "meta.json" in replay.sleeper_cache_gaps(cache, 14, 2026)
    (cache / "meta.json").write_text(
        json.dumps({"season": 2026, "last_week": 13}), encoding="utf-8"
    )
    assert "need 14" in replay.sleeper_cache_gaps(cache, 14, 2026)
    (cache / "meta.json").write_text(
        json.dumps({"season": 2026, "last_week": 14}), encoding="utf-8"
    )
    assert "tx_16" in replay.sleeper_cache_gaps(cache, 14, 2026)
    for name in (
        ["users", "rosters", "players"]
        + [f"tx_{w}" for w in range(1, 17)]
        + [f"stats_{w}" for w in range(1, 15)]
        + [f"proj_{w}" for w in range(1, 16)]
    ):
        (cache / f"{name}.json").write_text("[]", encoding="utf-8")
    assert replay.sleeper_cache_gaps(cache, 14, 2026) == ""
    assert "season 2026" in replay.sleeper_cache_gaps(cache, 14, 2025)


def test_espn_cache_must_cover_the_weeks_offline(tmp_path):
    path = tmp_path / "espn" / "la_liga_2026.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"transactions": []}), encoding="utf-8")
    data, why = replay.espn_data(2026, 15, tmp_path, network=False)
    assert data is None and "season stamp" in why
    path.write_text(
        json.dumps({"meta": {"season": 2026, "tx_through_period": 6}}),
        encoding="utf-8",
    )
    data, why = replay.espn_data(2026, 15, tmp_path, network=False)
    assert data is None and "through period 6, need 16" in why


def test_own_players_are_never_free_agents_even_if_the_list_omits_us():
    # the week-11 La Liga "rostered" file lists only the other 11 teams
    run = SimpleNamespace(
        last_week=14, bronze_pts={("james cook", 11): 20.0, ("pat bryant", 11): 9.0}
    )
    lg = SimpleNamespace(
        pos={"james cook": "RB", "pat bryant": "WR"}, pools={}, pts_last=14
    )
    replay.ReplayRun._name_pool(
        run, lg, 11, rostered=set(), mine={"james cook"}, source="git", complete=True
    )
    pool = lg.pools[11]
    assert pool["free"] == ["pat bryant"] and pool["mine"] == ["james cook"]


def test_cutoff_eligibility_does_not_depend_on_who_played_later():
    pool = {"rostered": {"a"}, "listed": None}
    # a projected free agent who never played is still competition at the cutoff
    assert replay.pool_eligible(pool, "never played")
    assert not replay.pool_eligible(pool, "a")
    listed = {"rostered": set(), "listed": {"b"}}
    assert replay.pool_eligible(listed, "b") and not replay.pool_eligible(listed, "c")


def test_same_day_snapshots_keep_commit_order():
    # La Liga week 2: a PARTIAL roster committed 18:55 ET, the verified one at
    # 19:02 ET reading "2026-09-15"; noon would have put the verified one first
    partial = replay.version_read_ms("# PARTIAL", "feat: x", 1789512923000)
    verified = replay.version_read_ms(
        "# read from the ESPN team page 2026-09-15", "feat: y", 1789513377000
    )
    assert partial < verified == 1789513377000
    # an earlier read date is noon ET of that day
    older = replay.version_read_ms("# read 2026-11-17", "chore", 1795800000000)
    assert older == wd.ledger_ms("2026-11-17T12:00:00")


def test_other_seasons_are_rejected_and_the_ledger_is_season_scoped():
    with pytest.raises(SystemExit):
        replay.main(["--season", "2025", "--no-network"])
    rows = [
        {"ts": "2026-10-20T20:00:00", "add": "A"},
        {"ts": "2025-10-20T20:00:00", "add": "B"},
        {"ts": "2026-10-20T20:00:00", "add": "C", "season": 2025},
    ]
    assert [r["add"] for r in replay.season_ledger(rows, 2026, W1)] == ["A"]


def test_a_records_captured_pool_is_read_back_as_the_verified_pool():
    record = {
        "pool": [
            {"sid": "1", "name": "Pat Bryant", "pos": "WR", "blend": 9.5},
            {"sid": "2", "name": "Ted Hurst III", "pos": "WR", "blend": None},
        ]
    }
    lg = SimpleNamespace(key="la_liga", pos={})
    blend, pos, members = replay.ReplayRun.captured_pool(None, lg, record)
    assert blend == {"pat bryant": 9.5}
    # a pool member with no blend still counts as free at the cutoff
    assert members == {"pat bryant", "ted hurst"}
    assert pos["pat bryant"] == "WR"
    assert replay.ReplayRun.captured_pool(None, lg, {"candidates": []}) is None


# ------------------------------------------------ second review (2026-12-20)


def _fake_run(**kw):
    base = dict(
        registry={},
        gsis_map={},
        full_names={},
        mantis_rp=None,
        board_for=lambda league, week: (None, "none"),
        sleeper_snapshot=lambda week: None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_espn_and_yahoo_projections_rescore_stat_lines_like_the_report(
    monkeypatch, tmp_path
):
    import pandas as pd

    board = tmp_path / "projections_half_ppr_20261006_092803.parquet"
    pd.DataFrame({"player_id": ["00-1"], "projected_points": [14.72]}).to_parquet(board)
    seen = {}

    def fake_score(df, scoring):
        seen["scoring"] = scoring
        return df

    monkeypatch.setattr(replay, "weekly_gold_to_stats", lambda df: df)
    monkeypatch.setattr(replay, "score_ours", fake_score)
    # the report keys its rescored stat lines by Sleeper id (waiver_wire.py)
    monkeypatch.setattr(replay, "ours_by_sleeper_id", lambda *a, **k: {"4881": 15.4})
    run = _fake_run(
        registry={"4881": {"full_name": "Jordan Love", "position": "QB"}},
        board_for=lambda league, week: (str(board), "record"),
    )
    lg = SimpleNamespace(key="feetball", pos={})
    blend, known, pos = replay.ReplayRun.projections(run, lg, 5)
    # not the board's published 14.72
    assert blend == {"jordan love": 15.4} and known and pos["jordan love"] == "QB"
    assert seen["scoring"] == replay.scoring_from_format("half_ppr")


def test_projection_snapshot_without_a_registry_is_not_known(tmp_path):
    import pandas as pd

    snap = tmp_path / "sleeper_projections_20261124_150251.parquet"
    pd.DataFrame(
        {"sleeper_player_id": ["4881"], "raw_payload": ['{"pass_yd": 250}']}
    ).to_parquet(snap)
    run = _fake_run(sleeper_snapshot=lambda week: str(snap))
    lg = SimpleNamespace(key="la_liga", pos={})
    blend, known, _ = replay.ReplayRun.projections(run, lg, 12)
    assert blend == {} and known is False


def test_record_pool_fills_a_week_with_no_git_snapshot():
    record = {
        "file": "data/waivers/reports/feetball/season=2026/week=9/report_x.json",
        "source": "archived",
        "my_roster": [{"name": "Jalen Hurts"}],
        "pool": [{"name": "Jordan Love", "pos": "QB"}],
    }
    lg = SimpleNamespace(
        pos={"jalen hurts": "QB", "jordan love": "QB", "geno smith": "QB"},
        pools={},
        pts_last=14,
    )
    run = SimpleNamespace(
        record_for=lambda key, w: record,
        bronze_pts={("jordan love", 9): 20.0, ("geno smith", 9): 18.0},
    )
    run._name_pool = lambda *a, **k: replay.ReplayRun._name_pool(run, *a, **k)
    replay.ReplayRun._record_pool(run, lg, "feetball", 9, None)
    pool = lg.pools[9]
    assert pool["source"].startswith("record pool, partial")
    assert pool["complete"] is False and pool["mine"] == ["jalen hurts"]
    assert pool["free"] == ["jordan love"]


def test_acquisitions_cover_wins_after_the_replayed_weeks():
    lg = SimpleNamespace(
        platform_claims=[
            {"add": "4", "week": 10, "result": "won"},
            {"add": "5", "week": 3, "result": "lost to higher bid"},
        ],
        name_of=lambda pid: {"4": "Emmett Johnson", "5": "X Y"}[pid],
    )
    run = SimpleNamespace(
        leagues={"la_liga": lg},
        all_ledger_groups=[
            {"league": "la_liga", "key": "pat bryant", "week": 12, "result": "won"}
        ],
        decision_rows=[],
    )
    added = replay.ReplayRun.acquisitions(run)
    assert added[("la_liga", "emmett johnson")] == [10]
    assert added[("la_liga", "pat bryant")] == [12]
    assert ("la_liga", "x y") not in added


def test_actuals_stop_where_the_source_stops():
    lg = SimpleNamespace(pts=lambda k, w: 10.0, pts_last=14)
    run = SimpleNamespace()
    got = replay.ReplayRun.window_pts(run, lg, "james cook", 13)
    # week 15 is not in Bronze: two observed weeks, not four with two zeros
    assert got["p4"] == 20.0 and got["p4_weeks"] == 2


def test_taxi_players_stay_owned_but_out_of_the_lineup():
    pos = {"1": "RB", "2": "WR", "3": "WR"}
    active, note = replay.lineup_players({"1", "2", "3"}, {"3"}, pos, {"3": "T H"}.get)
    assert active == ["1", "2"]
    assert "not recorded" in note and "T H" in note
    assert replay.lineup_players({"1"}, {"3"}, pos, str)[1] == ""
