#!/usr/bin/env python3
"""Season scorecard: published board vs consensus vs trailing-3 vs actuals.

One table per (week, position) for the PUBLISHED Gold board, Sleeper (the
consensus the repo benchmarks against) and a trailing-3-game average, all on
the same matched player-weeks, plus how many eligible players had no row on
the board at all, floor/ceiling band coverage and our spread relative to
Sleeper's.

Eligible player-week = played (has a Bronze weekly row), skill position,
consensus (Sleeper half-PPR) >= ``--min-consensus`` (default 5, the repo's
cons>=5 population). Matched = eligible AND on our board. An explicit 0.0 row
(an Out player) is a row; only an absent row is "missing".

Usage::

    python scripts/season_scorecard.py --season 2026
    python scripts/season_scorecard.py --season 2026 --weeks 1-9
    python scripts/season_scorecard.py --board-subdir projections_shadow/regen

Each player is graded on the last board and the last Sleeper snapshot captured
before HIS kickoff (a Thursday player is never graded on Sunday's refresh); a
player with no pre-kickoff forecast is excluded and counted, never graded on a
later file. Boards follow the API's exact-format rule (``src/board_selection.py``).
A ``--board-subdir projections_shadow/<tag>`` replay is not a published forecast:
its board has no kickoff cutoff (see :func:`grade_week`).

Writes ``output/grading/season=YYYY/scorecard.{csv,md}``,
``scorecard_missing.csv`` (the eligible player-weeks with no board row),
``scorecard_player_weeks.csv`` (every graded row with its board/Sleeper capture
times), ``scorecard_excluded.csv`` (who was excluded and why) and
``scorecard_weeks.csv`` (every week up to the newest with results or a board:
``graded``, or ``no_board`` / ``awaiting_results`` / ``partial_results`` /
``no_eligible`` / ``no_matches`` with a reason; a week is graded only once every scheduled team
has stats, so a mid-week run never grades the early games alone). Unlike
the old grading reports, ``output/grading/`` is tracked, so a scorecard
survives past the CI run that produced it.
"""

from __future__ import annotations

import argparse
import glob
import logging
import os
import sys
from typing import Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
for _p in (os.path.join(_ROOT, "src"), _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from board_selection import (  # noqa: E402
    consensus_snapshots,
    filename_timestamp,
    missing_board_reason,
    pick_snapshot,
    scoring_board,
    team_kickoffs_utc,
)
from consensus_metrics import CONSENSUS_MIN_PTS, CONSENSUS_POSITIONS  # noqa: E402
from game_archive import _load_schedules  # noqa: E402
from scoring_calculator import calculate_fantasy_points_df  # noqa: E402

logger = logging.getLogger(__name__)

MIN_GROUP_FOR_SPEARMAN = (
    10  # same floor as consensus_metrics.compute_spearman_rank_corr
)
POS_ORDER = CONSENSUS_POSITIONS + ["ALL"]
PUBLISHED_SUBDIR = "projections"


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def _latest(pattern: str) -> Optional[str]:
    files = sorted(glob.glob(pattern))
    return files[-1] if files else None


def board_dir(
    data_root: str, season: int, week: int, subdir: str = "projections"
) -> str:
    return os.path.join(
        data_root, "gold", *subdir.split("/"), f"season={season}", f"week={week}"
    )


def load_board(
    data_root: str,
    season: int,
    week: int,
    scoring: str,
    subdir: str = "projections",
    as_of: Optional[pd.Timestamp] = None,
) -> pd.DataFrame:
    """The board for exactly ``scoring`` (API rule, ``src/board_selection.py``); empty if none.

    ``as_of`` keeps only files named before that instant. ``board_file_utc`` is the
    file's name timestamp.
    """
    path = scoring_board(
        board_dir(data_root, season, week, subdir), scoring, as_of=as_of
    )
    if path is None:
        return pd.DataFrame()
    df = pd.read_parquet(path)
    df["week"] = week
    df["board_file_utc"] = (
        pd.Timestamp(filename_timestamp(path)) if filename_timestamp(path) else pd.NaT
    )
    return df


def load_consensus(
    data_root: str,
    season: int,
    week: int,
    scoring: str,
    source: str = "sleeper",
    as_of: Optional[pd.Timestamp] = None,
) -> pd.DataFrame:
    """Latest consensus snapshot captured before ``as_of`` (latest overall when None)."""
    snaps = consensus_snapshots(data_root, season, week, scoring, source)
    return pick_snapshot(snaps, as_of)


def load_actuals(data_root: str, season: int, scoring: str) -> pd.DataFrame:
    """Per player-week actual points for ``season`` and ``season-1`` (for trailing-3)."""
    parts = []
    for s in (season - 1, season):
        f = _latest(
            os.path.join(
                data_root, "bronze", "players", "weekly", f"season={s}", "*.parquet"
            )
        )
        if f is None:
            continue
        w = pd.read_parquet(f)
        if "season_type" in w.columns:
            w = w[w["season_type"] == "REG"]
        if "air_yards" not in w.columns and "receiving_air_yards" in w.columns:
            w["air_yards"] = w["receiving_air_yards"].fillna(0)
        parts.append(w)
    if not parts:
        return pd.DataFrame()
    wk = pd.concat(parts, ignore_index=True)
    wk = calculate_fantasy_points_df(
        wk, scoring_format=scoring, output_col="actual_points"
    )
    wk = wk.sort_values("actual_points", ascending=False).drop_duplicates(
        ["player_id", "season", "week"]
    )
    return add_trailing3(wk)


def add_trailing3(actuals: pd.DataFrame) -> pd.DataFrame:
    """Mean of the player's previous (up to) 3 games, never including the current one."""
    out = actuals.sort_values(["player_id", "season", "week"]).copy()
    out["t3"] = out.groupby("player_id")["actual_points"].transform(
        lambda s: s.shift(1).rolling(3, min_periods=1).mean()
    )
    return out


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------
def build_player_weeks(
    board: pd.DataFrame,
    consensus: pd.DataFrame,
    actuals: pd.DataFrame,
    min_consensus: float = CONSENSUS_MIN_PTS,
) -> pd.DataFrame:
    """Eligible player-weeks with our number (NaN when off the board).

    Args:
        board: published projections with ``player_id``, ``week``,
            ``projected_points`` and optionally floor/ceiling/``projection_source``.
        consensus: ``player_id``, ``week``, ``consensus``.
        actuals: ``player_id``, ``week``, ``position``, ``actual_points``, ``t3``
            (rows for the weeks being scored only).
        min_consensus: consensus floor defining eligibility.

    Returns:
        One row per eligible player-week; ``on_board`` is False for the holes.
    """
    a = actuals[actuals["position"].isin(CONSENSUS_POSITIONS)]
    pw = a.merge(consensus, on=["player_id", "week"], how="inner")
    pw = pw[pw["consensus"] >= min_consensus].copy()
    keep = ["player_id", "week", "projected_points"]
    for c in ("projected_floor", "projected_ceiling", "projection_source"):
        if c in board.columns:
            keep.append(c)
    b = (
        board[keep]
        .drop_duplicates(["player_id", "week"])
        .rename(
            columns={
                "projected_points": "ours",
                "projected_floor": "floor",
                "projected_ceiling": "ceiling",
            }
        )
    )
    pw = pw.merge(b, on=["player_id", "week"], how="left")
    pw["on_board"] = pw["ours"].notna()
    if "projection_source" not in pw.columns:
        pw["projection_source"] = np.nan
    # Fallback rows carry Sleeper's own number, so they flatter every gap to Sleeper.
    pw["is_fallback"] = pw["projection_source"].eq("consensus_fallback")
    for c in ("floor", "ceiling"):
        if c not in pw.columns:
            pw[c] = np.nan
    if "player_name" not in pw.columns:
        pw["player_name"] = pw.get("player_display_name", pw["player_id"])
    return pw


EXCLUDED_COLS = [
    "week",
    "player_id",
    "player_name",
    "position",
    "recent_team",
    "kickoff_utc",
    "reason",
    "consensus",
    "actual_points",
]


def grade_week(
    data_root: str,
    season: int,
    week: int,
    scoring: str,
    actuals_w: pd.DataFrame,
    kickoffs: dict,
    subdir: str = PUBLISHED_SUBDIR,
    min_consensus: float = CONSENSUS_MIN_PTS,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Eligible player-weeks for one week, each graded on its last PRE-KICKOFF forecasts.

    For every player the board and the Sleeper snapshot are the newest ones captured
    strictly before that player's kickoff (board: filename timestamp, UTC; Sleeper:
    ``projected_at``). A Thursday player is frozen at Thursday kickoff even if the board
    is refreshed on Sunday.

    Replays (``subdir`` other than ``projections``, e.g. ``projections_shadow/<tag>``)
    are regenerated after the fact, so their file times are not publication times: the
    replay board is the newest replay file with no kickoff cutoff. The Sleeper side keeps
    its pre-kickoff cutoff, so a replay is scored on the same eligible population as the
    published board.

    Returns:
        ``(player_weeks, excluded)``. ``player_weeks`` is :func:`build_player_weeks` output
        plus ``kickoff_utc``, ``board_file_utc``, ``consensus_capture_utc``. ``excluded``
        lists the players that could not be graded fairly and why: no kickoff for their
        team, no Sleeper snapshot before kickoff (eligibility unknown), or an eligible
        player with no board before kickoff (never graded on a later file).
    """
    published = subdir == PUBLISHED_SUBDIR
    snaps = consensus_snapshots(data_root, season, week, scoring)
    a = actuals_w[actuals_w["position"].isin(CONSENSUS_POSITIONS)].copy()
    a["kickoff_utc"] = a["recent_team"].map(kickoffs)
    excluded: List[pd.DataFrame] = []

    def _exclude(rows: pd.DataFrame, reason: str) -> None:
        if rows.empty:
            return
        r = rows.copy()
        r["reason"] = reason
        if "player_name" not in r.columns:
            r["player_name"] = r.get("player_display_name", r["player_id"])
        excluded.append(r.reindex(columns=EXCLUDED_COLS))

    # Players excluded before any pre-kickoff snapshot is known are counted only if the
    # week's newest Sleeper snapshot would make them eligible (keeps deep backups out of
    # the count; that number is never graded).
    newest = pick_snapshot(snaps, None)

    def _would_be_eligible(rows: pd.DataFrame) -> pd.DataFrame:
        m = rows.merge(
            newest[["player_id", "week", "consensus"]],
            on=["player_id", "week"],
            how="inner",
        )
        return m[m["consensus"] >= min_consensus]

    _exclude(
        _would_be_eligible(a[a["kickoff_utc"].isna()]), "no scheduled kickoff for team"
    )
    replay_board = (
        None if published else load_board(data_root, season, week, scoring, subdir)
    )
    parts = []
    for ko, grp in a.dropna(subset=["kickoff_utc"]).groupby("kickoff_utc"):
        cons = pick_snapshot(snaps, ko)
        if cons.empty:
            _exclude(_would_be_eligible(grp), "no Sleeper snapshot before kickoff")
            continue
        board = (
            load_board(data_root, season, week, scoring, subdir, as_of=ko)
            if published
            else replay_board
        )
        if board.empty:
            elig = grp.merge(cons, on=["player_id", "week"], how="inner")
            # kickoff_utc on the row says "before when"; a format missing for the whole
            # week never gets here (main reports it as a week without a board).
            reason = "no board before kickoff" if published else "no replay board"
            _exclude(elig[elig["consensus"] >= min_consensus], reason)
            continue
        pw = build_player_weeks(board, cons, grp, min_consensus)
        pw["board_file_utc"] = board["board_file_utc"].iloc[0]
        parts.append(pw)
    pw = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    exc = (
        pd.concat(excluded, ignore_index=True)
        if excluded
        else pd.DataFrame(columns=EXCLUDED_COLS)
    )
    return pw, exc


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def _group_stats(g: pd.DataFrame) -> dict:
    m = g[g["on_board"]]
    out = {
        "n_eligible": len(g),
        "n_missing": int((~g["on_board"]).sum()),
        "n_matched": len(m),
        "n_fallback": int(g["is_fallback"].sum()) if "is_fallback" in g else 0,
    }
    if m.empty:
        return out
    a = m["actual_points"]
    out.update(
        mae_ours=(m["ours"] - a).abs().mean(),
        mae_sleeper=(m["consensus"] - a).abs().mean(),
        mae_t3=(m["t3"] - a).abs().mean(),
        bias_ours=(m["ours"] - a).mean(),
        bias_sleeper=(m["consensus"] - a).mean(),
        n_t3=int(m["t3"].notna().sum()),
    )
    out["gap"] = out["mae_ours"] - out["mae_sleeper"]
    # Same gap with consensus_fallback rows removed from BOTH sides: those rows are
    # Sleeper's own number, so leaving them in pulls the gap toward zero.
    real = m[~m["is_fallback"]] if "is_fallback" in m else m
    if len(real):
        out["gap_no_fallback"] = (real["ours"] - real["actual_points"]).abs().mean() - (
            real["consensus"] - real["actual_points"]
        ).abs().mean()
    # Holes scored as zero (what a user who opens the board sees for that player).
    filled = g["ours"].fillna(0.0)
    out["mae_ours_filled"] = (filled - g["actual_points"]).abs().mean()
    out["gap_filled"] = (
        out["mae_ours_filled"] - (g["consensus"] - g["actual_points"]).abs().mean()
    )
    inband = m.dropna(subset=["floor", "ceiling"])
    out["band_coverage"] = (
        float(
            (
                (inband["actual_points"] >= inband["floor"])
                & (inband["actual_points"] <= inband["ceiling"])
            ).mean()
        )
        if len(inband)
        else np.nan
    )
    sd_s = m["consensus"].std(ddof=0)
    out["sd_ratio"] = m["ours"].std(ddof=0) / sd_s if sd_s > 0 else np.nan
    return out


def _spearman(g: pd.DataFrame, col: str) -> float:
    d = g[g["on_board"]].dropna(subset=[col])
    if len(d) < MIN_GROUP_FOR_SPEARMAN:
        return np.nan
    r, _ = scipy_stats.spearmanr(d[col], d["actual_points"])
    return float(r)


def _mean_rho(pw: pd.DataFrame, col: str) -> float:
    """Mean of within (week, position) Spearman values (consensus_metrics convention)."""
    vals = [_spearman(g, col) for _, g in pw.groupby(["week", "position"])]
    vals = [v for v in vals if not np.isnan(v)]
    return float(np.mean(vals)) if vals else np.nan


def scorecard_rows(pw: pd.DataFrame) -> pd.DataFrame:
    """Per-week x position rows, plus ``ALL`` rows pooled over weeks and/or positions.

    MAE, bias, band coverage and SD ratio pool the matched rows; Spearman is the
    mean of the within (week, position) values, as in ``consensus_metrics``.
    """
    pw = pw.copy()
    pw["week"] = pw["week"].astype(int)
    rows: List[dict] = []
    weeks = sorted(pw["week"].unique())
    for wk in weeks + ["ALL"]:
        sub_w = pw if wk == "ALL" else pw[pw["week"] == wk]
        for pos in POS_ORDER:
            g = sub_w if pos == "ALL" else sub_w[sub_w["position"] == pos]
            if g.empty:
                continue
            r = {"week": str(wk), "position": pos, **_group_stats(g)}
            if wk != "ALL" and pos != "ALL":
                r["rho_ours"], r["rho_sleeper"], r["rho_t3"] = (
                    _spearman(g, c) for c in ("ours", "consensus", "t3")
                )
            else:
                r["rho_ours"], r["rho_sleeper"], r["rho_t3"] = (
                    _mean_rho(g, c) for c in ("ours", "consensus", "t3")
                )
            rows.append(r)
    cols = [
        "week", "position", "n_eligible", "n_missing", "n_matched", "n_fallback", "mae_ours", "mae_sleeper", "mae_t3", "gap",
        "gap_no_fallback", "bias_ours", "bias_sleeper", "rho_ours", "rho_sleeper", "rho_t3", "mae_ours_filled", "gap_filled",
        "band_coverage", "sd_ratio", "n_t3",
    ]  # fmt: skip
    return pd.DataFrame(rows).reindex(columns=cols)


PLAYER_WEEK_COLS = [
    "week", "player_id", "player_name", "position", "recent_team", "kickoff_utc", "board_file_utc", "consensus_capture_utc",
    "on_board", "ours", "consensus", "actual_points", "projection_source",
]  # fmt: skip


def _cutoff_note(published: bool) -> str:
    if published:
        return (
            "Kickoff cutoff: each player is graded on the last board and the last Sleeper snapshot captured before "
            "his own kickoff (board = filename timestamp, UTC; Sleeper = `projected_at`; kickoffs = schedule ET -> UTC)."
        )
    return (
        "Replay (not a published forecast): the board is the newest replay file, no kickoff cutoff; the Sleeper side "
        "keeps its pre-kickoff cutoff so the eligible population matches the published scorecard."
    )


def _reason_counts(excluded: Optional[pd.DataFrame]) -> dict:
    if excluded is None or excluded.empty:
        return {}
    return {str(k): int(v) for k, v in excluded["reason"].value_counts().items()}


def render_markdown(
    rows: pd.DataFrame,
    weeks_without_board: Iterable,
    season: int,
    scoring: str,
    source_counts: Optional[pd.DataFrame] = None,
    excluded: Optional[pd.DataFrame] = None,
    published: bool = True,
    weeks_not_ready: Iterable[Tuple[int, str]] = (),
) -> str:
    """Human-readable summary: headline, per-position table, per-week table, caveats.

    ``weeks_without_board`` holds week numbers or ``(week, reason)`` pairs.
    ``weeks_not_ready`` holds ``(week, reason)`` for weeks with a board whose results
    are missing or incomplete (not graded yet).
    """

    def f(v, nd=2, signed=False):
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return "-"
        return f"{v:+.{nd}f}" if signed else f"{v:.{nd}f}"

    lines = [
        f"# Season scorecard - {season} {scoring}",
        "",
        ("Published" if published else "Replay")
        + " board vs Sleeper (consensus) vs trailing-3-game average, matched player-weeks "
        "(played, consensus >= 5, on our board). Gap = ours - Sleeper MAE (positive = we are worse).",
        "",
    ]
    nb = sorted((w if isinstance(w, tuple) else (w, "")) for w in weeks_without_board)
    if nb:
        lines += [
            f"Week {', '.join(str(w) for w, _ in nb)}: no published board - excluded from every number below.",
            "",
        ]
        lines += [f"- Week {w}: {why}" for w, why in nb if why] + (
            [""] if any(why for _, why in nb) else []
        )
    nr = sorted(weeks_not_ready)
    if nr:
        lines += [f"Week {', '.join(str(w) for w, _ in nr)}: not graded yet - excluded from every number below.", ""]  # fmt: skip
        lines += [f"- Week {w}: {why}" for w, why in nr] + [""]
    lines += [_cutoff_note(published), ""]
    if excluded is not None:
        counts = _reason_counts(excluded)
        lines += [f"Excluded player-weeks (not graded on a later file): {len(excluded)}"
                  + (" - " + "; ".join(f"{k}: {v}" for k, v in counts.items()) if counts else "")
                  + ". Listed in `scorecard_excluded*.csv`; capture times of every graded row in `scorecard_player_weeks*.csv`.", ""]  # fmt: skip
    lines += ["## By position (all weeks pooled)", "",
              "| Pos | n elig | missing | fallback | n | MAE ours | MAE Sleeper | MAE t3 | gap | gap (no fallback) | gap (miss=0) | rho ours | rho Sleeper | rho t3 | band cov | SD ratio |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for _, r in rows[rows["week"] == "ALL"].iterrows():
        lines.append(
            f"| {r.position} | {int(r.n_eligible)} | {int(r.n_missing)} | {int(r.n_fallback)} | {int(r.n_matched)} | {f(r.mae_ours)} | {f(r.mae_sleeper)} | "
            f"{f(r.mae_t3)} | {f(r.gap, 3, True)} | {f(r.gap_no_fallback, 3, True)} | {f(r.gap_filled, 3, True)} | {f(r.rho_ours, 3)} | {f(r.rho_sleeper, 3)} | "
            f"{f(r.rho_t3, 3)} | {f(r.band_coverage)} | {f(r.sd_ratio)} |"
        )
    lines += ["", "## By week (all positions)", "",
              "| Week | n elig | missing | fallback rows | MAE ours | MAE Sleeper | MAE t3 | gap | gap (no fallback) | gap (miss=0) |", "|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for _, r in rows[(rows["week"] != "ALL") & (rows["position"] == "ALL")].iterrows():
        lines.append(
            f"| {r.week} | {int(r.n_eligible)} | {int(r.n_missing)} | {int(r.n_fallback)} | {f(r.mae_ours)} | {f(r.mae_sleeper)} | {f(r.mae_t3)} | "
            f"{f(r.gap, 3, True)} | {f(r.gap_no_fallback, 3, True)} | {f(r.gap_filled, 3, True)} |"
        )
    lines += ["", "## Week x position", "",
              "| Week | Pos | n | missing | MAE ours | MAE Sleeper | MAE t3 | bias ours | rho ours | rho Sleeper |", "|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for _, r in rows[(rows["week"] != "ALL") & (rows["position"] != "ALL")].iterrows():
        lines.append(
            f"| {r.week} | {r.position} | {int(r.n_matched)} | {int(r.n_missing)} | {f(r.mae_ours)} | {f(r.mae_sleeper)} | {f(r.mae_t3)} | "
            f"{f(r.bias_ours, 2, True)} | {f(r.rho_ours, 3)} | {f(r.rho_sleeper, 3)} |"
        )
    if source_counts is not None and not source_counts.empty:
        cols = list(source_counts.columns)
        lines += [
            "",
            "## Graded rows by projection_source",
            "",
            "| " + " | ".join(cols) + " |",
            "|" + "---|" * len(cols),
        ]
        lines += [
            "| " + " | ".join(str(v) for v in row) + " |"
            for row in source_counts.itertuples(index=False)
        ]
    lines += [
        "",
        "Definitions: MAE/bias pool matched rows. rho = mean of within (week, position) Spearman, groups of >= 10 "
        "(`src/consensus_metrics.py`). `gap (miss=0)` scores eligible players with no board row as 0. "
        "`consensus_fallback` rows carry Sleeper's own number, so `gap` flatters us by their share; `gap (no fallback)` drops them from both sides. "
        "band cov = share with floor <= actual <= ceiling. SD ratio = SD(ours)/SD(Sleeper) on matched rows. "
        "t3 columns skip players with no prior game (n_t3 in the CSV).",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
WEEK_STATUS_COLS = ["week", "status", "reason"]


def scheduled_teams(schedule: Optional[pd.DataFrame], week: int) -> set:
    """Every team with a game in ``week``, read from the schedule rows themselves.

    Unlike ``team_kickoffs_utc`` this keeps a game whose kickoff is TBD/unreadable.
    """
    if schedule is None or schedule.empty:
        return set()
    wk = schedule[schedule["week"] == week]
    return {str(t) for col in ("home_team", "away_team") for t in wk[col].dropna()}


def incomplete_results_reason(
    actuals_w: pd.DataFrame, kickoffs: dict, scheduled: Optional[set] = None
) -> Optional[str]:
    """Why a week's results are not complete yet, or None when every scheduled team has stats.

    A week is graded only once every team with a scheduled game has player stats: a
    mid-week run (Thursday and Saturday games in, Sunday still to play) would otherwise
    publish a handful of early games as that week's grade. No schedule = cannot tell,
    so the week is not held back on this rule.
    """
    scheduled = set(kickoffs) | set(scheduled or ())
    if not scheduled:
        return None
    teams = (
        set(actuals_w["recent_team"].dropna().astype(str))
        if "recent_team" in actuals_w.columns
        else set()
    )
    have = len(scheduled & teams)
    if have == len(scheduled):
        return None
    return f"results incomplete: {have} of {len(scheduled)} scheduled teams have stats"


def board_weeks(
    data_root: str, season: int, subdir: str = PUBLISHED_SUBDIR
) -> List[int]:
    """Weeks with a board directory (any file) for ``season``."""
    root = os.path.join(data_root, "gold", *subdir.split("/"), f"season={season}")
    out = []
    for d in glob.glob(os.path.join(root, "week=*")):
        try:
            out.append(int(os.path.basename(d).split("=", 1)[1]))
        except ValueError:
            continue
    return sorted(out)


def _parse_weeks(spec: Optional[str]) -> Optional[List[int]]:
    if not spec:
        return None
    if "-" in spec:
        lo, hi = spec.split("-", 1)
        return list(range(int(lo), int(hi) + 1))
    return [int(x) for x in spec.split(",")]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--scoring", default="half_ppr")
    ap.add_argument(
        "--weeks", help="e.g. 1-9 or 1,2,5 (default: every week with actuals)"
    )
    ap.add_argument("--min-consensus", type=float, default=CONSENSUS_MIN_PTS)
    ap.add_argument("--data-root", default=os.path.join(_ROOT, "data"))
    ap.add_argument(
        "--board-subdir",
        default="projections",
        help="gold sub-path, e.g. projections_shadow/<tag>",
    )
    ap.add_argument(
        "--out-dir", default=None, help="default output/grading/season=YYYY"
    )
    ap.add_argument(
        "--label", default="", help="suffix for the output files, e.g. _regen"
    )
    args = ap.parse_args(argv)

    actuals = load_actuals(args.data_root, args.season, args.scoring)
    if actuals.empty:
        print("No Bronze weekly actuals found.", file=sys.stderr)
        return 2
    cur = actuals[actuals["season"] == args.season]
    actual_weeks = {int(w) for w in cur["week"].unique()}
    # Every week up to the newest with results OR a board, so a week with no board, or a
    # board still waiting on its games, is reported as not graded instead of vanishing.
    last = max(
        actual_weeks | set(board_weeks(args.data_root, args.season, args.board_subdir)),
        default=0,
    )
    weeks = _parse_weeks(args.weeks) or list(range(1, last + 1))

    schedule = _load_schedules(args.season)
    published = args.board_subdir == PUBLISHED_SUBDIR
    pws, excl, no_board, not_ready, status = [], [], [], [], []
    for wk in weeks:
        wdir = board_dir(args.data_root, args.season, wk, args.board_subdir)
        actuals_w = cur[cur["week"] == wk]
        kickoffs = team_kickoffs_utc(schedule, wk)
        if scoring_board(wdir, args.scoring) is None:
            why = missing_board_reason(wdir, args.scoring)
            no_board.append((wk, why))
            status.append((wk, "no_board", why))
            continue
        if actuals_w.empty:
            not_ready.append((wk, "no results yet"))
            status.append((wk, "awaiting_results", "no results yet"))
            continue
        partial = incomplete_results_reason(
            actuals_w, kickoffs, scheduled_teams(schedule, wk)
        )
        if partial:
            not_ready.append((wk, partial))
            status.append((wk, "partial_results", partial))
            continue
        pw_w, ex_w = grade_week(
            args.data_root, args.season, wk, args.scoring, actuals_w, kickoffs,
            args.board_subdir, args.min_consensus,
        )  # fmt: skip
        if pw_w.empty:
            status.append((wk, "no_eligible", "no gradable player-weeks"))
            not_ready.append((wk, "no gradable player-weeks"))
        elif not pw_w["on_board"].any():
            status.append((wk, "no_matches", "no player matched the board"))
            not_ready.append((wk, "no player matched the board"))
        else:
            pws.append(pw_w)
            status.append((wk, "graded", ""))
        excl.append(ex_w)
    out_dir = args.out_dir or os.path.join(
        _ROOT, "output", "grading", f"season={args.season}"
    )
    os.makedirs(out_dir, exist_ok=True)
    # One row per week considered: graded, or why not. The website reads this to say
    # "graded through week N" and name every missing week with its reason.
    pd.DataFrame(status, columns=WEEK_STATUS_COLS).to_csv(
        os.path.join(out_dir, f"scorecard_weeks{args.label}.csv"), index=False
    )
    if not pws:
        print(
            "No week could be graded (no board, results not in, or no player "
            f"matched); per-week reasons in scorecard_weeks{args.label}.csv.",
            file=sys.stderr,
        )
        return 2
    pw = pd.concat(pws, ignore_index=True)
    excluded = (
        pd.concat(excl, ignore_index=True)
        if excl
        else pd.DataFrame(columns=EXCLUDED_COLS)
    )
    rows = scorecard_rows(pw)
    src = (
        pw[pw["on_board"]]
        .groupby(["week", "projection_source"])
        .size()
        .unstack(fill_value=0)
        .reset_index()
        if pw["projection_source"].notna().any()
        else None
    )

    rows.round(6).to_csv(
        os.path.join(out_dir, f"scorecard{args.label}.csv"), index=False
    )
    miss = pw[~pw["on_board"]][
        [
            "week",
            "player_id",
            "player_name",
            "position",
            "recent_team",
            "consensus",
            "actual_points",
        ]
    ]
    miss.sort_values(["week", "consensus"], ascending=[True, False]).to_csv(
        os.path.join(out_dir, f"scorecard_missing{args.label}.csv"), index=False
    )
    # Per player-week: which forecast was graded and when it was captured.
    pw.reindex(columns=PLAYER_WEEK_COLS).sort_values(
        ["week", "kickoff_utc", "player_id"]
    ).to_csv(
        os.path.join(out_dir, f"scorecard_player_weeks{args.label}.csv"),
        index=False,
        float_format="%.4f",
    )
    excluded.sort_values(["week", "reason", "player_id"]).to_csv(
        os.path.join(out_dir, f"scorecard_excluded{args.label}.csv"),
        index=False,
        float_format="%.4f",
    )
    md = render_markdown(
        rows,
        no_board,
        args.season,
        args.scoring,
        src,
        excluded=excluded,
        published=published,
        weeks_not_ready=not_ready,
    )
    with open(
        os.path.join(out_dir, f"scorecard{args.label}.md"), "w", encoding="utf-8"
    ) as fh:
        fh.write(md)
    allr = rows[(rows["week"] == "ALL") & (rows["position"] == "ALL")].iloc[0]
    print(
        f"n eligible {int(allr.n_eligible)}, missing {int(allr.n_missing)}, MAE ours {allr.mae_ours:.3f} "
        f"Sleeper {allr.mae_sleeper:.3f} t3 {allr.mae_t3:.3f}; gap {allr.gap:+.3f} (miss=0 {allr.gap_filled:+.3f}); "
        f"weeks without board: {[w for w, _ in no_board] or 'none'}"
    )
    print(
        f"gap excluding consensus_fallback rows: {allr.gap_no_fallback:+.3f}; fallback rows: {int(allr.n_fallback)} "
        f"(by week {({int(r.week): int(r.n_fallback) for r in rows[(rows['position'] == 'ALL') & (rows['week'] != 'ALL')].itertuples()})})"
    )
    print(
        f"{_cutoff_note(published)} Excluded player-weeks: {len(excluded)} {_reason_counts(excluded) or ''}"
    )
    print(f"Wrote {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
