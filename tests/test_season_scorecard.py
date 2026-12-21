"""Tests for scripts/season_scorecard.py (published board vs consensus vs trailing-3)."""

import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import season_scorecard as sc  # noqa: E402


def _actuals(rows):
    return pd.DataFrame(
        rows, columns=["player_id", "season", "week", "position", "recent_team", "actual_points"]
    )


def test_trailing3_uses_only_prior_games_across_seasons():
    a = _actuals(
        [
            ("p1", 2025, 17, "WR", "AAA", 10.0),
            ("p1", 2025, 18, "WR", "AAA", 20.0),
            ("p1", 2026, 1, "WR", "AAA", 30.0),
            ("p1", 2026, 2, "WR", "AAA", 0.0),
            ("p1", 2026, 3, "WR", "AAA", 6.0),
        ]
    )
    out = sc.add_trailing3(a).set_index(["season", "week"])["t3"]
    assert np.isnan(out[(2025, 17)])  # no history -> NaN, never leaks own game
    assert out[(2025, 18)] == 10.0
    assert out[(2026, 1)] == 15.0
    assert out[(2026, 2)] == pytest.approx(20.0)  # mean(10, 20, 30)
    assert out[(2026, 3)] == pytest.approx(50 / 3)  # mean(20, 30, 0): window is 3


def _fixture():
    """One position-week with 12 eligible players, ours = actual + 1 on most."""
    n = 12
    ids = [f"p{i}" for i in range(n)]
    actual = np.arange(n, dtype=float) + 5
    pw = pd.DataFrame(
        {
            "week": 3,
            "position": "WR",
            "player_id": ids,
            "player_name": ids,
            "recent_team": "AAA",
            "actual_points": actual,
            "consensus": actual + 2.0,
            "ours": actual + 1.0,
            "floor": actual - 1.0,
            "ceiling": actual + 0.5,
            "t3": actual + 3.0,
        }
    )
    pw["on_board"] = True
    return pw


def test_scorecard_row_metrics():
    pw = _fixture()
    rows = sc.scorecard_rows(pw)
    r = rows[(rows.week == "3") & (rows.position == "WR")].iloc[0]
    assert r.n_eligible == 12 and r.n_missing == 0 and r.n_matched == 12
    assert r.mae_ours == pytest.approx(1.0)
    assert r.mae_sleeper == pytest.approx(2.0)
    assert r.mae_t3 == pytest.approx(3.0)
    assert r.bias_ours == pytest.approx(1.0)
    assert r.rho_ours == pytest.approx(1.0)
    # band: floor = actual-1 <= actual <= actual+0.5 -> inside for every row
    assert r.band_coverage == pytest.approx(1.0)
    # ours and consensus are both shifted copies of actual -> identical spread
    assert r.sd_ratio == pytest.approx(1.0)


def test_missing_rows_counted_and_scored_as_zero_in_filled_gap():
    pw = _fixture()
    pw.loc[pw.player_id == "p11", ["ours", "floor", "ceiling"]] = np.nan
    pw.loc[pw.player_id == "p11", "on_board"] = False
    rows = sc.scorecard_rows(pw)
    r = rows[(rows.week == "3") & (rows.position == "WR")].iloc[0]
    assert r.n_eligible == 12 and r.n_missing == 1 and r.n_matched == 11
    # matched-only MAE ignores the hole; the zero-filled gap does not.
    assert r.mae_ours == pytest.approx(1.0)
    assert r.mae_ours_filled > r.mae_ours
    assert r.gap_filled > r.gap


def test_pooled_rows_use_all_matched_rows_and_mean_weekly_spearman():
    a = _fixture()
    b = _fixture().assign(week=4)
    b["ours"] = b["actual_points"].iloc[::-1].to_numpy()  # perfectly anti-correlated
    rows = sc.scorecard_rows(pd.concat([a, b], ignore_index=True))
    pooled = rows[(rows.week == "ALL") & (rows.position == "WR")].iloc[0]
    assert pooled.n_matched == 24
    assert pooled.rho_ours == pytest.approx(0.0)  # mean of +1 and -1
    allall = rows[(rows.week == "ALL") & (rows.position == "ALL")].iloc[0]
    assert allall.n_eligible == 24


def test_small_groups_have_no_spearman():
    pw = _fixture().head(5)
    r = sc.scorecard_rows(pw)
    wk = r[(r.week == "3") & (r.position == "WR")].iloc[0]
    assert np.isnan(wk.rho_ours)  # <10 players: not meaningful


def test_build_player_weeks_marks_missing_and_filters_consensus_threshold():
    actuals = _actuals(
        [
            ("a", 2026, 1, "WR", "AAA", 10.0),  # on board
            ("b", 2026, 1, "RB", "BBB", 8.0),  # eligible, off board
            ("c", 2026, 1, "TE", "CCC", 2.0),  # consensus < 5 -> not eligible
            ("d", 2026, 1, "K", "DDD", 9.0),  # kicker never eligible
            ("e", 2026, 1, "QB", "EEE", 12.0),  # no consensus row -> not eligible
        ]
    )
    actuals["t3"] = np.nan
    board = pd.DataFrame(
        {
            "player_id": ["a", "c"],
            "week": [1, 1],
            "projected_points": [9.0, 1.0],
            "projected_floor": [3.0, 0.0],
            "projected_ceiling": [15.0, 4.0],
            "projection_source": ["hybrid", "hybrid"],
        }
    )
    cons = pd.DataFrame(
        {"player_id": ["a", "b", "c", "d"], "week": [1] * 4, "consensus": [9.5, 7.0, 4.0, 9.0]}
    )
    pw = sc.build_player_weeks(board, cons, actuals, min_consensus=5.0)
    assert sorted(pw.player_id) == ["a", "b"]
    assert pw.set_index("player_id").on_board.to_dict() == {"a": True, "b": False}
    assert np.isnan(pw.set_index("player_id").loc["b", "ours"])


def test_zero_row_counts_as_on_board():
    """An Out player carries an explicit 0.0 row; that is a row, not a hole."""
    actuals = _actuals([("a", 2026, 2, "WR", "AAA", 7.0)])
    actuals["t3"] = np.nan
    board = pd.DataFrame(
        {"player_id": ["a"], "week": [2], "projected_points": [0.0], "projected_floor": [0.0],
         "projected_ceiling": [0.0]}
    )
    cons = pd.DataFrame({"player_id": ["a"], "week": [2], "consensus": [8.0]})
    pw = sc.build_player_weeks(board, cons, actuals)
    assert bool(pw.on_board.iloc[0]) is True


def test_markdown_mentions_weeks_without_board(tmp_path):
    pw = _fixture()
    rows = sc.scorecard_rows(pw)
    md = sc.render_markdown(rows, weeks_without_board=[8], season=2026, scoring="half_ppr")
    assert "Week 8" in md and "no published board" in md.lower()
    assert "| WR |" in md


def test_fallback_rows_flatter_the_gap_and_are_counted():
    """Fallback rows carry Sleeper's number: gap(all rows) < gap(no fallback), count reported."""
    pw = _fixture()  # ours = actual+1 (MAE 1), consensus = actual+2 (MAE 2): gap -1.0
    pw["projection_source"] = "hybrid"
    pw["is_fallback"] = False
    # make 4 rows consensus-fallback: ours == consensus
    fb = pw.player_id.isin(["p0", "p1", "p2", "p3"])
    pw.loc[fb, "ours"] = pw.loc[fb, "consensus"]
    pw.loc[fb, "projection_source"] = "consensus_fallback"
    pw.loc[fb, "is_fallback"] = True
    rows = sc.scorecard_rows(pw)
    r = rows[(rows.week == "3") & (rows.position == "WR")].iloc[0]
    assert r.n_fallback == 4
    assert r.gap_no_fallback == pytest.approx(-1.0)  # the 8 real rows: 1.0 - 2.0
    assert r.gap > r.gap_no_fallback  # (8*-1 + 4*0)/12 = -0.667: flattered toward zero
    assert r.gap == pytest.approx(-2 / 3)


def test_build_player_weeks_flags_fallback_rows():
    actuals = _actuals([("a", 2026, 1, "WR", "AAA", 10.0), ("b", 2026, 1, "RB", "BBB", 8.0)])
    actuals["t3"] = np.nan
    board = pd.DataFrame(
        {
            "player_id": ["a", "b"],
            "week": [1, 1],
            "projected_points": [9.0, 7.0],
            "projection_source": ["hybrid", "consensus_fallback"],
        }
    )
    cons = pd.DataFrame({"player_id": ["a", "b"], "week": [1, 1], "consensus": [9.5, 7.0]})
    pw = sc.build_player_weeks(board, cons, actuals).set_index("player_id")
    assert pw.loc["a", "is_fallback"] == False and pw.loc["b", "is_fallback"] == True  # noqa: E712


# ---------------------------------------------------------------------------
# Exact scoring format (finding 6) and pre-kickoff selection (finding 7)
# ---------------------------------------------------------------------------
from pathlib import Path  # noqa: E402


def _board(root, week, name, rows, subdir="projections"):
    d = Path(root, "gold", *subdir.split("/"), "season=2026", f"week={week}")
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=["player_id", "projected_points"]).to_parquet(
        d / name, index=False
    )


def _silver(root, week, name, projected_at, rows):
    d = Path(root, "silver", "external_projections", "season=2026", f"week={week:02d}")
    d.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows, columns=["player_id", "projected_points"])
    df["source"], df["scoring_format"], df["projected_at"] = (
        "sleeper",
        "half_ppr",
        projected_at,
    )
    df.to_parquet(d / name, index=False)


def _schedule():
    # Week 13 2026: Thursday night, then Sunday 1pm and 4:25pm ET (EST: UTC-5).
    return pd.DataFrame(
        {
            "week": [13, 13, 13],
            "gameday": ["2026-12-03", "2026-12-06", "2026-12-06"],
            "gametime": ["20:15", "13:00", "16:25"],
            "home_team": ["LA", "ATL", "LV"],
            "away_team": ["KC", "DET", "DEN"],
        }
    )


def _wk13_actuals():
    return _actuals(
        [
            ("thu", 2026, 13, "RB", "KC", 17.5),
            ("sun1", 2026, 13, "WR", "DET", 9.0),
            ("sun4", 2026, 13, "TE", "LV", 6.0),
        ]
    ).assign(t3=np.nan)


@pytest.mark.parametrize("fmt", ["ppr", "standard"])
def test_scorecard_never_substitutes_another_format(tmp_path, fmt):
    _board(tmp_path, 15, "projections_half_ppr_20261216_023816.parquet", [("a", 10.0)])
    if fmt == "standard":
        _board(tmp_path, 15, "projections_ppr_20261216_023816.parquet", [("a", 11.0)])
    assert sc.load_board(str(tmp_path), 2026, 15, fmt).empty
    assert not sc.load_board(str(tmp_path), 2026, 15, "half_ppr").empty


def test_scorecard_rejects_older_derived_board_beside_newer_source(tmp_path):
    _board(tmp_path, 13, "projections_half_ppr_20261201_092334.parquet", [("a", 10.0)])
    _board(tmp_path, 13, "projections_ppr_20261201_092334.parquet", [("a", 11.0)])
    _board(tmp_path, 13, "projections_half_ppr_20261206_165012.parquet", [("a", 12.0)])
    assert sc.load_board(str(tmp_path), 2026, 13, "ppr").empty
    assert (
        sc.load_board(str(tmp_path), 2026, 13, "half_ppr")["projected_points"].iloc[0]
        == 12.0
    )


def test_main_reports_missing_format_as_excluded_week(tmp_path):
    _board(
        tmp_path, 13, "projections_half_ppr_20261201_092334.parquet", [("sun1", 10.0)]
    )
    md = sc.render_markdown(
        sc.scorecard_rows(_fixture()),
        [(13, "no ppr board (other formats exist; not substituted)")],
        2026,
        "ppr",
    )
    assert "Week 13: no ppr board" in md and "no published board" in md


def test_kickoffs_are_eastern_with_dst():
    sched = pd.DataFrame(
        {"week": [1, 13], "gameday": ["2026-09-13", "2026-12-06"], "gametime": ["13:00", "13:00"],
         "home_team": ["CAR", "ATL"], "away_team": ["CHI", "DET"]}
    )  # fmt: skip
    assert sc.team_kickoffs_utc(sched, 1)["CAR"] == pd.Timestamp(
        "2026-09-13 17:00", tz="UTC"
    )  # EDT
    assert sc.team_kickoffs_utc(sched, 13)["DET"] == pd.Timestamp(
        "2026-12-06 18:00", tz="UTC"
    )  # EST


def test_thursday_player_frozen_before_sunday_updates(tmp_path):
    root = str(tmp_path)
    # Tuesday board; Sunday 11:50 ET board (before 1pm); Sunday 2pm ET board (after 1pm).
    _board(
        root,
        13,
        "projections_half_ppr_20261201_092334.parquet",
        [("thu", 0.0), ("sun1", 10.0), ("sun4", 7.0)],
    )
    _board(
        root,
        13,
        "projections_half_ppr_20261206_165012.parquet",
        [("thu", 15.68), ("sun1", 11.0), ("sun4", 7.5)],
    )
    _board(
        root,
        13,
        "projections_half_ppr_20261206_190000.parquet",
        [("thu", 15.68), ("sun1", 13.0), ("sun4", 8.0)],
    )
    _silver(root, 13, "external_projections_20261201_141642.parquet", "2026-12-01T14:14:55+00:00",
            [("thu", 14.0), ("sun1", 9.0), ("sun4", 6.5)])  # fmt: skip
    _silver(root, 13, "external_projections_20261206_120609.parquet", "2026-12-06T12:04:50+00:00",
            [("thu", 16.0), ("sun1", 9.5), ("sun4", 6.8)])  # fmt: skip
    kick = sc.team_kickoffs_utc(_schedule(), 13)
    pw, excluded = sc.grade_week(root, 2026, 13, "half_ppr", _wk13_actuals(), kick)
    assert excluded.empty
    got = pw.set_index("player_id")
    # Thursday player: the Tuesday board and Monday's Sleeper snapshot, not Sunday's.
    assert got.loc["thu", "ours"] == 0.0 and got.loc["thu", "consensus"] == 14.0
    assert got.loc["thu", "board_file_utc"] == pd.Timestamp(
        "2026-12-01 09:23:34", tz="UTC"
    )
    # 1pm player: the 11:50 ET board; the 2pm board came after his kickoff.
    assert got.loc["sun1", "ours"] == 11.0 and got.loc["sun1", "consensus"] == 9.5
    # 4:25pm player: the 2pm board is the last before his kickoff.
    assert got.loc["sun4", "ours"] == 8.0
    assert got.loc["sun4", "board_file_utc"] == pd.Timestamp(
        "2026-12-06 19:00:00", tz="UTC"
    )
    assert got.loc["sun4", "consensus_capture_utc"] == pd.Timestamp(
        "2026-12-06 12:04:50", tz="UTC"
    )


def test_player_without_pregame_board_is_excluded_and_counted(tmp_path):
    root = str(tmp_path)
    # First board lands Saturday: nothing existed before Thursday's kickoff.
    _board(
        root,
        13,
        "projections_half_ppr_20261205_120000.parquet",
        [("thu", 15.68), ("sun1", 11.0), ("sun4", 7.5)],
    )
    _silver(root, 13, "external_projections_20261201_141642.parquet", "2026-12-01T14:14:55+00:00",
            [("thu", 14.0), ("sun1", 9.0), ("sun4", 6.5)])  # fmt: skip
    pw, excluded = sc.grade_week(
        root,
        2026,
        13,
        "half_ppr",
        _wk13_actuals(),
        sc.team_kickoffs_utc(_schedule(), 13),
    )
    assert "thu" not in set(pw["player_id"])  # never graded on the later file
    assert list(excluded["player_id"]) == ["thu"]
    assert excluded["reason"].iloc[0] == "no board before kickoff"
    assert sc._reason_counts(excluded) == {"no board before kickoff": 1}
    md = sc.render_markdown(
        sc.scorecard_rows(pw), [], 2026, "half_ppr", excluded=excluded
    )
    assert "Excluded player-weeks (not graded on a later file): 1" in md


def test_player_without_pregame_sleeper_snapshot_is_excluded(tmp_path):
    root = str(tmp_path)
    _board(
        root,
        13,
        "projections_half_ppr_20261201_092334.parquet",
        [("thu", 0.0), ("sun1", 10.0), ("sun4", 7.0)],
    )
    # Only Sleeper capture is Sunday morning: after Thursday's kickoff.
    _silver(root, 13, "external_projections_20261206_120609.parquet", "2026-12-06T12:04:50+00:00",
            [("thu", 16.0), ("sun1", 9.5), ("sun4", 6.8)])  # fmt: skip
    pw, excluded = sc.grade_week(
        root,
        2026,
        13,
        "half_ppr",
        _wk13_actuals(),
        sc.team_kickoffs_utc(_schedule(), 13),
    )
    assert set(pw["player_id"]) == {"sun1", "sun4"}
    assert (
        excluded.set_index("player_id").loc["thu", "reason"]
        == "no Sleeper snapshot before kickoff"
    )


def test_sleeper_capture_time_is_projected_at_not_silver_filename(tmp_path):
    root = str(tmp_path)
    _board(
        root,
        13,
        "projections_half_ppr_20261201_092334.parquet",
        [("thu", 0.0), ("sun1", 10.0), ("sun4", 7.0)],
    )
    # Re-processed into Silver after the games, from a Monday capture.
    _silver(root, 13, "external_projections_20261210_000000.parquet", "2026-12-01T14:14:55+00:00",
            [("thu", 14.0), ("sun1", 9.0), ("sun4", 6.5)])  # fmt: skip
    pw, excluded = sc.grade_week(
        root,
        2026,
        13,
        "half_ppr",
        _wk13_actuals(),
        sc.team_kickoffs_utc(_schedule(), 13),
    )
    assert excluded.empty and len(pw) == 3


def test_replay_board_has_no_kickoff_cutoff(tmp_path):
    root = str(tmp_path)
    sub = "projections_shadow/regen"
    # A replay generated after the season: every file time is after every kickoff.
    _board(
        root,
        13,
        "projections_half_ppr_20261218_100000.parquet",
        [("thu", 3.0), ("sun1", 9.0), ("sun4", 6.0)],
        sub,
    )
    _silver(root, 13, "external_projections_20261201_141642.parquet", "2026-12-01T14:14:55+00:00",
            [("thu", 14.0), ("sun1", 9.0), ("sun4", 6.5)])  # fmt: skip
    kick = sc.team_kickoffs_utc(_schedule(), 13)
    pw, excluded = sc.grade_week(
        root, 2026, 13, "half_ppr", _wk13_actuals(), kick, subdir=sub
    )
    assert excluded.empty and set(pw["player_id"]) == {"thu", "sun1", "sun4"}
    assert pw.set_index("player_id").loc["thu", "ours"] == 3.0
    # The same files under the published path would all be post-kickoff: excluded.
    _board(
        root,
        13,
        "projections_half_ppr_20261218_100000.parquet",
        [("thu", 3.0), ("sun1", 9.0), ("sun4", 6.0)],
    )
    pw2, excluded2 = sc.grade_week(root, 2026, 13, "half_ppr", _wk13_actuals(), kick)
    assert pw2.empty and len(excluded2) == 3


# ---------------------------------------------------------------------------
# Week coverage: graded, or why not (website "graded through week N")
# ---------------------------------------------------------------------------
def test_incomplete_results_when_a_scheduled_team_has_no_stats():
    kickoffs = sc.team_kickoffs_utc(_schedule(), 13)  # LA, KC, ATL, DET, LV, DEN
    thursday_only = _wk13_actuals()[lambda d: d["recent_team"] == "KC"]
    assert sc.incomplete_results_reason(thursday_only, kickoffs) == (
        "results incomplete: 1 of 6 scheduled teams have stats"
    )
    full = _actuals(
        [(t, 2026, 13, "WR", t, 5.0) for t in ["LA", "KC", "ATL", "DET", "LV", "DEN"]]
    )
    assert sc.incomplete_results_reason(full, kickoffs) is None
    # No schedule: cannot tell, so the week is not held back.
    assert sc.incomplete_results_reason(thursday_only, {}) is None


def _run_main(tmp_path, monkeypatch, actual_weeks, board_weeks_, partial=(), grade_kind=None):
    """main() on synthetic data: weeks in ``partial`` have only KC's stats."""
    teams = ["LA", "KC", "ATL", "DET", "LV", "DEN"]
    rows = []
    for w in actual_weeks:
        for t in ["KC"] if w in partial else teams:
            rows.append((f"{t}{w}", 2026, w, "WR", t, 5.0))
    actuals = _actuals(rows).assign(t3=np.nan)
    sched = pd.concat([_schedule().assign(week=w) for w in range(1, 19)])
    for w in board_weeks_:
        _board(tmp_path, w, "projections_half_ppr_20261201_092334.parquet", [("a", 1.0)])

    def fake_grade(_root, _season, wk, *_a, **_k):
        kind = (grade_kind or {}).get(wk)
        if kind == "empty":
            return _fixture().iloc[0:0], pd.DataFrame(columns=sc.EXCLUDED_COLS)
        if kind == "unmatched":
            return (
                _fixture().assign(week=wk, on_board=False, projection_source="heuristic"),
                pd.DataFrame(columns=sc.EXCLUDED_COLS),
            )
        pw = _fixture().assign(week=wk, projection_source="heuristic")
        return pw, pd.DataFrame(columns=sc.EXCLUDED_COLS)

    monkeypatch.setattr(sc, "load_actuals", lambda *a, **k: actuals)
    monkeypatch.setattr(sc, "_load_schedules", lambda season: sched)
    monkeypatch.setattr(sc, "grade_week", fake_grade)
    out = tmp_path / "out"
    rc = sc.main(["--data-root", str(tmp_path), "--out-dir", str(out)])
    return rc, pd.read_csv(out / "scorecard_weeks.csv", keep_default_na=False), out


def test_main_writes_week_status_with_gaps(tmp_path, monkeypatch):
    rc, st, out = _run_main(
        tmp_path, monkeypatch, actual_weeks=[1, 2, 3, 4], board_weeks_=[1, 3, 4, 5], partial={4}
    )
    assert rc == 0
    assert st.to_dict("records") == [
        {"week": 1, "status": "graded", "reason": ""},
        {"week": 2, "status": "no_board", "reason": "no board file"},
        {"week": 3, "status": "graded", "reason": ""},
        {"week": 4, "status": "partial_results",
         "reason": "results incomplete: 1 of 6 scheduled teams have stats"},
        {"week": 5, "status": "awaiting_results", "reason": "no results yet"},
    ]  # fmt: skip
    rows = pd.read_csv(out / "scorecard.csv", dtype={"week": str})
    assert sorted(set(rows["week"]) - {"ALL"}) == ["1", "3"]  # partial week 4 not graded
    md = (out / "scorecard.md").read_text()
    assert "Week 2: no board file" in md
    assert "Week 4, 5: not graded yet" in md


def test_main_week_status_all_graded(tmp_path, monkeypatch):
    rc, st, _ = _run_main(tmp_path, monkeypatch, actual_weeks=[1, 2], board_weeks_=[1, 2])
    assert rc == 0
    assert list(st["status"]) == ["graded", "graded"]


def test_tbd_kickoff_game_still_counts_as_scheduled():
    sched = _schedule()
    sched.loc[sched.index[0], "gametime"] = None  # TBD kickoff
    kickoffs = sc.team_kickoffs_utc(sched, 13)
    scheduled = sc.scheduled_teams(sched, 13)
    assert len(scheduled) == 6 and len(kickoffs) < 6
    have = _actuals([(t, 2026, 13, "WR", t, 5.0) for t in sorted(set(kickoffs))])
    assert sc.incomplete_results_reason(have, kickoffs, scheduled) is not None
    assert sc.incomplete_results_reason(have, kickoffs) is None  # old behaviour


def test_main_no_week_graded_still_writes_week_status(tmp_path, monkeypatch, capsys):
    rc, st, out = _run_main(tmp_path, monkeypatch, actual_weeks=[1], board_weeks_=[2])
    assert rc == 2
    assert st.to_dict("records") == [
        {"week": 1, "status": "no_board", "reason": "no board file"},
        {"week": 2, "status": "awaiting_results", "reason": "no results yet"},
    ]  # fmt: skip
    err = capsys.readouterr().err
    assert "No week could be graded" in err and "No boards found" not in err


def test_zero_matched_week_is_not_graded_and_no_eligible_in_markdown(
    tmp_path, monkeypatch
):
    rc, st, out = _run_main(
        tmp_path, monkeypatch, actual_weeks=[1, 2, 3], board_weeks_=[1, 2, 3],
        grade_kind={2: "unmatched", 3: "empty"},
    )  # fmt: skip
    assert rc == 0
    assert list(st["status"]) == ["graded", "no_matches", "no_eligible"]
    rows = pd.read_csv(out / "scorecard.csv", dtype={"week": str})
    assert sorted(set(rows["week"]) - {"ALL"}) == ["1"]
    assert "Week 2, 3: not graded yet" in (out / "scorecard.md").read_text()
