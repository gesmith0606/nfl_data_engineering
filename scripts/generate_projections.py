#!/usr/bin/env python3
"""
Generate NFL Fantasy Football Projections

Pulls Silver-layer player data from S3, runs the projection engine,
and writes results to the Gold layer.

Usage:
    python scripts/generate_projections.py --week 1 --season 2026 --scoring ppr
    python scripts/generate_projections.py --week 10 --season 2025 --scoring half_ppr
    python scripts/generate_projections.py --preseason --season 2026 --scoring standard
"""

import sys
import os
import argparse
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logging.basicConfig(level=logging.INFO)

import boto3
import pandas as pd
from dotenv import load_dotenv

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import glob as globmod  # noqa: E402

from nfl_data_integration import NFLDataFetcher  # noqa: E402
from projection_engine import (  # noqa: E402
    generate_weekly_projections,
    generate_preseason_projections,
    apply_injury_adjustments,
    live_injury_report,
    merge_injury_sources,
    soften_unconfirmed_outs,
    apply_unconfirmed_out_discount,
    UNCONFIRMED_OUT_MULTIPLIER,
    apply_sentiment_adjustments,
    apply_event_adjustments,
    load_latest_sentiment,
    add_floor_ceiling,
)
from kicker_analytics import (  # noqa: E402
    compute_kicker_stats,
    compute_team_kicker_features,
    compute_opponent_kicker_features,
)
from kicker_projection import generate_kicker_projections  # noqa: E402
from scoring_calculator import list_scoring_formats  # noqa: E402
from utils import download_latest_parquet, latest_parquet_per_dir  # noqa: E402
from sleeper_consensus_anchor import (  # noqa: E402
    SUPPORTED_POSITIONS as SUPPORTED_CONSENSUS_ANCHOR_POSITIONS,
    _load_sleeper_week,
    apply_sleeper_anchors,
    resolve_sleeper_anchor_configs,
)
from dispersion_shrink import SHRINK_FACTOR as DISPERSION_SHRINK_FACTOR  # noqa: E402
from dispersion_shrink import (  # noqa: E402
    SHRINK_FACTOR_BY_POSITION as DISPERSION_SHRINK_BY_POSITION,
)

#: Minimum share of a position's STARTABLE rows (projected >= 5 pts) that the
#: Sleeper anchor must match before the run warns. Raw all-rows coverage is
#: not a useful alert threshold — see the comment at the guard itself.
STARTABLE_COVERAGE_MIN: float = 0.90
import config  # noqa: E402


PROJECT_ROOT = os.path.join(os.path.dirname(__file__), "..")
SILVER_DIR = os.path.join(PROJECT_ROOT, "data", "silver")
BRONZE_DIR = os.path.join(PROJECT_ROOT, "data", "bronze")
GOLD_DIR = os.path.join(PROJECT_ROOT, "data", "gold")

#: Gold sub-root for SHADOW boards (``--shadow-tag``). Deliberately a sibling
#: of ``projections/`` -- never inside it -- so no prod reader (web API,
#: sanity check, check_ml_output, grading) can pick a shadow board up as
#: "latest". See .planning/EARLY_SEASON_PRIOR_GATE.md "Shadow run".
SHADOW_GOLD_ROOT = "projections_shadow"
_SHADOW_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")


def weekly_projection_key(
    season: int,
    week: int,
    scoring: str,
    ts: str,
    shadow_tag: Optional[str] = None,
) -> str:
    """Build the Gold key (relative to ``data/gold/``) for a weekly board.

    Args:
        season: NFL season.
        week: NFL week (written unpadded, matching every existing reader).
        scoring: Scoring format (encoded in the filename).
        ts: ``YYYYMMDD_HHMMSS`` run timestamp.
        shadow_tag: When set, the board goes to
            ``projections_shadow/<tag>/season=/week=/`` instead of the prod
            serving path ``projections/season=/week=/``.

    Returns:
        Relative key, e.g.
        ``projections/season=2026/week=3/projections_half_ppr_<ts>.parquet``.

    Raises:
        ValueError: If ``shadow_tag`` is not a safe lowercase path component.
    """
    if shadow_tag is not None and not _SHADOW_TAG_RE.match(shadow_tag):
        raise ValueError(
            f"invalid shadow tag {shadow_tag!r}: use lowercase letters, digits, _"
        )
    prefix = f"{SHADOW_GOLD_ROOT}/{shadow_tag}" if shadow_tag else "projections"
    return f"{prefix}/season={season}/week={week}/projections_{scoring}_{ts}.parquet"


#: ``proj_``-prefixed columns that identify the row (its target season and
#: week) rather than a projected stat. Stat resets must never touch them: the
#: bye/injury invariants used to zero them on every sidelined row.
NON_STAT_PROJ_COLS: Tuple[str, ...] = ("proj_season", "proj_week")
_POINT_COLS: Tuple[str, ...] = (
    "projected_points",
    "projected_floor",
    "projected_ceiling",
)


def _zeroable_cols(columns) -> List[str]:
    """Stat and point columns an Out/bye row is zeroed on (identifiers excluded)."""
    return [
        c
        for c in columns
        if (c.startswith("proj_") and c not in NON_STAT_PROJ_COLS) or c in _POINT_COLS
    ]


def enforce_sidelined_invariants(
    projections: pd.DataFrame,
) -> Tuple[pd.DataFrame, int, int]:
    """Re-zero bye-week and Out rows after every blend that could revive them.

    See the call site in ``main`` for why. Identifier columns
    (``NON_STAT_PROJ_COLS``) are left intact.

    Returns:
        ``(projections, revived_bye, resurrected)``: the counts of bye and
        Out rows that still carried points into the reset.
    """
    revived_bye = resurrected = 0
    if projections.empty:
        return projections, 0, 0
    cols = _zeroable_cols(projections.columns)
    if "is_bye_week" in projections.columns:
        on_bye = projections["is_bye_week"].fillna(False).astype(bool)
        if on_bye.any():
            revived_bye = int((on_bye & (projections["projected_points"] > 0)).sum())
            projections.loc[on_bye, cols] = 0.0
    if "injury_multiplier" in projections.columns:
        sidelined = projections["injury_multiplier"] == 0.0
        if sidelined.any():
            resurrected = int((sidelined & (projections["projected_points"] > 0)).sum())
            projections.loc[sidelined, cols] = 0.0
    return projections, revived_bye, resurrected


def stamp_partition_keys(df: pd.DataFrame, season: int, week: int) -> pd.DataFrame:
    """Write the board's partition season/week onto every row.

    Sets ``season``/``week`` and, when present, ``proj_season``/``proj_week``.
    """
    out = df.copy()
    out["season"] = int(season)
    out["week"] = int(week)
    for col, val in (("proj_season", season), ("proj_week", week)):
        if col in out.columns:
            out[col] = int(val)
    return out


def _load_implied_totals(
    schedules_df: pd.DataFrame, week: int
) -> Optional[Dict[str, float]]:
    """Compute per-team implied scoring totals from schedule lines.

    Uses the nflverse convention:
        home_implied = (total_line + spread_line) / 2
        away_implied = (total_line - spread_line) / 2

    where ``spread_line`` is the expected HOME margin — POSITIVE when the
    home team is favoured (verified vs moneylines, 99.6% agreement
    2022-24). The favourite gets the larger implied total.

    Args:
        schedules_df: Game schedule DataFrame with ``week``,
            ``home_team``, ``away_team``, ``total_line``, and
            ``spread_line`` columns.
        week: NFL week number.

    Returns:
        Dict mapping team abbreviation to implied points, or None if
        required columns are missing or no games match.
    """
    required = {"week", "home_team", "away_team", "total_line", "spread_line"}
    if schedules_df.empty or not required.issubset(schedules_df.columns):
        return None

    games = schedules_df[schedules_df["week"] == week].dropna(
        subset=["total_line", "spread_line"]
    )
    if games.empty:
        return None

    implied: Dict[str, float] = {}
    for _, row in games.iterrows():
        total = float(row["total_line"])
        spread = float(row["spread_line"])
        implied[row["home_team"]] = round((total + spread) / 2, 2)
        implied[row["away_team"]] = round((total - spread) / 2, 2)

    return implied


def _read_local_parquet(base_dir: str, key_pattern: str) -> pd.DataFrame:
    """Read latest parquet from a local directory matching a glob pattern."""
    pattern = os.path.join(base_dir, key_pattern)
    files = sorted(globmod.glob(pattern))
    if not files:
        return pd.DataFrame()
    return pd.read_parquet(files[-1])


# ---------------------------------------------------------------------------
# S3 helpers
# ---------------------------------------------------------------------------


def _s3_client(creds):
    return boto3.client(
        "s3",
        aws_access_key_id=creds["access_key"],
        aws_secret_access_key=creds["secret_key"],
        region_name=creds["region"],
    )


def upload_df(df, bucket, key, creds) -> str:
    tmp = f"/tmp/{key.replace('/', '_')}.parquet"
    df.to_parquet(tmp, index=False)
    _s3_client(creds).upload_file(tmp, bucket, key)
    os.remove(tmp)
    uri = f"s3://{bucket}/{key}"
    print(f"  Uploaded -> {uri}")
    return uri


# ---------------------------------------------------------------------------
# Floor/ceiling — quantile-model feature wiring
# ---------------------------------------------------------------------------


def attach_floor_ceiling_with_features(
    projections: pd.DataFrame,
    season: int,
    week: int,
    use_conformal: bool,
    log=print,
) -> pd.DataFrame:
    """Add projected_floor/projected_ceiling, wiring in real features first.

    ``add_floor_ceiling()``'s quantile-model path only engages when the
    frame it receives carries the model's feature columns (see
    ``has_features`` in ``projection_engine.add_floor_ceiling()``). The
    weekly CLI's ``projections`` frame is the trimmed output shape
    (``proj_passing_yards``, ``projected_points``, ...) — it never has
    them, so this call site always silently fell through to the heuristic
    +/-mult fallback, for every call, with or without ``--conformal-bands``
    (``.planning/QUANTILE_REFIT_2026_08_15.md`` section 7). This assembles
    the real feature vector (same source used by the ``--ml`` branch) and
    joins it onto ``projections`` by ``player_id`` so the quantile path can
    actually fire; only the two new floor/ceiling columns are kept
    afterward, so output schema is unchanged.

    A separate, real gap surfaces once features are wired through: some
    seasons' Silver ``advanced`` join is missing columns the shipped
    quantile imputer was fit on (e.g. ``qbr_*`` — confirmed 2024/2025 have
    zero QBR columns while 2022/2023 have 16; a Bronze/Silver QBR coverage
    gap, not a code bug here). ``sklearn.SimpleImputer.transform()`` raises
    rather than gracefully imputing when handed a strict subset of its
    fit-time columns, so any single missing column would otherwise crash
    the whole quantile path back to the heuristic fallback. Any of the
    model's ``feature_cols`` absent from the assembled frame are added as
    all-NaN — the imputer's own median statistics (verified non-NaN by
    ``quantile_models._check_imputer_statistics``) fill them in, same as
    a legitimately-missing-at-training-time column already does.

    Args:
        projections: Weekly projections frame (``player_id``,
            ``projected_points``, ``position``, ...).
        season: NFL season year (feature assembly + week filter).
        week:   NFL week number (feature row filter).
        use_conformal: Forwarded to ``add_floor_ceiling``.
        log:    Callable for status/warning lines (default ``print``; tests
            may pass a list-collecting stub).

    Returns:
        ``projections`` with ``projected_floor``/``projected_ceiling``
        columns added; all other columns and row order unchanged.
    """
    floor_ceiling_input = projections
    try:
        from player_feature_engineering import assemble_player_features
        from quantile_models import load_quantile_models

        feat_df = assemble_player_features(season=season)
        if not feat_df.empty and "week" in feat_df.columns:
            feat_df = feat_df[feat_df["week"] == week]
        if (
            not feat_df.empty
            and "player_id" in feat_df.columns
            and "player_id" in projections.columns
        ):
            qdata = load_quantile_models()
            if qdata is not None:
                # Backfill the UNION of feature sets: the top-level list is
                # the legacy/shared vintage, but since the 2026-08-16
                # consolidation QB/RB/TE carry per-position feature_cols
                # (graph vintage) that may include columns the top-level
                # list lacks. Any model's missing columns become NaN so its
                # imputer medians them instead of transform() raising.
                needed = set(qdata.get("feature_cols", []))
                for pos_meta in (qdata.get("per_position") or {}).values():
                    if isinstance(pos_meta, dict):
                        needed.update(pos_meta.get("feature_cols", []))
                missing = [c for c in needed if c not in feat_df.columns]
                if missing:
                    feat_df = pd.concat(
                        [
                            feat_df,
                            pd.DataFrame(
                                float("nan"), index=feat_df.index, columns=missing
                            ),
                        ],
                        axis=1,
                    )
            feat_lookup = feat_df.drop_duplicates("player_id").set_index("player_id")
            new_cols = [c for c in feat_lookup.columns if c not in projections.columns]
            floor_ceiling_input = projections.join(
                feat_lookup[new_cols], on="player_id"
            )
        else:
            log(
                "WARN: Could not assemble feature vector for floor/ceiling "
                f"(season {season} week {week}); quantile-model path will "
                "fall back to heuristic multipliers"
            )
    except Exception as e:
        log(
            f"WARN: Could not assemble feature vector for floor/ceiling: {e}; "
            "quantile-model path will fall back to heuristic multipliers"
        )

    floor_ceiling_input = add_floor_ceiling(
        floor_ceiling_input, use_conformal=use_conformal
    )
    projections = projections.copy()
    projections["projected_floor"] = floor_ceiling_input["projected_floor"]
    projections["projected_ceiling"] = floor_ceiling_input["projected_ceiling"]
    return projections


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    load_dotenv()

    formats = list_scoring_formats()
    parser = argparse.ArgumentParser(
        description="NFL Fantasy Football Projection Generator"
    )
    parser.add_argument("--season", type=int, default=2026, help="Target season")
    parser.add_argument("--week", type=int, help="Target week (weekly projection mode)")
    parser.add_argument(
        "--preseason", action="store_true", help="Run pre-season projection mode"
    )
    parser.add_argument(
        "--scoring", choices=formats, default="half_ppr", help="Scoring format"
    )
    parser.add_argument(
        "--output",
        choices=["s3", "csv", "both"],
        default="both",
        help="Output destination",
    )
    parser.add_argument(
        "--output-dir",
        default="output/projections",
        help="Local CSV output directory (default: output/projections)",
    )
    parser.add_argument(
        "--ml",
        action="store_true",
        help="Use ML router: QB/RB via XGB, WR/TE via hybrid residual correction",
    )
    parser.add_argument(
        "--no-fresh-rolling",
        action="store_true",
        help=(
            "Weekly mode: reproduce the pre-2026-09-23 double lag (week W "
            "projected from the W-1 Silver row's shift(1) rolling columns, "
            "which stop at game W-2). By default week W uses games 1..W-1 "
            "(SHIPPED, see .planning/WEEKLY_DOUBLE_LAG_GATE.md)."
        ),
    )
    parser.add_argument(
        "--no-bye-returns",
        action="store_true",
        help=(
            "Weekly mode: reproduce the pre-2026-09-23 board, which dropped "
            "players whose team was on bye in W-1 (no W-1 Silver row). By "
            "default they are projected from their latest row."
        ),
    )
    parser.add_argument(
        "--constrain",
        action="store_true",
        help="Apply team-level constraints so player totals align with implied team totals",
    )
    parser.add_argument(
        "--include-kickers",
        action="store_true",
        help="Include kicker (K) projections from PBP data",
    )
    parser.add_argument(
        "--conformal-bands",
        action="store_true",
        default=False,
        help=(
            "Apply conformal width factors to quantile floor/ceiling bands "
            "(ELITE 2.5). Widens the 10-90 band per position to reach ~80%% "
            "empirical coverage (raw quantile bands under-cover at ~72-75%%). "
            "Only affects the quantile-model path of add_floor_ceiling. "
            "Default: False (opt-in)."
        ),
    )
    parser.add_argument(
        "--use-sentiment",
        action="store_true",
        default=False,
        help=(
            "Apply Gold-layer sentiment multipliers after injury adjustments. "
            "Requires data/gold/sentiment/ output from the sentiment pipeline. "
            "Default: False (opt-in to preserve backward compatibility)."
        ),
    )
    parser.add_argument(
        "--no-consensus-anchor",
        action="store_true",
        default=False,
        help=(
            "Preseason mode only: skip blending projected points toward "
            "external consensus rankings (Sleeper/FantasyPros/ESPN/"
            "DraftSharks caches in data/external/). Anchoring is ON by "
            "default because the raw 2-season heuristic lags market context "
            "(2026 audit Spearman vs consensus: QB 0.73, WR 0.79, RB 0.83, "
            "TE 0.89); weights per position in consensus_anchor.py."
        ),
    )
    parser.add_argument(
        "--props-blend",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: blend projections toward prop-implied points "
            "from the latest Bronze props snapshot (RB-first per "
            ".planning/PROP_IMPLIED_DECISION.md). OPT-IN and provisional "
            "until the pre-registered backtest gate passes (Sept+)."
        ),
    )
    parser.add_argument(
        "--season-props-blend",
        action="store_true",
        default=False,
        help=(
            "Preseason mode only: blend projected_season_points toward "
            "season-long prop-implied points from the latest DraftKings "
            "season futures snapshot (data/bronze/dk/season_props/; ingest "
            "via scripts/bronze_season_props_ingestion.py). OPT-IN and "
            "provisional — lambdas in src/season_prop_implied.py."
        ),
    )
    parser.add_argument(
        "--vacated-opportunity",
        action="store_true",
        default=False,
        help=(
            "Preseason mode only: boost players absorbing offseason-vacated "
            "target/carry share (UC1 graph feature — departures diffed from "
            "prior-season usage, distributed by depth-chart claim). OPT-IN "
            "until the preseason backtest gate passes "
            "(.planning/GRAPH_USECASES_2026_07.md)."
        ),
    )
    parser.add_argument(
        "--early-season-prior",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only, weeks 3-6: blend projections toward the "
            "player's prior-season per-game half-PPR points (min 6 games "
            "played; no prior -> no adjustment). Fixed decaying schedule "
            "w={3:0.4, 4:0.3, 5:0.2, 6:0.1}; QB/RB/WR/TE only. Lever #1 from "
            ".planning/CONSENSUS_ERROR_DECOMPOSITION.md — OPT-IN and "
            "provisional until the pre-registered backtest gate passes "
            "(.planning/EARLY_SEASON_PRIOR_GATE.md)."
        ),
    )
    parser.add_argument(
        "--early-season-prior-weight",
        type=float,
        default=1.0,
        help=(
            "Scale multiplier on the --early-season-prior weight schedule "
            "(default 1.0 = schedule as-is; 0 disables)."
        ),
    )
    parser.add_argument(
        "--adp-prior",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only, weeks 1-6: blend projections toward "
            "draft-time ADP-implied per-game points (Fantasy Football "
            "Calculator snapshot, data/adp/history/). A log10(ADP)->PPG "
            "mapping is fit per position, walk-forward on prior seasons "
            "only. Fixed decaying schedule w={1:0.5, 2:0.45, 3:0.4, 4:0.3, "
            "5:0.2, 6:0.1}; QB/RB/WR/TE only. Draft-time-ADP hypothesis — "
            "OPT-IN and provisional until the pre-registered backtest gate "
            "passes (.planning/ADP_EARLY_SEASON_GATE.md)."
        ),
    )
    parser.add_argument(
        "--adp-prior-weight",
        type=float,
        default=1.0,
        help=(
            "Scale multiplier on the --adp-prior weight schedule "
            "(default 1.0 = schedule as-is; 0 disables)."
        ),
    )
    parser.add_argument(
        "--qb-starter-floor",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: raise a QB's projection to a starter-tier "
            "floor when he is listed as this week's depth-chart QB1 but his "
            "own trailing passing-yards history is still backup-level "
            "(missing or < 92 yds/game). Lever #3 from "
            ".planning/CONSENSUS_ERROR_DECOMPOSITION.md — OPT-IN and "
            "provisional until the pre-registered backtest gate passes "
            "(.planning/QB_STARTER_FLOOR_GATE.md)."
        ),
    )
    parser.add_argument(
        "--depth-chart-as-of",
        default=None,
        help=(
            "Week 1 only: date/time (UTC, e.g. 2026-09-09) of the OurLads "
            "depth-chart snapshot that gates the prior-season seed — the latest "
            "snapshot at or before it is used. Default: latest snapshot. Set it "
            "when regenerating a past Week 1 so post-kickoff charts don't leak."
        ),
    )
    parser.add_argument(
        "--qb-starter-floor-haircut",
        type=float,
        default=0.8,
        help=(
            "Discount multiplier on the starter-tier baseline used for "
            "--qb-starter-floor (default 0.8)."
        ),
    )
    parser.add_argument(
        "--rb-tail-calibration",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: correct RB magnitude-tail miscalibration. "
            "<8pt projections for snap-share-rising RBs (trailing slope > "
            "0.15) are blended toward trailing-2-week opportunity-implied "
            "PPG; 14+pt projections are shrunk toward the same-week RB "
            "position mean. Lever #2 from "
            ".planning/CONSENSUS_ERROR_DECOMPOSITION.md — OPT-IN and "
            "provisional until the pre-registered backtest gate passes "
            "(.planning/RB_TAIL_CALIBRATION_GATE.md)."
        ),
    )
    parser.add_argument(
        "--rb-tail-low-weight",
        type=float,
        default=0.4,
        help="Blend weight toward trailing opportunity PPG for --rb-tail-calibration low band (default 0.4).",
    )
    parser.add_argument(
        "--rb-tail-high-shrink",
        type=float,
        default=0.15,
        help="Blend weight toward the position mean for --rb-tail-calibration high band (default 0.15).",
    )
    parser.add_argument(
        "--wr-tiebreak",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: nudge apart adjacent near-tied WR pairs "
            "(projected within 1.5 pts) whose trailing target-share slope "
            "disagrees with our projected order. Lever from "
            ".planning/WR_ORDERING_DIAGNOSIS.md finding #2 — OPT-IN and "
            "provisional until the pre-registered backtest gate passes "
            "(.planning/WR_TIEBREAK_GATE.md)."
        ),
    )
    parser.add_argument(
        "--ecr-anchor",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: blend/nudge WR ordering toward weekly "
            "FantasyPros expert-consensus rank (ECR), Thursday-leak "
            "excluded. Lever from .planning/WR_ECR_ORDINAL_GATE.md — "
            "OPT-IN and provisional until the pre-registered backtest gate "
            "passes. NOTE: no-op in live production until a 2026 "
            "forward-capture ECR source is wired in (the committed archive "
            "stops Aug 2025 — see .planning/FP_ECR_HISTORY_COVERAGE.md)."
        ),
    )
    parser.add_argument(
        "--ecr-anchor-mode",
        choices=["near_tie", "blend"],
        default="near_tie",
        help="--ecr-anchor mechanism: near_tie (default, mechanism b) or blend (mechanism a).",
    )
    parser.add_argument(
        "--ecr-anchor-weight",
        type=float,
        default=0.3,
        help="Blend weight for --ecr-anchor-mode blend (default 0.3; ignored for near_tie).",
    )
    parser.add_argument(
        "--consensus-anchor-src",
        choices=["sleeper"],
        default=None,
        help=(
            "Weekly mode only: blend/nudge a position's ordering toward "
            "historical Sleeper weekly consensus projections (a second, "
            "independent consensus source vs --ecr-anchor's FantasyPros "
            "ECR). SHIPPED DEFAULT-ON for WR (2026-08-22, "
            ".planning/SLEEPER_CONSENSUS_ANCHOR_GATE.md) and RB+TE "
            "(2026-09-23, .planning/SLEEPER_ANCHOR_QB_RB_TE_GATE.md), each "
            "mode=blend weight=0.5, plus QB (SHIPPED 2026-10-21, "
            ".planning/SEASON_2026_MIDSEASON_RETRO.md). Disable via "
            "--no-sleeper-anchor. Passing this flag explicitly REPLACES the "
            "whole shipped set with the single --consensus-anchor-position/"
            "-mode/-weight given (e.g. WR blend 0.5 alone reproduces the "
            "pre-RB/TE baseline). NOTE: "
            "this same Sleeper Bronze data is also our own grading "
            "benchmark elsewhere in the repo — see the gate doc's "
            "grading-circularity note before interpreting any live output."
        ),
    )
    parser.add_argument(
        "--consensus-anchor-position",
        choices=list(SUPPORTED_CONSENSUS_ANCHOR_POSITIONS),
        default="WR",
        help="Position pool to anchor (default WR, the pre-registered primary).",
    )
    parser.add_argument(
        "--consensus-anchor-mode",
        choices=["near_tie", "blend"],
        default="near_tie",
        help="--consensus-anchor-src mechanism: near_tie (default) or blend.",
    )
    parser.add_argument(
        "--consensus-anchor-weight",
        type=float,
        default=0.3,
        help="Blend weight for --consensus-anchor-mode blend (default 0.3; ignored for near_tie).",
    )
    parser.add_argument(
        "--no-sleeper-anchor",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: disable the default-on Sleeper consensus "
            "anchor (WR+RB+TE+QB, blend, weight=0.5 each — SHIPPED "
            ".planning/SLEEPER_CONSENSUS_ANCHOR_GATE.md + "
            "SLEEPER_ANCHOR_QB_RB_TE_GATE.md). Mirrors "
            "--no-consensus-anchor's naming convention for the preseason "
            "lever. No effect in --preseason mode (the Sleeper anchor "
            "never applies there). Also disables "
            "--consensus-anchor-extra-position."
        ),
    )
    parser.add_argument(
        "--no-band-calibration",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: disable the default-on empirical floor/ceiling "
            "band calibration (SHIPPED 2026-10-21, "
            ".planning/MODEL_ASSESSMENT_2026_10_21.md). The published band "
            "covered only 29.8%% of actual outcomes against its ~80%% design "
            "target (QB 60.9/RB 32.9/WR 24.8/TE 20.9) because the fallback "
            "band is multiplicative and symmetric while fantasy residuals "
            "scale with the projection and skew upward. Refits per-position "
            "residual quantiles from THIS season's completed weeks only "
            "(leak-free); walk-forward coverage 30.6%% -> 83.2%%. Falls back "
            "to the existing band for weeks with too little history."
        ),
    )
    parser.add_argument(
        "--no-dispersion-shrink",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: disable the default-on per-position "
            "dispersion shrinkage (SHIPPED 2026-10-21, "
            ".planning/SEASON_2026_MIDSEASON_RETRO.md). The lever pulls each "
            "position's rows toward that position's own startable-pool mean "
            f"at k={DISPERSION_SHRINK_FACTOR}, correcting the 2026 w1-6 "
            "over-dispersion (our top tiers over-projected by +2 to +4 pts "
            "while the bottom under-projected). Replayed on w3-6: MAE "
            "5.440 -> 5.390 alone, 5.364 with the QB anchor. Applies to "
            "the >=5pt startable pool only. Monotone "
            "within a position, so rank ordering is untouched. No effect in "
            "--preseason mode."
        ),
    )
    parser.add_argument(
        "--no-coverage-guard",
        action="store_true",
        default=False,
        help=(
            "Weekly --ml mode only: disable the default-on serve-time "
            "feature-coverage guard (src/residual_coverage.py). The guard skips "
            "a position's residual correction, labels the rows "
            "projection_source='heuristic' (residual_skip_reason="
            "'coverage_guard') and prints a ::warning:: when the share of "
            "populated cells in its feature matrix is under "
            "residual_coverage.MIN_RATIO of what the model was trained on. "
            "2026 local data: QB matrix 48%% populated vs 85%% at training and "
            "the QB residual then scored MAE 6.38 vs 5.97 for the bare heuristic."
        ),
    )
    parser.add_argument(
        "--no-consensus-fallback",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: disable the default-on consensus fallback "
            "(src/consensus_fallback.py). The engine projects week W from "
            "week W-1 stats, so a player with no recent game (returning from "
            "an absence, a week-2/3 debut, a spot starter) has no board row; "
            "2026 weeks 1-9 dropped 34 of 1,294 consensus>=5 player-weeks "
            "(Puka Nacua wk4, 30.2 pts) and scoring them as zero doubled the "
            "gap to Sleeper. With the fallback ON every skill player the "
            "consensus rates >= 5 gets a row carrying the consensus number "
            "and projection_source='consensus_fallback'."
        ),
    )
    parser.add_argument(
        "--dispersion-shrink-k",
        type=float,
        default=None,
        help=(
            "Shrink factor for the dispersion lever: adjusted = centre + k * "
            "(projected - centre), for EVERY position (1.0 is an explicit "
            "no-op; must be in (0, 1]). Omitted = the fitted per-position "
            f"defaults {DISPERSION_SHRINK_BY_POSITION} (WR 1.0 = no shrink; "
            "leave-one-week-out on 2026 w1-9, see "
            ".planning/PROJECTION_CALIBRATION_FIT_2026_11.md)."
        ),
    )
    parser.add_argument(
        "--consensus-anchor-extra-position",
        choices=list(SUPPORTED_CONSENSUS_ANCHOR_POSITIONS),
        default=None,
        help=(
            "Weekly mode only: add (or, if already anchored, override) one "
            "position's Sleeper consensus anchor on top of the resolved set "
            "(the shipped WR+RB+TE+QB defaults or an explicit "
            "--consensus-anchor-src) — e.g. QB to opt in to the HOLD "
            "position, or RB with a different weight. See "
            ".planning/SLEEPER_ANCHOR_QB_RB_TE_GATE.md. Default: unset. "
            "Disabled entirely by --no-sleeper-anchor."
        ),
    )
    parser.add_argument(
        "--consensus-anchor-extra-mode",
        choices=["near_tie", "blend"],
        default="blend",
        help="--consensus-anchor-extra-position mechanism: blend (default) or near_tie.",
    )
    parser.add_argument(
        "--consensus-anchor-extra-weight",
        type=float,
        default=0.5,
        help="Blend weight for --consensus-anchor-extra-mode blend (default 0.5; ignored for near_tie).",
    )
    parser.add_argument(
        "--wind-adjust",
        action="store_true",
        default=False,
        help=(
            "Weekly mode only: multiplicative shrink to QB/WR/TE projections "
            "in games with wind_speed_mph >= 15 (src/weather_features.py, "
            "committed Bronze weather or an Open-Meteo forecast fallback for "
            "current-season weeks not yet archived; fail-open — no forecast "
            "data means no adjustment). Narrow lever from "
            ".planning/WEATHER_DATA_2026_08_16.md — OPT-IN and NOT "
            "recommended: the pre-registered gate is a HOLD (fit direction "
            "found on 2022-2023 doesn't replicate on sealed 2025; see "
            ".planning/WIND_LEVER_2026_08_16.md)."
        ),
    )
    parser.add_argument(
        "--wind-adjust-shrink",
        type=float,
        default=0.0539,
        help="Multiplicative shrink for high-wind QB/WR/TE rows (default 0.0539, fit on 2022-2023).",
    )
    parser.add_argument(
        "--use-events",
        action="store_true",
        default=False,
        help=(
            "Apply structured event adjustments (questionable/returning/"
            "traded/usage_boost/weather_risk/etc.) after injury adjustments. "
            "Per Phase 61 D-03: each flag maps to a deterministic bounded "
            "multiplier (NOT a continuous sentiment_multiplier). Requires "
            "data/gold/sentiment/ output. Default: False — opt-in behind the "
            "Phase 61-03 backtest SHIP gate."
        ),
    )
    parser.add_argument(
        "--shadow-tag",
        default=None,
        help=(
            "Write a SHADOW weekly board to data/gold/projections_shadow/<tag>/"
            "season=YYYY/week=W/ instead of the prod serving path, and never "
            "upload it to S3. Used by the weekly cron to run opt-in levers "
            "(e.g. --early-season-prior) alongside production without "
            "publishing them. Weekly mode only."
        ),
    )
    args = parser.parse_args()
    unconfirmed_ids = []  # filled by the weekly injury step

    if not args.preseason and not args.week:
        parser.error(
            "Specify --week N for weekly projections or --preseason for draft projections"
        )
    if args.shadow_tag is not None:
        if args.preseason:
            parser.error("--shadow-tag is weekly-mode only")
        if not _SHADOW_TAG_RE.match(args.shadow_tag):
            parser.error(
                f"--shadow-tag {args.shadow_tag!r} must be lowercase letters, "
                "digits and underscores"
            )

    creds = {
        "access_key": os.getenv("AWS_ACCESS_KEY_ID"),
        "secret_key": os.getenv("AWS_SECRET_ACCESS_KEY"),
        "region": os.getenv("AWS_REGION", "us-east-2"),
    }
    silver_bucket = os.getenv("S3_BUCKET_SILVER", config.S3_BUCKET_SILVER)
    gold_bucket = os.getenv("S3_BUCKET_GOLD", config.S3_BUCKET_GOLD)
    has_aws = all(creds.values())

    fetcher = NFLDataFetcher()
    # UTC: readers (board_selection.filename_timestamp) take the stamp as UTC
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    print(f"\nNFL Fantasy Football Projection Generator")
    print(f"Season: {args.season} | Scoring: {args.scoring.upper()}")
    if args.preseason:
        print("Mode: Pre-Season Draft Projections")
        if args.ml:
            print(
                "Note: --ml is a no-op in preseason mode (all positions use heuristic)"
            )
        if args.props_blend:
            print(
                "Note: --props-blend has no effect in --preseason mode "
                "(weekly game props only; use --season-props-blend here)"
            )
        if args.early_season_prior:
            print(
                "Note: --early-season-prior has no effect in --preseason mode "
                "(it only applies to weekly weeks 3-6)"
            )
        if args.adp_prior:
            print(
                "Note: --adp-prior has no effect in --preseason mode "
                "(it only applies to weekly weeks 1-6)"
            )
        if args.qb_starter_floor:
            print(
                "Note: --qb-starter-floor has no effect in --preseason mode "
                "(it needs a weekly depth chart)"
            )
        if args.rb_tail_calibration:
            print(
                "Note: --rb-tail-calibration has no effect in --preseason mode "
                "(it needs weekly snap-count history)"
            )
        if args.wr_tiebreak:
            print(
                "Note: --wr-tiebreak has no effect in --preseason mode "
                "(it needs weekly trailing target-share history)"
            )
        if args.ecr_anchor:
            print(
                "Note: --ecr-anchor has no effect in --preseason mode "
                "(it needs a weekly ECR snapshot)"
            )
        if args.consensus_anchor_src:
            print(
                "Note: --consensus-anchor-src has no effect in --preseason "
                "mode (it needs a weekly Sleeper snapshot)"
            )
        if args.no_sleeper_anchor:
            print(
                "Note: --no-sleeper-anchor has no effect in --preseason mode "
                "(the Sleeper consensus anchor only applies to weekly "
                "projections)"
            )
        if args.consensus_anchor_extra_position:
            print(
                "Note: --consensus-anchor-extra-position has no effect in "
                "--preseason mode (it needs a weekly Sleeper snapshot)"
            )
    else:
        print(f"Mode: Weekly Projections (Week {args.week})")
        if args.no_consensus_anchor:
            print(
                "Note: --no-consensus-anchor has no effect in --week mode "
                "(the consensus anchor only applies to preseason projections)"
            )
        if args.season_props_blend:
            print(
                "Note: --season-props-blend has no effect in --week mode "
                "(season futures only apply to preseason projections)"
            )
        # --- Sleeper consensus anchor default resolution ---
        # SHIPPED DEFAULT-ON for WR (2026-08-22) + RB/TE (2026-09-23), each
        # blend w=0.5 (user-approved; QB stays off — HOLD). --no-sleeper-
        # anchor opts out of the whole family; an explicit
        # --consensus-anchor-src replaces the shipped set with one
        # position/mode/weight; --consensus-anchor-extra-position adds or
        # overrides one position on top. Precedence lives in
        # sleeper_consensus_anchor.resolve_sleeper_anchor_configs() so
        # generate_projections.py and backtest_projections.py can't drift.
        sleeper_anchor_configs = resolve_sleeper_anchor_configs(
            args.consensus_anchor_src,
            args.consensus_anchor_position,
            args.consensus_anchor_mode,
            args.consensus_anchor_weight,
            args.no_sleeper_anchor,
            extra_position=args.consensus_anchor_extra_position,
            extra_mode=args.consensus_anchor_extra_mode,
            extra_weight=args.consensus_anchor_extra_weight,
        )
        if not sleeper_anchor_configs:
            print("Sleeper consensus anchor: OFF (--no-sleeper-anchor)")
        else:
            origin = (
                "explicit override"
                if args.consensus_anchor_src is not None
                else "shipped default"
            )
            desc = ", ".join(
                f"{c['position']} {c['mode']} w={c['weight']}"
                for c in sleeper_anchor_configs
            )
            print(f"Sleeper consensus anchor: ON ({origin} — {desc})")
    print("=" * 60)

    # -----------------------------------------------------------------------
    # Pre-season mode: use seasonal aggregates
    # -----------------------------------------------------------------------
    if args.preseason:
        print("\nFetching historical seasonal data...")
        # Use the two most-recent completed seasons as training data.
        # season-1 (e.g. 2025 when targeting 2026) is REQUIRED: it is the
        # only source of truth for players who debuted last year (2025
        # rookies are 2026 sophomores). A missing season-1 means every
        # first-year player silently falls through to the crude unknown-role
        # fallback, which is worse than a loud failure.
        # season-2 (e.g. 2024) is a soft supplement — warn but continue if
        # it cannot be loaded.
        #
        # NFLDataAdapter.fetch_seasonal_data() is used instead of the legacy
        # NFLDataFetcher.fetch_player_seasonal() because the latter calls
        # nfl.import_seasonal_data() which returns HTTP 404 for seasons >=
        # STATS_PLAYER_MIN_SEASON (2025). The adapter routes those seasons
        # through the nflverse stats_player release tag which does have 2025.
        # It also returns position/player_name/recent_team directly, so the
        # roster-enrichment step below is skipped for adapter-sourced rows.
        from nfl_data_adapter import NFLDataAdapter  # noqa: E402

        adapter = NFLDataAdapter()

        most_recent_season = args.season - 1  # e.g. 2025 — REQUIRED
        prior_season = args.season - 2  # e.g. 2024 — best-effort

        # Hoisted out of the conditional below: line 273 references this in a
        # list comprehension unconditionally, so a 2026 run (where the if-block
        # is skipped because 2025 IS in available_seasons) would NameError on
        # any caller that hasn't already loaded `config` transitively.
        from config import STATS_PLAYER_MIN_SEASON

        # Validate season-1 before attempting the fetch.
        if most_recent_season not in fetcher.available_seasons:
            # fetcher.available_seasons uses the legacy nfl-data-py range; the
            # adapter extends coverage via stats_player. Allow it if the adapter
            # can handle it (season >= STATS_PLAYER_MIN_SEASON).
            if most_recent_season < STATS_PLAYER_MIN_SEASON:
                print(
                    f"ERROR: required season {most_recent_season} is not in "
                    f"available_seasons and predates stats_player coverage "
                    f"({STATS_PLAYER_MIN_SEASON}+). Cannot build projections."
                )
                return 1

        past_seasons = [
            s
            for s in [prior_season, most_recent_season]
            if s in fetcher.available_seasons or s >= STATS_PLAYER_MIN_SEASON
        ]

        seasonal_df = adapter.fetch_seasonal_data(past_seasons)

        if seasonal_df.empty:
            print("ERROR: no seasonal data could be fetched")
            return 1

        # Hard failure if season-1 produced no rows — silently continuing on
        # stale data (season-2 only) would degrade all 2025 rookies to the
        # crude unknown-role fallback without any visible warning.
        # Also guard against an upstream schema change that drops the `season`
        # column entirely, which would otherwise raise KeyError instead of
        # producing a clean diagnostic.
        if "season" not in seasonal_df.columns:
            print(
                "ERROR: NFLDataAdapter output is missing the 'season' column. "
                "Cannot identify season-1 rows — aborting. Likely an upstream "
                "schema change in the nflverse stats_player release."
            )
            return 1
        season1_rows = seasonal_df[seasonal_df["season"] == most_recent_season]
        if season1_rows.empty:
            print(
                f"ERROR: NFLDataAdapter returned 0 rows for required season "
                f"{most_recent_season}. Cannot build reliable projections on "
                f"season-2 data alone — aborting. Check network access or "
                f"nflverse stats_player release availability."
            )
            return 1

        seasons_loaded = sorted(seasonal_df["season"].unique().tolist())
        if prior_season not in seasons_loaded:
            print(
                f"  WARNING: optional season {prior_season} could not be loaded "
                f"— projections will use {most_recent_season} data only."
            )

        print(
            f"  Loaded {len(seasonal_df):,} rows via NFLDataAdapter "
            f"(seasons: {seasons_loaded})"
        )

        # The adapter's `player_name` is the abbreviated nflverse form
        # ("C.Ward"); production output and the web UI expect full names
        # ("Cam Ward"). Prefer `player_display_name` wherever it is present,
        # falling back to the abbreviated name only when display is missing.
        if "player_display_name" in seasonal_df.columns:
            seasonal_df["player_name"] = seasonal_df["player_display_name"].where(
                seasonal_df["player_display_name"].notna(),
                seasonal_df.get("player_name"),
            )

        # NFLDataAdapter.fetch_seasonal_data() already includes position,
        # player_name, recent_team, and season — no roster-join enrichment
        # needed. The needs_enrich guard below is retained as a safety net for
        # any edge case where those columns are somehow absent.
        needs_enrich = (
            "position" not in seasonal_df.columns
            or "player_name" not in seasonal_df.columns
            or "recent_team" not in seasonal_df.columns
        )
        if needs_enrich:
            from nfl_data_adapter import NFLDataAdapter  # noqa: E402

            roster_seasons = past_seasons
            try:
                rosters = NFLDataAdapter().fetch_rosters(roster_seasons)
                if rosters.empty:
                    raise ValueError(
                        f"no roster data returned for seasons {roster_seasons}"
                    )
                # Take the most-recent roster entry per player_id for stable values
                roster_latest = rosters.sort_values("season").drop_duplicates(
                    subset=["player_id"], keep="last"
                )
                roster_lookup = roster_latest.set_index("player_id")[
                    ["position", "player_name", "team"]
                ]
                if "position" not in seasonal_df.columns:
                    seasonal_df["position"] = seasonal_df["player_id"].map(
                        roster_lookup["position"]
                    )
                if "player_name" not in seasonal_df.columns:
                    seasonal_df["player_name"] = seasonal_df["player_id"].map(
                        roster_lookup["player_name"]
                    )
                if "recent_team" not in seasonal_df.columns:
                    seasonal_df["recent_team"] = seasonal_df["player_id"].map(
                        roster_lookup["team"]
                    )
                matched = seasonal_df["position"].notna().sum()
                print(
                    f"  Joined position/name/team from rosters — "
                    f"{matched} of {len(seasonal_df)} rows matched"
                )
            except Exception as e:
                print(f"  WARNING: could not fetch roster data: {e}")

        # Override stale `recent_team` from nflverse seasonal rosters with the
        # latest Sleeper rosters_live snapshot. nflverse's seasonal data lags
        # real-world roster updates by weeks during the offseason — Malik
        # Willis's GB→MIA move is a recent example where seasonal still says
        # GB but Sleeper has him on MIA. Without this override the lineup
        # page either shows "--" (depth-chart mismatch guard) or carries his
        # GB-backup point total under his MIA-starter slot.
        try:
            live_roster = _read_local_parquet(
                BRONZE_DIR, "players/rosters_live/season=*/*.parquet"
            )
        except Exception as e:  # pragma: no cover — defensive
            live_roster = pd.DataFrame()
            print(f"  WARNING: could not read rosters_live: {e}")

        from utils import apply_sleeper_team_overrides

        seasonal_df = apply_sleeper_team_overrides(
            seasonal_df,
            live_roster,
            team_col="recent_team",
            name_col="player_name",
            logger=logging.getLogger(__name__),
        )

        print(f"Loaded {len(seasonal_df):,} seasonal player rows")

        # Load historical dimension table for draft capital boost
        historical_df = _read_local_parquet(SILVER_DIR, "players/historical/*.parquet")
        if not historical_df.empty:
            print(
                f"Loaded {len(historical_df):,} historical player profiles for draft capital boost"
            )

        # Load latest roster bronze + recent weekly bronze to drive the
        # low-sample / silent-drop fix (rookies and journeymen with thin NFL
        # samples that the seasonal aggregation drops).
        roster_df = _read_local_parquet(
            BRONZE_DIR, "players/rosters/season=*/*.parquet"
        )
        if not roster_df.empty:
            # Keep only the latest snapshot (latest season).
            latest_season = roster_df["season"].max()
            roster_df = roster_df[roster_df["season"] == latest_season].copy()
            print(
                f"Loaded {len(roster_df):,} roster rows (season={latest_season}) for low-sample fix"
            )

        # Supplement the nfl-data-py roster with Sleeper rookie data.
        # nfl-data-py's seasonal rosters lag several weeks after the NFL draft
        # before newly-signed draftees appear.  Sleeper updates within hours of
        # signings and always has the full incoming draft class.
        # We only do this for the target season to avoid adding historical noise.
        if args.season >= 2026:
            try:
                from sleeper_rookie_roster import build_sleeper_rookie_supplement

                # Load draft_picks bronze for the target season to get gsis_ids
                # (short format matching depth_charts) and overall pick numbers.
                draft_picks_df = _read_local_parquet(
                    BRONZE_DIR, f"draft_picks/season={args.season}/*.parquet"
                )
                if draft_picks_df.empty:
                    # Fall back to any available draft_picks vintage.
                    draft_picks_df = _read_local_parquet(
                        BRONZE_DIR, "draft_picks/season=*/*.parquet"
                    )
                    if not draft_picks_df.empty:
                        draft_picks_df = draft_picks_df[
                            draft_picks_df["season"] == args.season
                        ].copy()

                existing_ids = set(
                    roster_df["player_id"].dropna().astype(str)
                    if not roster_df.empty
                    else []
                )
                # Name+position keys guard against duplicates once
                # nfl-data-py ingests the draft class under canonical
                # 00-0XXXXXX ids (disjoint from the supplement's short ids).
                existing_names: set = set()
                if not roster_df.empty and {"player_name", "position"}.issubset(
                    roster_df.columns
                ):
                    existing_names = set(
                        roster_df["player_name"].astype(str).str.lower().str.strip()
                        + "|"
                        + roster_df["position"].astype(str)
                    )
                sleeper_supplement = build_sleeper_rookie_supplement(
                    target_season=args.season,
                    existing_player_ids=existing_ids,
                    draft_picks_df=draft_picks_df if not draft_picks_df.empty else None,
                    existing_player_names=existing_names,
                )
                if not sleeper_supplement.empty:
                    if roster_df.empty:
                        roster_df = sleeper_supplement
                    else:
                        roster_df = pd.concat(
                            [roster_df, sleeper_supplement],
                            ignore_index=True,
                            sort=False,
                        )
                    print(
                        f"  + Sleeper rookie supplement: added {len(sleeper_supplement)} "
                        f"2026 draftees missing from nfl-data-py roster"
                    )
            except Exception as exc:
                print(f"  WARNING: Sleeper rookie supplement failed: {exc}")

        weekly_df = _read_local_parquet(
            BRONZE_DIR, "player_weekly/season=*/week=*/*.parquet"
        )
        if weekly_df.empty:
            # v1.x → v2.x bronze path move
            weekly_df = _read_local_parquet(
                BRONZE_DIR, "players/weekly/season=*/*.parquet"
            )
        if not weekly_df.empty:
            print(
                f"Loaded {len(weekly_df):,} weekly stat rows for rookie per-game rates"
            )

        depth_charts_df = _read_local_parquet(
            BRONZE_DIR, "depth_charts/season=*/*.parquet"
        )
        if not depth_charts_df.empty:
            print(
                f"Loaded {len(depth_charts_df):,} depth chart rows "
                f"(latest dt: {depth_charts_df['dt'].max()}) for canonical role assignment"
            )

        external_rankings_dir = (
            None
            if args.no_consensus_anchor
            else Path(PROJECT_ROOT) / "data" / "external"
        )
        if external_rankings_dir is not None:
            print(
                "Consensus anchor: ON (external rankings from "
                f"{external_rankings_dir})"
            )

        vacated_features_df = None
        if args.vacated_opportunity:
            from graph_vacated_opportunity import build_vacated_opportunity_data

            vacated_features_df = build_vacated_opportunity_data(args.season)
            if vacated_features_df.empty:
                print(
                    "Vacated opportunity: no features available for "
                    f"{args.season} — skipping"
                )
                vacated_features_df = None
            else:
                print(
                    f"Vacated opportunity: ON ({len(vacated_features_df):,} "
                    f"player features for {args.season})"
                )

        print("Running pre-season projection model...")
        projections = generate_preseason_projections(
            seasonal_df,
            scoring_format=args.scoring,
            target_season=args.season,
            historical_df=historical_df if not historical_df.empty else None,
            roster_df=roster_df if not roster_df.empty else None,
            weekly_df=weekly_df if not weekly_df.empty else None,
            depth_charts_df=depth_charts_df if not depth_charts_df.empty else None,
            external_rankings_dir=external_rankings_dir,
            vacated_features_df=vacated_features_df,
        )
        # --- Season prop-implied blend (opt-in via --season-props-blend) ---
        # Season futures lines (DraftKings) are the market's full-season
        # per-player consensus, priced on the same season-total scale as
        # projected_season_points — availability risk included, which our
        # 17-game scaling deliberately ignores. Applied AFTER the consensus
        # anchor so the market line, not the ranking consensus, gets the
        # last word on covered players. Lambdas are PROVISIONAL (no season-
        # line archive to backtest); see src/season_prop_implied.py.
        if args.season_props_blend and not projections.empty:
            import glob as _glob

            from season_prop_implied import (  # noqa: E402
                apply_season_props_blend,
                compute_season_prop_implied_points,
            )

            season_props_files = sorted(
                _glob.glob(
                    os.path.join(
                        PROJECT_ROOT,
                        "data",
                        "bronze",
                        "dk",
                        "season_props",
                        f"season={args.season}",
                        "season_props_*.parquet",
                    )
                )
            )
            if not season_props_files:
                print(
                    "WARN: --season-props-blend requested but no season "
                    f"props snapshots exist for season {args.season}; run "
                    "scripts/bronze_season_props_ingestion.py first. "
                    "Skipping blend."
                )
            else:
                season_props_df = pd.read_parquet(season_props_files[-1])
                season_implied = compute_season_prop_implied_points(
                    season_props_df, scoring_format=args.scoring
                )
                before_total = float(projections["projected_season_points"].sum())
                projections = apply_season_props_blend(projections, season_implied)
                after_total = float(projections["projected_season_points"].sum())
                projections = projections.sort_values(
                    "projected_season_points", ascending=False, kind="mergesort"
                ).reset_index(drop=True)
                print(
                    f"Season props blend: {len(season_implied)} players with "
                    "implied season points from "
                    f"{os.path.basename(season_props_files[-1])}; total "
                    f"projected season points {before_total:.1f} -> "
                    f"{after_total:.1f}"
                )

        # Scoring format MUST be encoded in the filename (mirrors the weekly
        # convention below: projections_{scoring}_{ts}.parquet). Without it,
        # every reader's "latest file in this directory" glob is scoring-blind
        # -- a --scoring ppr run silently becomes "latest" for half_ppr
        # consumers (2026-08-18 incident: WR mean drift-gate CRITICAL, live
        # site briefly served PPR points mislabeled half_ppr).
        s3_key = (
            f"projections/preseason/season={args.season}/"
            f"season_proj_{args.scoring}_{ts}.parquet"
        )
        local_name = f"preseason_{args.season}_{args.scoring}_{ts}.csv"

    # -----------------------------------------------------------------------
    # Weekly mode: use Silver-layer rolling stats
    # -----------------------------------------------------------------------
    else:
        print(f"\nFetching Silver-layer data for season {args.season}...")
        silver_df = pd.DataFrame()

        # Try local Silver first. The weekly transformation nests its output
        # under week=W/ (players/usage/season=Y/week=W/usage_*.parquet) while
        # season-scoped runs write directly under season=Y/ — try the exact
        # week partition first, then the season root. The season-only glob is
        # NOT recursive, which is how the first local-first GHA run (2026-07-02)
        # missed the Silver file written moments earlier in the same runner.
        for _pattern in (
            f"players/usage/season={args.season}/week={args.week}/*.parquet",
            f"players/usage/season={args.season}/*.parquet",
        ):
            silver_df = _read_local_parquet(SILVER_DIR, _pattern)
            if not silver_df.empty:
                break
        if not silver_df.empty:
            print(f"Loaded {len(silver_df):,} rows from local Silver layer")

        # Week 1 has no in-season history: the engine seeds each player's
        # rolling state from the PRIOR season's final regular-season row, so
        # load that season's (committed) Silver usage too. Stale teams on those
        # rows are overridden from the Sleeper rosters_live snapshot, the same
        # way the preseason path does, so offseason movers get the right
        # opponent / bye / Vegas total.
        if args.week <= 1:
            prior_df = _read_local_parquet(
                SILVER_DIR, f"players/usage/season={args.season - 1}/*.parquet"
            )
            if prior_df.empty:
                print(
                    f"WARN: no prior-season Silver usage for {args.season - 1}; "
                    "Week 1 will fall back to rookie baselines"
                )
            else:
                from utils import apply_sleeper_team_overrides

                live_roster = _read_local_parquet(
                    BRONZE_DIR, "players/rosters_live/season=*/*.parquet"
                )
                name_col = (
                    "player_display_name"
                    if "player_display_name" in prior_df.columns
                    else "player_name"
                )
                prior_df = apply_sleeper_team_overrides(
                    prior_df,
                    live_roster,
                    team_col="recent_team",
                    name_col=name_col,
                    position_col="position",
                    logger=logging.getLogger(__name__),
                )
                print(
                    f"Loaded {len(prior_df):,} prior-season ({args.season - 1}) Silver rows "
                    "to seed Week 1 rolling features"
                )
                silver_df = pd.concat([prior_df, silver_df], ignore_index=True)

        # Try S3 if local is empty
        if silver_df.empty and has_aws:
            try:
                s3 = _s3_client(creds)
                prefix = f"players/usage/season={args.season}/week={args.week}/"
                silver_df = download_latest_parquet(s3, silver_bucket, prefix)
                print(f"Loaded {len(silver_df):,} rows from Silver S3 layer")
            except Exception as e:
                print(f"WARN: Could not load from Silver S3: {e}")

        if silver_df.empty:
            print("Falling back to fetching weekly data directly from nfl-data-py...")
            try:
                silver_df = fetcher.fetch_player_weekly([args.season])
            except Exception as e:
                print(f"ERROR: {e}")
                return 1

        # Load schedules unconditionally — needed for the matchup factor's
        # upcoming-opponent derivation and bye detection (prior season
        # included so the trailing defensive window spans the boundary).
        sched_parts = []
        for s in (args.season - 1, args.season):
            part = _read_local_parquet(BRONZE_DIR, f"schedules/season={s}/*.parquet")
            if part.empty:
                try:
                    part = fetcher.fetch_schedules([s])
                except Exception as e:
                    print(f"WARN: Could not load schedules for {s}: {e}")
                    part = pd.DataFrame()
            if not part.empty:
                if "season" not in part.columns:
                    part["season"] = s
                sched_parts.append(part)
        schedules_df = (
            pd.concat(sched_parts, ignore_index=True) if sched_parts else pd.DataFrame()
        )

        # Build the defensive strength table for the matchup factor
        # (trailing fantasy points allowed vs position, properly lagged).
        from player_analytics import compute_defensive_strength

        weekly_parts = []
        for s in (args.season - 1, args.season):
            part = _read_local_parquet(
                BRONZE_DIR, f"players/weekly/season={s}/*.parquet"
            )
            if not part.empty:
                weekly_parts.append(part)
        strength_weekly = (
            pd.concat(weekly_parts, ignore_index=True) if weekly_parts else silver_df
        )
        opp_rankings = pd.DataFrame()
        try:
            opp_rankings = compute_defensive_strength(
                strength_weekly, schedules_df, scoring_format=args.scoring
            )
        except Exception as e:
            print(f"WARN: Could not compute defensive strength: {e}")
        if not opp_rankings.empty:
            print(f"Computed defensive strength table: {len(opp_rankings):,} rows")
        else:
            print("WARN: No defensive strength table; matchup factor neutral")

        # Load snap counts for the RB snap-collapse correction (week-
        # partitioned Bronze; prior season included so the trailing snap
        # window spans the season boundary). The engine lags internally —
        # week-t snaps never influence the week-t signal. Latest snapshot per
        # week partition only: every re-ingest rewrites all weeks, and
        # reading both snapshots duplicated player-weeks (2026-09-22).
        snap_parts = []
        for s in (args.season - 1, args.season):
            snap_pattern = os.path.join(
                BRONZE_DIR, f"players/snaps/season={s}/week=*/*.parquet"
            )
            snap_files = latest_parquet_per_dir(snap_pattern)
            if snap_files:
                snap_parts.append(
                    pd.concat(
                        [pd.read_parquet(f) for f in snap_files],
                        ignore_index=True,
                    )
                )
        snap_counts_df = (
            pd.concat(snap_parts, ignore_index=True) if snap_parts else pd.DataFrame()
        )
        if not snap_counts_df.empty:
            for _c in ("week", "season"):
                if _c in snap_counts_df.columns:
                    snap_counts_df[_c] = pd.to_numeric(
                        snap_counts_df[_c], errors="coerce"
                    )
            if "offense_pct" in snap_counts_df.columns:
                snap_counts_df["offense_pct"] = pd.to_numeric(
                    snap_counts_df["offense_pct"], errors="coerce"
                ).fillna(0.0)
            print(f"Loaded {len(snap_counts_df):,} snap-count rows (RB snap-collapse)")
        else:
            print("WARN: No snap counts found — RB snap-collapse will be skipped")

        # Load route participation for the WR route-slope collapse correction
        # (Silver graph_features, latest file per season).  The slope values
        # are already lagged by compute_route_participation — no extra slicing
        # needed here; the engine selects (season, week) internally.
        route_parts = []
        for s in (args.season,):
            route_pattern = os.path.join(
                PROJECT_ROOT,
                "data",
                "silver",
                "graph_features",
                f"season={s}",
                "graph_route_participation_*.parquet",
            )
            route_files = sorted(globmod.glob(route_pattern))
            if route_files:
                route_parts.append(pd.read_parquet(route_files[-1]))
        route_df = (
            pd.concat(route_parts, ignore_index=True) if route_parts else pd.DataFrame()
        )
        if not route_df.empty:
            print(
                f"Loaded {len(route_df):,} route-participation rows "
                f"(WR route-slope collapse)"
            )
        else:
            print(
                "WARN: No route participation data found — "
                "WR route-slope collapse will be skipped"
            )

        # Current-season slice for bye detection / implied totals — the
        # two-season frame above is only for the trailing strength window.
        season_sched = (
            schedules_df[schedules_df["season"] == args.season]
            if "season" in schedules_df.columns
            else schedules_df
        )

        # Implied totals (needed for --constrain)
        implied_totals = None
        if args.constrain:
            if not season_sched.empty:
                implied_totals = _load_implied_totals(season_sched, args.week)
                if implied_totals:
                    print(
                        f"Loaded implied totals for {len(implied_totals)} teams (Week {args.week})"
                    )
                else:
                    print(
                        "WARN: No implied totals available; constraints will be skipped"
                    )

        # Depth chart for the rookie fallback tier (starter/backup/unknown) and
        # Week-1 rookie rows. The committed Bronze file holds every daily
        # snapshot; keep those taken before the week's first game day so a
        # regenerated past week never sees a later depth chart.
        weekly_depth_df = _read_local_parquet(
            BRONZE_DIR, f"depth_charts/season={args.season}/*.parquet"
        )
        if not weekly_depth_df.empty and "dt" in weekly_depth_df.columns:
            game_days = (
                pd.to_datetime(
                    season_sched.loc[season_sched["week"] == args.week, "gameday"],
                    errors="coerce",
                )
                if "gameday" in season_sched.columns
                else pd.Series(dtype="datetime64[ns]")
            )
            if game_days.notna().any():
                snap_dt = pd.to_datetime(
                    weekly_depth_df["dt"], utc=True, errors="coerce"
                ).dt.tz_localize(None)
                weekly_depth_df = weekly_depth_df[snap_dt < game_days.min()]
        if weekly_depth_df.empty:
            print("WARN: No depth chart — rookies keep the usage-based tier")
        else:
            print(
                f"Loaded depth chart snapshot {weekly_depth_df.get('dt', pd.Series(['n/a'])).max()} "
                "for rookie starter/backup tiers"
            )

        print(f"Running weekly projection model (Week {args.week})...")
        if args.ml:
            from ml_projection_router import generate_ml_projections
            from residual_coverage import MIN_RATIO as RESIDUAL_COVERAGE_MIN_RATIO

            # Build full assembled feature vector for SHIP positions (QB/RB).
            # SHIP models expect 80+ columns including QBR features that are
            # absent from silver_df but present in the assembled feature vector.
            # assemble_player_features() joins Silver advanced data (which
            # contains qbr_* columns from Bronze QBR) on player_id/season/week.
            feature_df = None
            try:
                import sys
                import os as _os

                _src = _os.path.join(
                    _os.path.dirname(_os.path.dirname(__file__)), "src"
                )
                if _src not in sys.path:
                    sys.path.insert(0, _src)
                from player_feature_engineering import assemble_player_features

                feature_df = assemble_player_features(season=args.season)
                if feature_df.empty:
                    print(
                        "WARN: assemble_player_features returned empty; SHIP path will use silver_df"
                    )
                    # An EMPTY frame is not None: the router would index
                    # feat_source["season"] on it and KeyError (2026 Week 1,
                    # first live-season --ml run). Hand it None so it really
                    # does fall back to silver_df as the message promises.
                    feature_df = None
                else:
                    qbr_cols = [c for c in feature_df.columns if c.startswith("qbr_")]
                    print(
                        f"Assembled feature vector: {len(feature_df):,} rows, "
                        f"{len(feature_df.columns)} cols ({len(qbr_cols)} qbr_* cols)"
                    )
            except Exception as e:
                print(
                    f"WARN: Could not assemble feature vector: {e}; SHIP path will use silver_df"
                )

            projections = generate_ml_projections(
                silver_df,
                opp_rankings,
                season=args.season,
                week=args.week,
                scoring_format=args.scoring,
                schedules_df=season_sched if not season_sched.empty else None,
                implied_totals=implied_totals,
                apply_constraints=args.constrain,
                feature_df=feature_df,
                # Same data the heuristic branch passes — keeps the router's
                # internal heuristic baselines identical to the plain path.
                weekly_df=strength_weekly if not strength_weekly.empty else None,
                snap_counts_df=(snap_counts_df if not snap_counts_df.empty else None),
                route_df=route_df if not route_df.empty else None,
                depth_charts_df=weekly_depth_df if not weekly_depth_df.empty else None,
                fresh_rolling=not args.no_fresh_rolling,
                include_bye_returns=not args.no_bye_returns,
                coverage_min_ratio=(
                    None if args.no_coverage_guard else RESIDUAL_COVERAGE_MIN_RATIO
                ),
            )
        else:
            projections = generate_weekly_projections(
                silver_df,
                opp_rankings,
                season=args.season,
                week=args.week,
                scoring_format=args.scoring,
                schedules_df=season_sched if not season_sched.empty else None,
                implied_totals=implied_totals,
                apply_constraints=args.constrain,
                # Pass the Bronze weekly data so the veteran prior blend can
                # compute per-player prior-season rates (USE_VETERAN_PRIOR_BLEND).
                # strength_weekly was already loaded above for the defensive
                # strength table and covers season-1 and season.
                weekly_df=strength_weekly if not strength_weekly.empty else None,
                snap_counts_df=(snap_counts_df if not snap_counts_df.empty else None),
                route_df=route_df if not route_df.empty else None,
                depth_charts_df=weekly_depth_df if not weekly_depth_df.empty else None,
                fresh_rolling=not args.no_fresh_rolling,
                include_bye_returns=not args.no_bye_returns,
            )

        # Week 1 is projected from each player's final prior-season row, which
        # says nothing about his role now (2026: Fields 18.1 as KC's QB2, a
        # retired Rivers 13.8). Gate it on the current depth chart: only the
        # QB1 keeps a seeded starter QB projection, deeper players get the
        # backup role scale, players on no depth chart are zeroed.
        if args.week <= 1 and not projections.empty:
            from seed_depth_gate import apply_week1_seed_depth_gate

            gate_dc = _read_local_parquet(
                BRONZE_DIR, f"depth_charts/season={args.season}/*.parquet"
            )
            projections = apply_week1_seed_depth_gate(
                projections,
                gate_dc,
                week=args.week,
                as_of=(
                    pd.Timestamp(args.depth_chart_as_of)
                    if args.depth_chart_as_of
                    else None
                ),
            )
            gated = projections["seed_depth_gate"].value_counts().to_dict()
            print(
                f"Week-1 seed depth gate: {gated.get('off_depth_chart', 0)} zeroed "
                f"(on no depth chart), {gated.get('backup_depth', 0)} scaled to "
                "backup level (deeper than QB1/RB2/WR3/TE2)"
                if gated
                else "WARN: Week-1 seed depth gate changed nothing (no usable "
                f"depth chart for {args.season}?) — seeded backups keep starter "
                "projections"
            )

        # Load injury data and apply adjustments
        injuries_df = _read_local_parquet(
            BRONZE_DIR, f"players/injuries/season={args.season}/*.parquet"
        )
        if not injuries_df.empty:
            print(f"Loaded {len(injuries_df):,} injury rows from local Bronze")
        if injuries_df.empty and has_aws:
            try:
                inj_prefix = f"players/injuries/season={args.season}/week={args.week}/"
                injuries_df = download_latest_parquet(
                    s3, config.S3_BUCKET_BRONZE, inj_prefix
                )
                print(f"Loaded {len(injuries_df):,} injury report rows from S3")
            except Exception as e:
                print(f"WARN: Could not load injury data: {e}")
        if injuries_df.empty:
            try:
                injuries_df = fetcher.fetch_injuries([args.season], week=args.week)
                print(f"Fetched {len(injuries_df):,} injury rows from nfl-data-py")
            except Exception as e:
                print(f"WARN: Could not fetch injuries: {e}")
        if not injuries_df.empty and not projections.empty:
            # Filter to the target week — the season-level Bronze file holds
            # every week's report, and apply_injury_adjustments keeps the
            # LAST row per player, which is row-order dependent across
            # weeks. Without this filter a player Out in an earlier week
            # could be zeroed for the projected week.
            if "week" in injuries_df.columns:
                week_inj = injuries_df[
                    pd.to_numeric(injuries_df["week"], errors="coerce") == args.week
                ]
                # No rows for the target week: do NOT fall back to the
                # full-season file, whose keep-last semantics would apply
                # STALE statuses (a player Out in week 5 must not be zeroed
                # for week 7). Use Sleeper's live designations instead —
                # treating the gap as "everyone Active" is what let a player
                # out since week 4 project as a full starter.
                # The official report is authoritative but SLOW; merge it
                # over the live designations rather than replacing them.
                injuries_df, n_official, n_live = merge_injury_sources(
                    week_inj, live_injury_report()
                )
                print(
                    f"Injury sources: {n_official:,} official week-{args.week} "
                    f"verdicts + {n_live:,} live Sleeper designations"
                )
                # Before Friday's report the only Out tags are Sleeper's, and
                # Sleeper's tag is the LAST game's ruling. A tag on a player
                # the week's consensus still projects (>= 5) is released here
                # and priced at a play-probability multiplier on the FINISHED
                # board instead of a zero (38% of such players played; see
                # projection_engine.UNCONFIRMED_OUT_*). Roster designations,
                # official verdicts and players the consensus has written off
                # stay zero.
                consensus_wk = pd.concat(
                    [
                        _load_sleeper_week(args.season, args.week, pos)
                        for pos in SUPPORTED_CONSENSUS_ANCHOR_POSITIONS
                    ],
                    ignore_index=True,
                )
                injuries_df, unconfirmed_ids = soften_unconfirmed_outs(
                    injuries_df, consensus_wk, n_official
                )
            projections = apply_injury_adjustments(projections, injuries_df)
            injured = (projections["injury_multiplier"] < 1.0).sum()
            print(f"Injury adjustments applied: {injured} players affected")

        # --- Early-season prior blend (opt-in via --early-season-prior) ---
        # Lever #1 from .planning/CONSENSUS_ERROR_DECOMPOSITION.md: weeks 3-6
        # lose ~0.3-0.46 MAE to Sleeper/ESPN because rolling features have
        # only 1-3 current-season games this early. Blends toward the
        # player's prior-season per-game score on a decaying schedule
        # (weeks 3-6 only; no-op elsewhere). Applied after injury
        # adjustments (mirrors --props-blend ordering) but before
        # market-based blends, since this is a rolling-average correction,
        # not a news/market signal.
        if args.early_season_prior and not projections.empty:
            from early_season_prior import (  # noqa: E402
                apply_early_season_prior,
                compute_prior_season_ppg,
            )

            prior_season = args.season - 1
            prior_weekly_df = _read_local_parquet(
                BRONZE_DIR, f"players/weekly/season={prior_season}/*.parquet"
            )
            if prior_weekly_df.empty:
                print(
                    f"WARN: --early-season-prior requested but no prior-season "
                    f"({prior_season}) weekly data found; skipping"
                )
            else:
                prior_ppg_df = compute_prior_season_ppg(
                    prior_weekly_df, scoring_format=args.scoring
                )
                before_total = float(projections["projected_points"].sum())
                projections = apply_early_season_prior(
                    projections,
                    prior_ppg_df,
                    week=args.week,
                    scale=args.early_season_prior_weight,
                )
                after_total = float(projections["projected_points"].sum())
                adjusted = int(projections["prior_season_ppg"].notna().sum())
                print(
                    f"Early-season prior blend: {adjusted} players with a "
                    f"prior-season baseline ({prior_season}); total projected "
                    f"points {before_total:.1f} -> {after_total:.1f}"
                )

        # --- ADP prior blend (opt-in via --adp-prior) ---
        # Draft-time-ADP hypothesis (.planning/ADP_EARLY_SEASON_GATE.md):
        # crowd-consensus ADP prices in role changes (rookies, team changes,
        # promoted starters) faster than trailing-usage features, which are
        # thin/absent in weeks 1-6. Blends toward a per-position log(ADP)->
        # PPG mapping fit walk-forward on prior seasons only. Applied after
        # the early-season prior blend (same ordering family — a
        # role/usage correction, not a news/market signal).
        if args.adp_prior and not projections.empty:
            from adp_prior import (  # noqa: E402
                apply_adp_prior,
                build_name_id_crosswalk,
                compute_adp_implied_ppg,
                fit_adp_ppg_mapping,
                load_adp_snapshot,
            )

            adp_history_dir = os.path.join(PROJECT_ROOT, "data", "adp", "history")
            training_seasons = [
                y
                for y in range(2021, args.season)
                if os.path.exists(
                    os.path.join(adp_history_dir, f"adp_ffc_{args.scoring}_{y}.csv")
                )
            ]
            if not training_seasons:
                print(
                    "WARN: --adp-prior requested but no ADP-history training "
                    f"seasons found before {args.season}; skipping"
                )
            else:
                train_weekly_parts = [
                    _read_local_parquet(
                        BRONZE_DIR, f"players/weekly/season={y}/*.parquet"
                    )
                    for y in training_seasons
                ]
                train_weekly_parts = [d for d in train_weekly_parts if not d.empty]
                train_weekly_df = (
                    pd.concat(train_weekly_parts, ignore_index=True)
                    if train_weekly_parts
                    else pd.DataFrame()
                )
                # Name->player_id crosswalk from Bronze players/rosters (full
                # names + player_id, covers pre-debut rookies) — NOT
                # players/weekly, whose player_name is abbreviated (e.g.
                # "T.Brady"). Pool rosters for training seasons + the
                # current season (identity resolution, not outcome data —
                # not a leakage risk).
                roster_parts = [
                    _read_local_parquet(
                        BRONZE_DIR, f"players/rosters/season={y}/*.parquet"
                    )
                    for y in training_seasons + [args.season]
                ]
                roster_parts = [d for d in roster_parts if not d.empty]
                rosters_df = (
                    pd.concat(roster_parts, ignore_index=True)
                    if roster_parts
                    else pd.DataFrame()
                )
                crosswalk = build_name_id_crosswalk(rosters_df)
                mapping = fit_adp_ppg_mapping(
                    training_seasons,
                    train_weekly_df,
                    crosswalk,
                    scoring_format=args.scoring,
                )
                adp_current = load_adp_snapshot(
                    args.season, scoring_format=args.scoring, adp_dir=adp_history_dir
                )
                if not mapping or adp_current.empty or crosswalk.empty:
                    print(
                        "WARN: --adp-prior requested but no fitted mapping, "
                        f"no current-season ({args.season}) ADP snapshot, or "
                        "no roster crosswalk available; skipping"
                    )
                else:
                    implied_df = compute_adp_implied_ppg(
                        adp_current, mapping, crosswalk
                    )
                    before_total = float(projections["projected_points"].sum())
                    projections = apply_adp_prior(
                        projections,
                        implied_df,
                        week=args.week,
                        scale=args.adp_prior_weight,
                    )
                    after_total = float(projections["projected_points"].sum())
                    adjusted = int(projections["adp_implied_ppg"].notna().sum())
                    print(
                        f"ADP prior blend: {adjusted} players matched to "
                        f"{args.season} ADP (mapping trained on "
                        f"{training_seasons}); total projected points "
                        f"{before_total:.1f} -> {after_total:.1f}"
                    )

        # --- QB starter-tier floor (opt-in via --qb-starter-floor) ---
        # Lever #3 from .planning/CONSENSUS_ERROR_DECOMPOSITION.md: the <8pt
        # QB band under-projects by ~6 pts because a backup thrust into a
        # starting role still prices off his own thin/backup rolling
        # history. Raises to a starter-tier floor when depth-chart QB1 for
        # this week AND his own trailing passing yards/game is still
        # backup-level. Applied after injury adjustments (mirrors
        # --early-season-prior ordering) — a role/usage correction, not a
        # news/market signal.
        if args.qb_starter_floor and not projections.empty:
            from qb_starter_floor import apply_qb_starter_floor  # noqa: E402

            depth_chart_df = _read_local_parquet(
                BRONZE_DIR, f"depth_charts/season={args.season}/*.parquet"
            )
            if depth_chart_df.empty:
                print(
                    "WARN: --qb-starter-floor requested but no depth chart "
                    f"data found for season {args.season}; skipping"
                )
            else:
                before_total = float(projections["projected_points"].sum())
                projections = apply_qb_starter_floor(
                    projections,
                    depth_chart_df,
                    strength_weekly,
                    season=args.season,
                    week=args.week,
                    scoring_format=args.scoring,
                    haircut=args.qb_starter_floor_haircut,
                )
                after_total = float(projections["projected_points"].sum())
                flagged = int(projections["qb_starter_floor_flag"].sum())
                print(
                    f"QB starter floor: {flagged} new-starter QB(s) flagged; "
                    f"total projected points {before_total:.1f} -> {after_total:.1f}"
                )

        # --- RB tail calibration (opt-in via --rb-tail-calibration) ---
        # Lever #2 from .planning/CONSENSUS_ERROR_DECOMPOSITION.md: <8pt RB
        # projections under-project actuals ~2.3-2.6 pts (source stays
        # unbiased); 14+pt projections over-project ~1.2-1.4 pts. Boosts
        # snap-share-rising low-band RBs toward trailing opportunity-implied
        # PPG; shrinks high-band RBs toward the position mean. Applied after
        # the QB starter floor (mirrors ordering — role/usage corrections
        # grouped together, before market/news blends).
        if args.rb_tail_calibration and not projections.empty:
            from rb_tail_calibration import apply_rb_tail_calibration  # noqa: E402

            if snap_counts_df.empty:
                print(
                    "WARN: --rb-tail-calibration requested but no snap-count "
                    "data found; low-band boost will be skipped (high-band "
                    "shrink is unaffected)"
                )
            before_total = float(projections["projected_points"].sum())
            projections = apply_rb_tail_calibration(
                projections,
                snap_counts_df if not snap_counts_df.empty else None,
                strength_weekly,
                season=args.season,
                week=args.week,
                scoring_format=args.scoring,
                low_weight=args.rb_tail_low_weight,
                high_shrink=args.rb_tail_high_shrink,
            )
            after_total = float(projections["projected_points"].sum())
            low_flagged = int(projections["rb_tail_low_boost_flag"].sum())
            high_flagged = int(projections["rb_tail_high_shrink_flag"].sum())
            print(
                f"RB tail calibration: {low_flagged} low-band boosted, "
                f"{high_flagged} high-band shrunk; total projected points "
                f"{before_total:.1f} -> {after_total:.1f}"
            )

        # --- WR near-tie tie-break (opt-in via --wr-tiebreak) ---
        # Lever from .planning/WR_ORDERING_DIAGNOSIS.md finding #2: WR pairs
        # we misorder vs Sleeper are near-ties in OUR OWN projections but not
        # in real outcomes. Nudges adjacent WR pairs within 1.5 pts apart by
        # up to 0.5 pts each when a trailing target-share slope disagrees
        # with our order. Applied after the RB tail calibration (mirrors
        # ordering — role/usage corrections grouped together).
        if args.wr_tiebreak and not projections.empty:
            from wr_tiebreak import apply_wr_tiebreak  # noqa: E402

            before_total = float(projections["projected_points"].sum())
            projections = apply_wr_tiebreak(
                projections,
                strength_weekly,
                season=args.season,
                week=args.week,
            )
            after_total = float(projections["projected_points"].sum())
            tiebreak_flagged = int(projections["wr_tiebreak_flag"].sum())
            print(
                f"WR tiebreak: {tiebreak_flagged} WR row(s) nudged; "
                f"total projected points {before_total:.1f} -> {after_total:.1f}"
            )

        # --- WR weekly-ECR ordinal anchor (opt-in via --ecr-anchor) ---
        # Hypothesis from .planning/WR_ECR_ORDINAL_GATE.md: weekly
        # FantasyPros expert-consensus rank (ECR), Thursday-leak-excluded,
        # blended/nudged into our WR ordering. Applied after the WR
        # tiebreak (mirrors ordering — role/usage/ordering corrections
        # grouped together, before the wind adjust). PRODUCTION NOTE: the
        # committed ECR archive (data/silver/fp_ecr/) has no current-season
        # (2026) data — see .planning/FP_ECR_HISTORY_COVERAGE.md ("2025
        # status" — the source stopped scraping in Aug 2025) — so this flag
        # is a structural no-op in live weekly runs until a 2026
        # forward-capture ECR source is wired in. Kept wired here (not
        # gated out) so the backtest and production code paths share the
        # exact same lever, per repo convention.
        if args.ecr_anchor and not projections.empty:
            from ecr_anchor import apply_ecr_anchor, build_ecr_lookup  # noqa: E402

            before_total = float(projections["projected_points"].sum())
            ecr_lookup, ecr_stats = build_ecr_lookup(
                projections,
                args.season,
                args.week,
                schedules_df if not schedules_df.empty else pd.DataFrame(),
            )
            projections = apply_ecr_anchor(
                projections,
                ecr_lookup,
                mode=args.ecr_anchor_mode,
                weight=args.ecr_anchor_weight,
            )
            after_total = float(projections["projected_points"].sum())
            ecr_flagged = int(projections["ecr_anchor_flag"].sum())
            print(
                f"ECR anchor ({args.ecr_anchor_mode}): {ecr_stats['n_final_matched']} "
                f"WR matched (of {ecr_stats['n_proj_wr_rows']} WR rows, "
                f"{ecr_stats['n_thursday_excluded']} Thursday/unresolved-excluded), "
                f"{ecr_flagged} row(s) nudged; total projected points "
                f"{before_total:.1f} -> {after_total:.1f}"
            )

        # --- Historical-Sleeper weekly consensus anchor (SHIPPED
        # DEFAULT-ON for WR+RB+TE+QB, blend, weight=0.5 each — see the
        # resolution block above; --no-sleeper-anchor opts out) ---
        # Hypothesis from .planning/SLEEPER_CONSENSUS_ANCHOR_GATE.md: a
        # second, independent weekly consensus source (Sleeper's own
        # historical projections, full population vs ECR's top-60ish),
        # blended/nudged into the target position's ordering. Applied after
        # the ECR anchor (mirrors ordering — role/usage/ordering
        # corrections grouped together, before the wind adjust). PRODUCTION
        # NOTE: this Sleeper Bronze data is also our own grading benchmark
        # elsewhere in the repo (weekly_grading_report.py, the website's
        # consensus comparison) — see the gate doc's grading-circularity
        # note before drawing any "we beat Sleeper" conclusion from a run
        # with this lever on. Degrades gracefully (silent passthrough, LOUD
        # log line) when Sleeper's weekly Bronze snapshot is unavailable for
        # this (season, week) — build_sleeper_lookup returns an empty lookup
        # rather than raising, and apply_consensus_anchor is a byte-identical
        # no-op on an empty lookup. Each position's call only touches its own
        # rows, so the configs compose without cross-contamination.
        if sleeper_anchor_configs and not projections.empty:
            before_total = float(projections["projected_points"].sum())
            projections, sleeper_stats = apply_sleeper_anchors(
                projections, args.season, args.week, sleeper_anchor_configs
            )
            for st in sleeper_stats:
                pos = st["position"]
                n_pos = st["n_proj_pos_rows"]
                if st["n_sleeper_pos_rows"] == 0:
                    print(
                        "WARNING: Sleeper consensus anchor — no Sleeper weekly "
                        f"data found for season={args.season} week={args.week} "
                        f"position={pos} "
                        "(data/bronze/external_projections/sleeper/); anchor "
                        "is a no-op passthrough for this position."
                    )
                print(
                    f"Sleeper consensus anchor ({pos}, {st['mode']} "
                    f"w={st['weight']}): {st['n_final_matched']} matched (of "
                    f"{n_pos} {pos} rows), {st['n_flagged']} row(s) nudged"
                )
                # The shipped anchor ran as a silent no-op for 2026 weeks 1-3
                # (Bronze filed under the wrong folder, raw Sleeper ids). A
                # GitHub ::warning:: makes a zero/low match rate visible in
                # the run summary instead of only in the step log.
                if n_pos and st["n_final_matched"] < 0.5 * n_pos:
                    print(
                        f"::warning::Sleeper consensus anchor matched only "
                        f"{st['n_final_matched']}/{n_pos} {pos} rows "
                        f"({st['n_sleeper_pos_rows']} Sleeper rows on disk) — "
                        f"{pos} anchor is effectively OFF this run"
                    )
                # Raw coverage is a weak signal: Sleeper's published slate
                # shrinks through the season while our board does not, so raw
                # coverage decayed 93% -> 79% over 2026 w3-6 with no defect on
                # our side (every unmatched startable was simply absent from
                # Sleeper's feed). Coverage over the rows that can change a
                # lineup is the number worth alerting on — it held ~99%, so a
                # real regression shows here long before the 50% floor above
                # trips. See .planning/ANCHOR_COVERAGE_2026_10_23.md.
                n_start = st.get("n_startable_pos_rows", 0)
                n_start_matched = st.get("n_startable_matched", 0)
                if n_start:
                    start_cov = n_start_matched / n_start
                    print(
                        f"Sleeper consensus anchor ({pos}): startable "
                        f"coverage {n_start_matched}/{n_start} "
                        f"({start_cov:.0%})"
                    )
                    if start_cov < STARTABLE_COVERAGE_MIN:
                        print(
                            f"::warning::Sleeper consensus anchor covered only "
                            f"{start_cov:.0%} of {pos} rows projected >= 5 pts "
                            f"({n_start_matched}/{n_start}) — below the "
                            f"{STARTABLE_COVERAGE_MIN:.0%} floor, so the "
                            f"{pos} anchor is missing players that matter"
                        )
            after_total = float(projections["projected_points"].sum())
            print(
                "Sleeper consensus anchor: "
                f"{int(projections['sleeper_anchor_flag'].sum())} total row(s) "
                f"flagged; total projected points {before_total:.1f} -> "
                f"{after_total:.1f}"
            )

        # --- High-wind QB/WR/TE bias shrink (opt-in via --wind-adjust) ---
        # Narrow lever from .planning/WEATHER_DATA_2026_08_16.md: pass-catcher
        # bias flips from -0.503 (low wind) to +0.409 (>=15mph wind) net of
        # Vegas. Fit on 2022-2023 only; pre-registered gate verdict is HOLD
        # (doesn't replicate on sealed 2025 — see .planning/WIND_LEVER_2026_08_16.md).
        # Prefers committed Bronze weather, falls back to an Open-Meteo
        # forecast fetch for current-season weeks (fail-open). Applied after
        # the WR tiebreak (mirrors ordering — weather is a different signal
        # class than the role/usage corrections above, applied last among
        # the opt-in heuristic levers).
        if args.wind_adjust and not projections.empty:
            from wind_adjust import apply_wind_adjust  # noqa: E402

            before_total = float(projections["projected_points"].sum())
            projections = apply_wind_adjust(
                projections,
                season=args.season,
                week=args.week,
                schedules_df=schedules_df if not schedules_df.empty else None,
                shrink=args.wind_adjust_shrink,
            )
            after_total = float(projections["projected_points"].sum())
            flagged = int(projections["wind_adjust_flag"].sum())
            print(
                f"Wind adjust: {flagged} QB/WR/TE row(s) shrunk (high wind); "
                f"total projected points {before_total:.1f} -> {after_total:.1f}"
            )

        # --- Structured event adjustments (opt-in via --use-events) ---
        # Per Phase 61 D-03: deterministic, tightly-bounded multipliers keyed
        # on boolean flags from the rule extractor. Separate from the legacy
        # continuous --use-sentiment path.
        if args.use_events and not projections.empty:
            print(
                f"\nLoading event data for Season {args.season} " f"Week {args.week}..."
            )
            events_df = load_latest_sentiment(args.season, args.week)
            if events_df.empty:
                print("WARN: No event data available; skipping event adjustments")
            else:
                before_total = float(projections["projected_points"].sum())
                projections = apply_event_adjustments(projections, events_df)
                after_total = float(projections["projected_points"].sum())
                affected = int((projections["event_multiplier"] != 1.0).sum())
                delta = after_total - before_total
                print(
                    f"Event adjustments applied: {affected} players affected; "
                    f"total projected points {before_total:.1f} → "
                    f"{after_total:.1f} ({delta:+.1f})"
                )

        # --- Prop-implied blend (opt-in via --props-blend) ---
        # Per .planning/PROP_IMPLIED_DECISION.md: blend projections toward
        # the market's prop-implied points, RB first (the one position still
        # losing to consensus). Lambdas are PROVISIONAL pending the
        # pre-registered backtest gate — this flag stays opt-in until then.
        # Applied after injury adjustments: books price injury/role news
        # into props, and players ruled out have their lines pulled (no
        # props -> no blend -> the zeroed projection stands).
        # CAUTION: do not combine with --use-sentiment — props already
        # price public news, so a sentiment multiplier on top of the
        # blended value double-counts the same signal.
        if args.props_blend and not projections.empty:
            from prop_implied import (  # noqa: E402
                apply_props_blend,
                compute_prop_implied_points,
                discover_props_sources,
                load_multibook_props,
                summarize_book_coverage,
            )

            # Multi-book read path (.planning/PROPS_MULTIBOOK_2026_08_16.md):
            # gathers the latest Odds API flat capture (season-only
            # partition) PLUS the latest week-partitioned DK/FanDuel direct
            # captures (scripts/bronze_weekly_props_ingestion.py), which the
            # old single-glob read never saw. Fails open exactly as before
            # when nothing is found at all.
            props_sources = discover_props_sources(args.season, args.week, PROJECT_ROOT)
            if not props_sources:
                print(
                    "WARN: --props-blend requested but no props snapshots "
                    f"exist for season {args.season} week {args.week}; "
                    "skipping blend"
                )
            else:
                props_df = load_multibook_props(args.season, args.week, PROJECT_ROOT)
                source_summary = ", ".join(
                    f"{label}={os.path.basename(path)}"
                    for label, path in sorted(props_sources.items())
                )
                print(f"Props blend sources ({len(props_sources)}): {source_summary}")
                coverage = summarize_book_coverage(props_df)
                if not coverage.empty:
                    print(
                        "Props book coverage per market: "
                        + ", ".join(
                            f"{market}={row.book_count} book(s) {row.books}"
                            for market, row in coverage.iterrows()
                        )
                    )
                implied = compute_prop_implied_points(
                    props_df, scoring_format=args.scoring
                )
                before_total = float(projections["projected_points"].sum())
                projections = apply_props_blend(projections, implied)
                after_total = float(projections["projected_points"].sum())
                print(
                    f"Props blend: {len(implied)} players with implied points "
                    f"from {len(props_sources)} source(s); total projected "
                    f"points {before_total:.1f} -> {after_total:.1f}"
                )

        # --- Sentiment adjustments (opt-in via --use-sentiment) ---
        if args.use_sentiment and not projections.empty:
            print(
                f"\nLoading sentiment data for Season {args.season} Week {args.week}..."
            )
            sentiment_df = load_latest_sentiment(args.season, args.week)
            if sentiment_df.empty:
                print(
                    "WARN: No sentiment data available; skipping sentiment adjustments"
                )
            else:
                print(
                    f"Loaded sentiment data: {len(sentiment_df)} players"
                    + (
                        f", computed at {sentiment_df['computed_at'].iloc[0]}"
                        if "computed_at" in sentiment_df.columns
                        else ""
                    )
                )
                projections = apply_sentiment_adjustments(projections, sentiment_df)
                sent_applied = (projections["sentiment_multiplier"] != 1.0).sum()
                print(f"Sentiment adjustments applied: {sent_applied} players affected")

        # --- Kicker projections (opt-in) ---
        if args.include_kickers and not projections.empty:
            print("\nGenerating kicker projections from PBP data...")
            pbp_df = _read_local_parquet(
                BRONZE_DIR, f"pbp/season={args.season}/*.parquet"
            )
            if pbp_df.empty:
                try:
                    pbp_df = fetcher.fetch_pbp([args.season])
                except Exception as e:
                    print(f"WARN: Could not load PBP for kicker projections: {e}")

            if not pbp_df.empty:
                try:
                    k_stats = compute_kicker_stats(pbp_df, args.season)
                    k_team_feats = compute_team_kicker_features(
                        pbp_df, schedules_df, args.season
                    )
                    k_opp_feats = compute_opponent_kicker_features(
                        pbp_df, schedules_df, args.season
                    )
                    sched_for_k = (
                        schedules_df if not schedules_df.empty else pd.DataFrame()
                    )
                    if sched_for_k.empty:
                        sched_for_k = _read_local_parquet(
                            BRONZE_DIR, f"schedules/season={args.season}/*.parquet"
                        )
                    kicker_proj = generate_kicker_projections(
                        k_stats,
                        k_team_feats,
                        k_opp_feats,
                        sched_for_k,
                        args.season,
                        args.week,
                    )
                    if not kicker_proj.empty:
                        print(f"Kicker projections: {len(kicker_proj)} kickers")
                        projections = pd.concat(
                            [projections, kicker_proj], ignore_index=True
                        )
                    else:
                        print("WARN: No kicker projections generated")
                except Exception as e:
                    print(f"WARN: Kicker projection failed: {e}")
            else:
                print("WARN: No PBP data available for kicker projections")

        s3_key = weekly_projection_key(
            args.season, args.week, args.scoring, ts, shadow_tag=args.shadow_tag
        )
        shadow_suffix = f"_shadow_{args.shadow_tag}" if args.shadow_tag else ""
        local_name = (
            f"week{args.week}_{args.season}_{args.scoring}_{ts}{shadow_suffix}.csv"
        )

    if projections.empty:
        print("ERROR: No projections generated. Check that data is available.")
        return 1

    # --- Per-position dispersion shrinkage (default-ON in weekly mode) ---
    # .planning/SEASON_2026_MIDSEASON_RETRO.md: through 2026 w1-6 the board
    # was over-dispersed — our own top tiers over-projected (QB 20+ +3.55,
    # WR 16-20 +4.28, TE 12-16 +4.01, RB 12-16 +2.16) while every position's
    # sub-8 tier under-projected, with within-week QB sd 3.81 vs Sleeper's
    # 2.78. Replayed on the published w3-6 boards (k fixed as a prior, MAE
    # vs ACTUALS): 5.440 -> 5.390 alone, 5.364 with the QB anchor, closing
    # 45% of the consensus gap; a walk-forward pass agrees. Confined to the
    # >=5pt startable pool so the deep bench is not inflated (see
    # dispersion_shrink.MIN_SHRINK_PTS). Runs LAST among the stages that
    # touch projected_points —
    # exactly the order validated in the retro — and immediately before the
    # injury invariant below, so a sidelined or bye row can never be shrunk
    # back onto the board. Monotone within a position, so position_rank is
    # unchanged by construction; this fixes magnitudes, not ordering.
    if not args.preseason and not args.no_dispersion_shrink:
        from dispersion_shrink import apply_dispersion_shrink  # noqa: E402

        before_total = float(projections["projected_points"].sum())
        projections, shrink_stats = apply_dispersion_shrink(
            projections, k=args.dispersion_shrink_k
        )
        for st in shrink_stats:
            print(
                f"Dispersion shrink ({st['position']}, k={st['k']}): "
                f"{st['n_rows']} row(s) pulled toward centre {st['centre']} "
                f"(mean of {st['n_centre_rows']} startable rows); sd "
                f"{st['sd_before']} -> {st['sd_after']}, mean |delta| "
                f"{st['mean_abs_change']}"
            )
        if shrink_stats:
            after_total = float(projections["projected_points"].sum())
            print(
                "Dispersion shrink: "
                f"{int(projections['dispersion_shrink_flag'].sum())} total "
                "row(s) calibrated; total projected points "
                f"{before_total:.1f} -> {after_total:.1f}"
            )
        elif args.dispersion_shrink_k != 1.0:  # None (per-position defaults) also warns
            print(
                "::warning::Dispersion shrink produced no per-position "
                "centres (too few startable rows?) — lever was a no-op"
            )

    # --- Consensus fallback (default-ON in weekly mode) ------------------
    # Every skill player the consensus rates >= 5 gets a row. Inserted AFTER
    # the dispersion shrink so a fallback row carries the consensus number
    # unmodified, and BEFORE band calibration / the injury invariant so the
    # row is banded and re-zeroed like any other. See src/consensus_fallback.py.
    if not args.preseason and not args.no_consensus_fallback:
        from consensus_fallback import (
            apply_consensus_fallback,
            load_consensus_week,
        )  # noqa: E402

        projections, _n_fallback = apply_consensus_fallback(
            projections,
            load_consensus_week(
                args.season, args.week, args.scoring, silver_dir=SILVER_DIR
            ),
            season=args.season,
            week=args.week,
            injuries_df=injuries_df,
        )

    # Add floor/ceiling after all adjustments (ML router handles this internally).
    # Preseason mode uses projected_season_points (full-season totals), not
    # projected_points (weekly), so floor/ceiling is not applicable there.
    if not args.ml and not args.preseason:
        projections = attach_floor_ceiling_with_features(
            projections,
            season=args.season,
            week=args.week,
            use_conformal=args.conformal_bands,
            log=print,
        )

    # --- Empirical floor/ceiling band calibration (default-ON weekly) ----
    # .planning/MODEL_ASSESSMENT_2026_10_21.md: the band we published covered
    # 29.8% of outcomes against an ~80% target, because the fallback band is
    # multiplicative and symmetric (a 4-pt TE got +/-1.4 when its real spread
    # is -5.3/+6.5) while fantasy residuals both scale with the projection and
    # skew upward off a hard zero. Refits per-position residual-quantile lines
    # from THIS season's completed weeks only, so it is leak-free and needs no
    # pre-trained model. Runs AFTER the point estimate is final (the shrink
    # above) and after any upstream band attach, so it overwrites the crude
    # band; and BEFORE the injury invariant below, so a sidelined player's
    # band is re-zeroed with his projection.
    if not args.preseason and not args.no_band_calibration:
        from band_calibration import (  # noqa: E402
            apply_calibrated_bands,
            fit_band_offsets,
            load_completed_player_weeks,
            mark_band_source,
        )

        _band_hist = load_completed_player_weeks(
            args.season, args.week, os.path.join(PROJECT_ROOT, "data"), args.scoring
        )
        _band_offsets = fit_band_offsets(_band_hist)
        if not _band_offsets:
            print(
                "::warning::Band calibration: no fitted positions "
                f"({len(_band_hist)} completed player-week(s) available) — "
                "keeping the existing floor/ceiling band (band_source="
                "uncalibrated_fallback)"
            )
        else:
            projections, _band_stats = apply_calibrated_bands(
                projections, _band_offsets
            )
            for st in _band_stats:
                print(
                    f"Band calibration ({st['position']}): {st['n_rows']} row(s), "
                    f"mean width {st['mean_width_before']} -> "
                    f"{st['mean_width_after']}"
                )
            print(
                "Band calibration: fitted from "
                f"{len(_band_hist)} completed player-week(s) of season "
                f"{args.season} (weeks < {args.week})"
            )
        projections = mark_band_source(projections)

    # --- injury invariant ------------------------------------------------
    # Every blend that runs after apply_injury_adjustments (the Sleeper
    # consensus anchor above, props/prior blends, veteran prior) re-derives
    # projected_points and will happily resurrect a player the injury step
    # zeroed. In week 7 2026 that put Tyler Warren, Rashee Rice and Mike
    # Evans back on the board at ~3 points each while Out, because QB is not
    # an anchored position and the skill positions are. Re-assert the
    # invariant once, here, after every stage that can touch the column.
    # Bye-week rows belong to the same invariant. They are not covered by
    # injury_multiplier (a player on bye is Active, just not playing), so
    # 31 of them carried 0.8-1.74 projected points on the 2026 w7 board —
    # contradicting the documented "bye week -> all stats zeroed" rule. The
    # leak is the same class: any blend that re-derives projected_points
    # after the bye zeroing can revive them, and the anchors' rank
    # reassignment hands them a live player's value outright.
    projections, revived_bye, resurrected = enforce_sidelined_invariants(projections)
    if revived_bye:
        print(
            f"Bye invariant: re-zeroed {revived_bye} bye-week "
            "player(s) carrying points from a later blend"
        )
    if resurrected:
        print(
            f"Injury invariant: re-zeroed {resurrected} sidelined "
            "player(s) revived by a later blend"
        )

    # --- unconfirmed-Out discount ------------------------------------------
    # The players soften_unconfirmed_outs released from the injury step (a
    # Sleeper Out tag, no official week-W status yet, consensus >= 5) were run
    # through every blend as healthy, so the Sleeper anchor ranked them like the
    # consensus does. Price the play probability on the finished number.
    if not args.preseason and not projections.empty:
        projections = apply_unconfirmed_out_discount(projections, unconfirmed_ids)
        if projections["injury_unconfirmed"].any():
            soft = projections[projections["injury_unconfirmed"]]
            print(
                f"Unconfirmed Out (Sleeper tag, no official week-{args.week} "
                f"status yet): {len(soft)} player(s) at "
                f"{UNCONFIRMED_OUT_MULTIPLIER}x instead of 0: "
                + ", ".join(
                    f"{r.player_name} ({r.position}) {r.projected_points:.1f}"
                    for r in soft.itertuples()
                )
            )

    # Apply ranking scores (ordering nudges from graph features). This step
    # adds a 'ranking_score' column used ONLY for position_rank / overall_rank
    # ordering; projected_points, floor, ceiling, and VORP are not modified.
    # The projection_engine's position_rank assignment already uses
    # ranking_score when the column is present — but floor/ceiling was added
    # after that point, so we recompute position_rank here from ranking_score.
    if not args.preseason:
        try:
            from ranking_score import (  # type: ignore
                USE_RANKING_SCORE,
                apply_ranking_scores,
            )

            # Load graph_all_features for ranking nudges (same pattern as route_df).
            # Multi-season concatenation not needed — weekly projections target one
            # season; include prior season for cross-season continuity at week 1-2.
            _graph_parts = []
            for _gs in (args.season - 1, args.season):
                _gp = os.path.join(
                    PROJECT_ROOT,
                    "data",
                    "silver",
                    "graph_features",
                    f"season={_gs}",
                )
                _gf = sorted(
                    globmod.glob(os.path.join(_gp, "graph_all_features_*.parquet"))
                )
                if _gf:
                    _graph_parts.append(pd.read_parquet(_gf[-1]))
            graph_df_for_ranking = (
                pd.concat(_graph_parts, ignore_index=True)
                if _graph_parts
                else pd.DataFrame()
            )
            if not graph_df_for_ranking.empty:
                print(
                    f"Loaded {len(graph_df_for_ranking):,} graph feature rows "
                    f"(ranking score nudges)"
                )
            elif USE_RANKING_SCORE:
                print(
                    "WARN: No graph_all_features found — ranking_score will "
                    "equal projected_points (no reordering)"
                )

            projections = apply_ranking_scores(
                projections,
                graph_df_for_ranking if not graph_df_for_ranking.empty else None,
                season=args.season,
                week=args.week if not args.preseason else 0,
            )

            # Recompute position_rank from ranking_score now that floor/ceiling
            # is applied and ranking_score is present.
            if "ranking_score" in projections.columns:
                projections["position_rank"] = (
                    projections.groupby("position")["ranking_score"]
                    .rank(ascending=False, method="first")
                    .astype(int)
                )
        except ImportError as _e:
            print(f"WARN: ranking_score module not available: {_e}")

    # overall_rank is assigned early (engine / ML router) and goes stale once the
    # injury, Vegas, anchor, shrink and invariant stages edit projected_points
    # (2026 w11: 329/383 rows stale, a 0.0-point K at rank 15). Recompute it with
    # the same score as position_rank, then keep the board in rank order.
    if not args.preseason and not projections.empty:
        from ranking_score import assign_ranks  # noqa: E402

        projections = (
            assign_ranks(projections).sort_values("overall_rank").reset_index(drop=True)
        )

    print(f"\nProjections generated: {len(projections):,} players")

    # -----------------------------------------------------------------------
    # Display top 20
    # -----------------------------------------------------------------------
    display_cols = (
        [
            "player_name",
            "position",
            "recent_team",
            "projected_points",
            "position_rank",
            "overall_rank",
        ]
        if "overall_rank" in projections.columns
        else [
            "player_name",
            "position",
            "recent_team",
            "projected_points",
            "position_rank",
        ]
    )
    display_cols = [c for c in display_cols if c in projections.columns]

    print(f"\nTop 20 Players ({args.scoring.upper()}):")
    print(projections[display_cols].head(20).to_string(index=False))

    # -----------------------------------------------------------------------
    # Output
    # -----------------------------------------------------------------------
    # Every row carries its partition keys. Engine rows had no ``season``
    # column, so the consensus-fallback concat created one that was null on
    # every engine row (2026 Week 15: 391 of 396), which broke the ppr/standard
    # derivation and served season 0. Stamp after every merge, right before
    # the writes.
    if not args.preseason:
        projections = stamp_partition_keys(projections, args.season, args.week)

    if args.output in ("csv", "both"):
        os.makedirs(args.output_dir, exist_ok=True)
        csv_path = os.path.join(args.output_dir, local_name)
        projections.to_csv(csv_path, index=False)
        print(f"\nSaved CSV -> {csv_path}")

    # Always save to local Gold layer
    gold_path = os.path.join(GOLD_DIR, s3_key)
    os.makedirs(os.path.dirname(gold_path), exist_ok=True)
    projections.to_parquet(gold_path, index=False)
    print(f"Saved Gold -> data/gold/{s3_key}")

    if args.shadow_tag:
        print("Shadow board: S3 upload skipped (never published)")
    elif args.output in ("s3", "both") and has_aws:
        try:
            upload_df(projections, gold_bucket, s3_key, creds)
        except Exception as e:
            print(f"WARN: S3 upload failed: {e}")

    print("\nProjection run complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
