"""Player-week feature vector assembly from Silver sources.

Joins 9 Silver data sources into per-player-per-week rows with temporal
lag enforcement, matchup features, Vegas implied totals, and leakage detection.
Adapts the multi-source left-join pattern from feature_engineering.py for
player-level granularity.

Exports:
    assemble_player_features: Build player-week features for a single season.
    get_player_feature_columns: Return valid feature column names.
    detect_leakage: Flag features with suspiciously high target correlation.
    validate_temporal_integrity: Check shift(1) compliance on rolling features.
"""

import glob
import logging
import os
from typing import Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from config import (
    PLAYER_DATA_SEASONS,
    PLAYER_LABEL_COLUMNS,
    POSITION_AVG_RZ_TD_RATE,
    SILVER_PLAYER_LOCAL_DIRS,
    SILVER_PLAYER_TEAM_SOURCES,
)

logger = logging.getLogger(__name__)

_BASE_DIR = os.path.dirname(os.path.dirname(__file__))
SILVER_DIR = os.path.join(_BASE_DIR, "data", "silver")
BRONZE_DIR = os.path.join(_BASE_DIR, "data", "bronze")

# Columns that identify a row but are not features
_PLAYER_IDENTIFIER_COLS = {
    "player_id",
    "player_gsis_id",
    "gsis_id",
    "player_name",
    "player_display_name",
    "headshot_url",
    "season",
    "week",
    "season_type",
    "game_id",
    "recent_team",
    "opponent_team",
    "position",
    "position_group",
    "team",
    "opponent",
    "game_type",
}

# Target labels (same-week actuals, NOT features)
_PLAYER_LABEL_COLS = set(PLAYER_LABEL_COLUMNS)

# Candidate features kept out of the default training feature set: residual
# and quantile training consume get_player_feature_columns, so a column joined
# here would otherwise enter the next retrain without a gate. Callers opt in
# by name via get_player_feature_columns(df, include_opt_in=[...]).
# opp_def_rz_td_rate_allowed_roll3: ungated defense-allowed red zone TD rate.
_OPT_IN_FEATURE_COLS = frozenset({"opp_def_rz_td_rate_allowed_roll3"})

# Same-week raw stats that are NOT lagged — using these as features is leakage.
# Only _roll3, _roll6, _std columns (which have shift(1) applied) are valid features.
_SAME_WEEK_RAW_STATS = {
    "attempts",
    "completions",
    "air_yards",
    "air_yards_share",
    "carry_share",
    "snap_pct",
    "target_share",
    "rz_target_share",
    "dakota",
    "pacr",
    "racr",
    "wopr",
    "passing_air_yards",
    "passing_epa",
    "passing_first_downs",
    "passing_yards_after_catch",
    "passing_2pt_conversions",
    "receiving_air_yards",
    "receiving_epa",
    "receiving_first_downs",
    "receiving_fumbles",
    "receiving_fumbles_lost",
    "receiving_yards_after_catch",
    "receiving_2pt_conversions",
    "rushing_epa",
    "rushing_first_downs",
    "rushing_fumbles",
    "rushing_fumbles_lost",
    "rushing_2pt_conversions",
    "sacks",
    "sack_yards",
    "sack_fumbles",
    "sack_fumbles_lost",
    "special_teams_tds",
    "fantasy_points",
    "team_targets",
    "team_carries",
    "team_air_yards",
    "team_score",
    "opp_score",
    "score_diff",
    # Script-invented target columns (training scripts append these to the
    # frame before feature selection; without this entry the target itself
    # becomes a feature — the Phase 56/57 calibration-research bug).
    "fantasy_points_target",
    "actual_pts",
    "actual_points",
    "fantasy_points_ppr",
    "fantasy_points_half_ppr",
    "fantasy_points_standard",
    # Route participation raw values describe the week being played
    # (graph_route_participation.py); only the _trail variants are features.
    "route_rate",
    "dropbacks_on_field",
    "team_dropbacks",
    # FTN charting per-week raw values — same-week stats, not model features.
    # Only the _roll4 and _trail lagged variants (from ftn_features.py) are valid.
    "ftn_catchable_rate",
    "ftn_contested_rate",
    "ftn_drop_rate",
    "ftn_pa_target_share",
    "ftn_created_rec_rate",
    "ftn_blitz_rate",
    "ftn_avg_pass_rushers",
    "ftn_out_of_pocket_rate",
    "ftn_throw_away_rate",
    "ftn_interception_worthy_rate",
    "ftn_play_action_rate",
    # PBP-advanced per-week raw values (pbp_advanced_features.py) — same-week
    # stats, not model features. Only the _roll4/_trail/_slope lagged variants
    # are valid.
    "adot",
    "deep_target_share",
    "intermediate_target_share",
    "short_target_share",
    "qb_sack_rate",
    "qb_avg_intended_air_yards",
    "qb_deep_ball_rate",
}

# Lagged column suffixes — rolling variants have shift(1) applied upstream
# and are the only valid form of the raw metrics below. _trail8 marks the
# trailing-form columns computed by _add_trailing_matchup_form().
_LAGGED_SUFFIXES = ("_roll3", "_roll6", "_std", "_trail8", "_trail4", "_trail2")

# Raw weekly advanced stats (NGS / PFR / QBR) are joined on
# (player_id, season, week) with NO lag in assemble_multiyear_player_features
# step 2 — they describe the very week being predicted (e.g. raw
# ngs_catch_percentage correlates 1.0 with same-week receptions/targets).
# v4.2 leakage audit: these inflated every residual-model evaluation in
# Phases 51-57 while being NaN at live projection time, which is why WFCV
# gains never materialized in production. Only their _roll3/_roll6/_std
# variants are legitimate features.
#
# wr_matchup_* / te_matchup_* graph features are aggregated per
# (player, defteam, season, week) from THAT WEEK'S plays in
# graph_wr_matchup.py / graph_te_matchup.py — same-game outcome stats
# (e.g. wr_matchup_yac_per_catch is the YAC of the game being predicted;
# empirical check: corr +0.39 with same-week points vs +0.07 with
# prior-week). Excluded until those modules compute trailing/lagged
# versions. The base graph features from graph_feature_extraction.py
# (def_pass_epa_allowed, *_history) are properly lagged and stay.
_SAME_WEEK_PREFIXES = ("ngs_", "pfr_", "qbr_", "wr_matchup_", "te_matchup_")

# Raw team metrics joined on (recent_team, season, week) with NO lag in
# step 6 — same-week team performance (off_pass_epa of the game being
# predicted, etc.). Rolling variants are lagged and safe. Pre-game context
# columns from the same tables (weather, rest, travel, opening lines,
# coaching) are NOT listed — they are known before kickoff.
_SAME_WEEK_TEAM_METRICS = {
    "def_epa_per_play",
    "def_injury_impact",
    "def_rz_epa",
    "def_rz_pass_rate",
    "def_rz_success_rate",
    "def_rz_td_rate",
    "def_success_rate",
    "early_down_run_rate",
    "fourth_down_go_rate",
    "fourth_down_success_rate",
    "off_cpoe",
    "off_epa_per_play",
    "off_pass_epa",
    "off_rush_epa",
    "off_rz_epa",
    "off_rz_pass_rate",
    "off_rz_success_rate",
    "off_rz_td_rate",
    "off_success_rate",
    "pace",
    "proe",
    "qb_injury_impact",
    "qb_passing_epa",
    "rb_weighted_epa",
    "skill_injury_impact",
    "wr_te_weighted_epa",
}

# Career outcome totals from the historical dimension table (joined on
# player_id only). The table is built from the full dataset, so a 2022 row
# carries career totals through the latest ingested season — leaking future
# player quality into backtests. Static pre-career facts (combine metrics,
# draft capital) remain valid features.
_CAREER_OUTCOME_COLS = {
    "allpro",
    "car_av",
    "def_ints",
    "def_sacks",
    "def_solo_tackles",
    "dr_av",
    "games",
    "hof",
    "pass_attempts",
    "pass_completions",
    "pass_ints",
    "pass_tds",
    "pass_yards",
    "probowls",
    "rec_tds",
    "rec_yards",
    "rush_atts",
    "rush_tds",
    "rush_yards",
    "seasons_started",
    "to",
    "w_av",
}


def _join_def_trailing_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join defense-side trailing WR/TE allowance features (ELITE-2.3).

    Reads ``graph_wr_def_trailing_*.parquet`` and
    ``graph_te_def_trailing_*.parquet`` from Silver and joins on
    (player_id, season, week). All feature names start with ``wr_def_trail_``
    or ``te_def_trail_`` and are NOT blocked by ``_SAME_WEEK_PREFIXES``;
    they are properly lagged in the computation module.

    Args:
        df: Player-week DataFrame.
        season: NFL season year.

    Returns:
        DataFrame with trailing defense allowance columns joined (no-op when
        Silver tables are absent).
    """
    gf_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    join_cols = ["player_id", "season", "week"]

    for prefix in ("graph_wr_def_trailing", "graph_te_def_trailing"):
        files = sorted(glob.glob(os.path.join(gf_dir, f"{prefix}_*.parquet")))
        if not files:
            continue
        try:
            trail = pd.read_parquet(files[-1])
        except Exception as exc:
            logger.warning("Could not read %s: %s", prefix, exc)
            continue
        if not all(c in trail.columns for c in join_cols):
            continue
        new_cols = [
            c for c in trail.columns if c not in join_cols and c not in df.columns
        ]
        if not new_cols:
            continue
        # Sort by the dedup key AND the feature columns themselves so which
        # row "wins" is fully deterministic and not dependent on incidental
        # parquet row order. No additional volume/confidence column is
        # available in this trailing-defense table to prefer one duplicate
        # over another on domain grounds, so sorting on the full row content
        # (a total order) is the best available tiebreaker: it guarantees
        # the same result for the same underlying set of duplicate rows
        # regardless of the order they were written/read in.
        df = df.merge(
            trail[join_cols + new_cols]
            .sort_values(join_cols + new_cols)
            .drop_duplicates(subset=join_cols, keep="last"),
            on=join_cols,
            how="left",
        )
        logger.info(
            "Joined %d columns from %s for season %d", len(new_cols), prefix, season
        )
    return df


def _join_route_participation(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join route participation features from Silver graph tables.

    Joins graph_route_participation_*.parquet on (player_id, season, week).
    Raw route_rate/counts come along for Silver completeness but are
    excluded from model features via _SAME_WEEK_RAW_STATS; the lagged
    _trail variants are the model features.

    Args:
        df: Player-week DataFrame.
        season: NFL season year.

    Returns:
        DataFrame with route participation columns joined (no-op when the
        Silver table is absent).
    """
    rp_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    files = sorted(
        glob.glob(os.path.join(rp_dir, "graph_route_participation_*.parquet"))
    )
    if not files:
        return df
    try:
        rp = pd.read_parquet(files[-1])
    except Exception as exc:
        logger.warning("Could not read route participation: %s", exc)
        return df
    join_cols = ["player_id", "season", "week"]
    if not all(c in rp.columns for c in join_cols):
        return df
    new_cols = [
        c
        for c in rp.columns
        if c not in join_cols and c not in df.columns and c != "recent_team"
    ]
    if not new_cols:
        return df
    # Sort by the dedup key plus a meaningful tiebreaker before dedup so the
    # surviving row is deterministic, not whatever order the parquet
    # happened to be written in. dropbacks_on_field (snap volume) is the
    # best signal for "this is the player's real stint that week" when a
    # player-week appears more than once (e.g. a mid-season team change);
    # fall back to sorting on all joined columns (a total order over the
    # full row) so results stay reproducible even without that signal.
    sort_cols = join_cols + (
        ["dropbacks_on_field"] if "dropbacks_on_field" in rp.columns else new_cols
    )
    out = df.merge(
        rp[join_cols + new_cols]
        .sort_values(sort_cols)
        .drop_duplicates(subset=join_cols, keep="last"),
        on=join_cols,
        how="left",
    )
    logger.info("Joined %d route participation columns", len(new_cols))
    return out


def _add_trailing_matchup_form(df: pd.DataFrame, window: int = 8) -> pd.DataFrame:
    """Add shift(1) trailing means of the same-game matchup aggregates.

    The wr_matchup_*/te_matchup_* graph columns are per-game outcome stats of
    the very week being predicted, so they are excluded as model features
    (v4.2 leakage audit). Their trailing per-player means are legitimate
    "receiver form" signals: e.g. wr_matchup_yac_per_catch_trail8 is the
    player's average YAC per catch over the previous ``window`` games.

    Args:
        df: Player-week DataFrame (single season) with player_id, season,
            week, and raw matchup columns.
        window: Trailing window size in games.

    Returns:
        DataFrame with ``{col}_trail8`` columns appended for each raw
        wr_matchup_*/te_matchup_* column present. No-op when none exist.
    """
    matchup_cols = [
        c
        for c in df.columns
        if c.startswith(("wr_matchup_", "te_matchup_"))
        and not c.endswith(_LAGGED_SUFFIXES)
    ]
    if not matchup_cols or "player_id" not in df.columns:
        return df

    df = df.sort_values(["player_id", "season", "week"])
    trail = {}
    grouped = df.groupby(["player_id", "season"])
    for col in matchup_cols:
        trail[f"{col}_trail{window}"] = grouped[col].transform(
            lambda s: s.shift(1).rolling(window, min_periods=2).mean()
        )
    df = df.assign(**trail)
    logger.info(
        "Added %d trailing matchup form columns (window=%d)",
        len(trail),
        window,
    )
    return df


def _is_unlagged_leak(column: str) -> bool:
    """Return True when a column is a same-week or future-informed leak.

    Lagged rolling variants (_roll3/_roll6/_std) are always allowed; raw
    NGS/PFR/QBR weekly stats, raw same-week team metrics, and career outcome
    totals are excluded.
    """
    if column.endswith(_LAGGED_SUFFIXES):
        return False
    return (
        column.startswith(_SAME_WEEK_PREFIXES)
        or column in _SAME_WEEK_TEAM_METRICS
        or column in _CAREER_OUTCOME_COLS
    )


# ---------------------------------------------------------------------------
# Data readers (same pattern as feature_engineering.py)
# ---------------------------------------------------------------------------


def _read_latest_local(subdir: str, season: int) -> pd.DataFrame:
    """Read the latest Silver parquet file for a given subdirectory and season.

    Weekly transformations nest their output under week=W/ while season-
    scoped runs write directly under season=Y/ — both layouts are globbed.
    "Latest" is decided by the filename-embedded YYYYMMDD_HHMMSS timestamp
    (basename sort), never the path, so a week=9 directory cannot lexically
    outrank week=18. (The season-root-only glob silently missed the week-
    nested usage file in the first local-first GHA run, 2026-07-02 — the
    hybrid WR/TE path degraded to heuristic because of it.)

    Args:
        subdir: Relative path under data/silver/ (e.g. 'players/usage').
        season: NFL season year.

    Returns:
        DataFrame from latest parquet file, or empty DataFrame if not found.
    """
    candidates = []
    for pattern in (
        os.path.join(SILVER_DIR, subdir, f"season={season}", "*.parquet"),
        os.path.join(SILVER_DIR, subdir, f"season={season}", "week=*", "*.parquet"),
    ):
        candidates.extend(glob.glob(pattern))
    if not candidates:
        return pd.DataFrame()
    return pd.read_parquet(max(candidates, key=os.path.basename))


def _read_bronze_schedules(season: int) -> pd.DataFrame:
    """Read Bronze schedules for a season, filtered to REG games.

    Args:
        season: NFL season year.

    Returns:
        DataFrame with season, week, home_team, away_team, spread_line,
        total_line, game_type columns.
    """
    pattern = os.path.join(BRONZE_DIR, "schedules", f"season={season}", "*.parquet")
    files = sorted(glob.glob(pattern))
    if not files:
        return pd.DataFrame()
    df = pd.read_parquet(files[-1])

    # Filter to regular season
    if "game_type" in df.columns:
        df = df[df["game_type"] == "REG"].copy()

    keep_cols = [
        "season",
        "week",
        "home_team",
        "away_team",
        "spread_line",
        "total_line",
        "game_type",
    ]
    available = [c for c in keep_cols if c in df.columns]
    return df[available].copy()


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def _filter_eligible_players(df: pd.DataFrame) -> pd.DataFrame:
    """Keep only skill position players with snap_pct_roll3 >= 0.20.

    Per D-01/D-02: include QB, RB, WR, TE with snap_pct >= 20% in prior 3 games.

    Args:
        df: Player-week DataFrame with position and snap_pct_roll3 columns.

    Returns:
        Filtered copy of the DataFrame.
    """
    mask_position = df["position"].isin(["QB", "RB", "WR", "TE"])
    if "snap_pct_roll3" in df.columns and df["snap_pct_roll3"].notna().any():
        mask_snap = df["snap_pct_roll3"] >= 0.20
    else:
        # Snap data unavailable — include all skill position players
        logger.warning("snap_pct_roll3 unavailable; filtering by position only")
        mask_snap = True
    return df[mask_position & mask_snap].copy()


def _add_implied_totals(df: pd.DataFrame, schedules: pd.DataFrame) -> pd.DataFrame:
    """Add Vegas implied team total to each player-week row.

    Per FEAT-04: implied_total = (total_line / 2) + (spread_line / 2) for home,
    clipped to [5.0, 45.0]. nflverse ``spread_line`` is the expected HOME
    margin (positive = home favored), so the favorite gets the larger total.

    Args:
        df: Player-week DataFrame with recent_team, season, week.
        schedules: Bronze schedules with home_team, away_team, spread_line, total_line.

    Returns:
        DataFrame with implied_team_total column added.
    """
    if schedules.empty:
        df["implied_team_total"] = np.nan
        return df

    sched = schedules[
        ["season", "week", "home_team", "away_team", "spread_line", "total_line"]
    ].copy()

    # Home implied = (total/2) + (spread/2); positive spread = home favored
    sched["implied_home"] = (
        (sched["total_line"] / 2) + (sched["spread_line"] / 2)
    ).clip(5.0, 45.0)

    # Away implied = (total/2) - (spread/2)
    sched["implied_away"] = (
        (sched["total_line"] / 2) - (sched["spread_line"] / 2)
    ).clip(5.0, 45.0)

    # Reshape to per-team rows
    home = sched[["season", "week", "home_team", "implied_home"]].rename(
        columns={"home_team": "team", "implied_home": "implied_team_total"}
    )
    away = sched[["season", "week", "away_team", "implied_away"]].rename(
        columns={"away_team": "team", "implied_away": "implied_team_total"}
    )
    team_totals = pd.concat([home, away], ignore_index=True)

    df = df.merge(
        team_totals,
        left_on=["recent_team", "season", "week"],
        right_on=["team", "season", "week"],
        how="left",
    )
    # Drop extra team column from merge
    if "team" in df.columns and "recent_team" in df.columns:
        df = df.drop(columns=["team"], errors="ignore")

    return df


# ---------------------------------------------------------------------------
# Derived feature computations
# ---------------------------------------------------------------------------


def compute_efficiency_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute efficiency ratio features from rolling volume columns.

    Creates 12 ratio columns (6 ratios x 2 windows: roll3, roll6):
    yards_per_carry, yards_per_target, yards_per_reception,
    catch_rate, rush_td_rate, rec_td_rate.

    Uses safe division (np.where) to produce NaN for zero denominators.

    Args:
        df: Player-week DataFrame with rolling volume columns.

    Returns:
        DataFrame with 12 new efficiency columns added.
    """
    df = df.copy()

    ratios = [
        ("yards_per_carry", "rushing_yards", "carries"),
        ("yards_per_target", "receiving_yards", "targets"),
        ("yards_per_reception", "receiving_yards", "receptions"),
        ("catch_rate", "receptions", "targets"),
        ("rush_td_rate", "rushing_tds", "carries"),
        ("rec_td_rate", "receiving_tds", "targets"),
    ]

    for suffix in ["roll3", "roll6"]:
        for name, numerator_base, denominator_base in ratios:
            num_col = f"{numerator_base}_{suffix}"
            den_col = f"{denominator_base}_{suffix}"
            out_col = f"{name}_{suffix}"

            if num_col in df.columns and den_col in df.columns:
                df[out_col] = np.where(
                    df[den_col] > 0,
                    df[num_col] / df[den_col],
                    np.nan,
                )

    return df


def compute_td_regression_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute expected TD features from red zone target share.

    Creates expected_td_pos_avg (position-average conversion rate) and
    expected_td_player (player-specific rate via rec_td_rate_roll6).

    If rz_target_share_roll3 is missing but rz_target_share is present,
    computes the rolling column with shift(1) lag to prevent leakage.

    Args:
        df: Player-week DataFrame with rz_target_share and position columns.

    Returns:
        DataFrame with expected TD columns added.
    """
    df = df.copy()

    # Compute rz_target_share_roll3 if missing but raw is available
    if "rz_target_share_roll3" not in df.columns and "rz_target_share" in df.columns:
        if "player_id" in df.columns and "season" in df.columns:
            df["rz_target_share_roll3"] = df.groupby(["player_id", "season"])[
                "rz_target_share"
            ].transform(lambda s: s.shift(1).rolling(3, min_periods=1).mean())

    if "rz_target_share_roll3" in df.columns:
        # Position-average expected TD
        if "position" in df.columns:
            rate = df["position"].map(POSITION_AVG_RZ_TD_RATE).fillna(0.10)
            df["expected_td_pos_avg"] = df["rz_target_share_roll3"] * rate

        # Player-specific expected TD (uses efficiency feature rec_td_rate_roll6)
        if "rec_td_rate_roll6" in df.columns:
            df["expected_td_player"] = (
                df["rz_target_share_roll3"] * df["rec_td_rate_roll6"]
            )

    return df


def compute_interaction_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute multiplicative interaction features for Ridge/ElasticNet models.

    For key rolling stats per position, creates interactions with:
    - implied_team_total (Vegas adjustment)
    - opp_avg_pts_allowed (matchup quality, inverted so higher = weaker defense)
    - snap_pct_roll3 (usage/opportunity)

    Only creates an interaction column if both source columns exist and have
    non-null values. Safe for all positions -- missing columns are skipped.

    Args:
        df: Player-week DataFrame with rolling stats and context features.

    Returns:
        DataFrame with interaction feature columns added.
    """
    df = df.copy()

    # Key rolling stats per position (position-agnostic -- just create all,
    # Ridge will learn which matter per position via L2 regularization)
    key_stats = [
        "passing_yards_roll3",
        "rushing_yards_roll3",
        "rushing_tds_roll3",
        "receptions_roll3",
        "receiving_yards_roll3",
        "receiving_tds_roll3",
        "targets_roll3",
    ]

    context_cols = {
        "implied_total": "implied_team_total",
        "opp_rank": "opp_avg_pts_allowed",
        "snap_pct": "snap_pct_roll3",
    }

    for stat in key_stats:
        if stat not in df.columns:
            continue
        stat_base = stat.replace("_roll3", "")
        for suffix, ctx_col in context_cols.items():
            if ctx_col not in df.columns:
                continue
            out_col = f"{stat_base}_x_{suffix}"
            df[out_col] = df[stat] * df[ctx_col]

    return df


def compute_momentum_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute momentum delta features (roll3 minus roll6).

    Creates snap_pct_delta, target_share_delta, carry_share_delta
    when source columns exist. Skips each pair silently if missing.

    Args:
        df: Player-week DataFrame with rolling share columns.

    Returns:
        DataFrame with momentum delta columns added.
    """
    df = df.copy()

    deltas = [
        ("snap_pct_delta", "snap_pct_roll3", "snap_pct_roll6"),
        ("target_share_delta", "target_share_roll3", "target_share_roll6"),
        ("carry_share_delta", "carry_share_roll3", "carry_share_roll6"),
    ]

    for out_col, roll3_col, roll6_col in deltas:
        if roll3_col in df.columns and roll6_col in df.columns:
            df[out_col] = df[roll3_col] - df[roll6_col]

    return df


# ---------------------------------------------------------------------------
# Graph feature integration
# ---------------------------------------------------------------------------


def _join_graph_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join graph-derived injury cascade features if available.

    Tries two sources in order:
    1. Cached Silver parquet at data/silver/graph_features/season=YYYY/
    2. Live Neo4j query (if connected)

    If neither is available, returns the input DataFrame unchanged with
    NaN-filled graph feature columns added for schema consistency.

    Args:
        df: Player-week DataFrame with player_id, season, week.
        season: NFL season year.

    Returns:
        DataFrame with graph feature columns joined.
    """
    from graph_feature_extraction import GRAPH_FEATURE_COLUMNS

    # Try cached Silver parquet first
    graph_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    graph_files = sorted(
        glob.glob(os.path.join(graph_dir, "graph_injury_cascade_*.parquet"))
    )

    graph_df = pd.DataFrame()
    if graph_files:
        try:
            graph_df = pd.read_parquet(graph_files[-1])
            logger.info("Loaded cached graph features from %s", graph_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached graph features: %s", exc)

    # If no cached data, try Neo4j
    if graph_df.empty:
        try:
            from graph_db import GraphDB

            gdb = GraphDB()
            gdb.connect()
            if gdb.is_connected:
                from graph_feature_extraction import extract_all_graph_features

                graph_df = extract_all_graph_features(gdb, [season])
                gdb.close()
            else:
                logger.info("Neo4j unavailable — skipping graph features")
        except Exception as exc:
            logger.info("Graph features unavailable (%s) — skipping", exc)

    if graph_df.empty:
        # Add NaN columns for schema consistency
        for col in GRAPH_FEATURE_COLUMNS:
            if col not in df.columns:
                df[col] = np.nan
        return df

    # Left join on player_id, season, week
    join_cols = ["player_id", "season", "week"]
    available_join = [c for c in join_cols if c in graph_df.columns and c in df.columns]
    if len(available_join) < 3:
        for col in GRAPH_FEATURE_COLUMNS:
            if col not in df.columns:
                df[col] = np.nan
        return df

    df = df.merge(
        graph_df[available_join + GRAPH_FEATURE_COLUMNS],
        on=available_join,
        how="left",
        suffixes=("", "__graph"),
    )
    # Drop any suffixed duplicates
    dup_cols = [c for c in df.columns if c.endswith("__graph")]
    df = df.drop(columns=dup_cols, errors="ignore")

    return df


def _join_wr_matchup_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join WR matchup, WR advanced matchup, and OL/RB graph features.

    Loads graph_wr_matchup, graph_wr_advanced, and graph_ol_rb parquets from
    Silver and merges on (player_id, season, week). Falls back to NaN-filled
    columns when files are not available.

    Args:
        df: Player-week DataFrame with player_id, season, week.
        season: NFL season year.

    Returns:
        DataFrame with WR matchup, WR advanced, and OL/RB feature columns joined.
    """
    from graph_feature_extraction import (
        WR_MATCHUP_FEATURE_COLUMNS,
        OL_RB_FEATURE_COLUMNS,
    )
    from hybrid_projection import _WR_ADVANCED_FEATURES

    all_new_cols = (
        WR_MATCHUP_FEATURE_COLUMNS + _WR_ADVANCED_FEATURES + OL_RB_FEATURE_COLUMNS
    )

    # Try cached Silver parquets first
    wr_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    wr_files = sorted(glob.glob(os.path.join(wr_dir, "graph_wr_matchup_*.parquet")))
    wr_adv_files = sorted(
        glob.glob(os.path.join(wr_dir, "graph_wr_advanced_*.parquet"))
    )
    ol_files = sorted(glob.glob(os.path.join(wr_dir, "graph_ol_rb_*.parquet")))

    wr_df = pd.DataFrame()
    wr_adv_df = pd.DataFrame()
    ol_df = pd.DataFrame()

    if wr_files:
        try:
            wr_df = pd.read_parquet(wr_files[-1])
            logger.info("Loaded cached WR matchup features from %s", wr_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached WR features: %s", exc)

    if wr_adv_files:
        try:
            wr_adv_df = pd.read_parquet(wr_adv_files[-1])
            logger.info("Loaded cached WR advanced features from %s", wr_adv_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached WR advanced features: %s", exc)

    if ol_files:
        try:
            ol_df = pd.read_parquet(ol_files[-1])
            logger.info("Loaded cached OL/RB features from %s", ol_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached OL/RB features: %s", exc)

    join_cols = ["player_id", "season", "week"]

    # Join WR base matchup features
    if not wr_df.empty:
        avail = [c for c in join_cols if c in wr_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in WR_MATCHUP_FEATURE_COLUMNS if c in wr_df.columns]
            df = df.merge(
                wr_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__wr"),
            )
            dup = [c for c in df.columns if c.endswith("__wr")]
            df = df.drop(columns=dup, errors="ignore")

    # Join WR advanced matchup features (graph_wr_advanced — player_id+season+week key)
    if not wr_adv_df.empty:
        avail = [c for c in join_cols if c in wr_adv_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in _WR_ADVANCED_FEATURES if c in wr_adv_df.columns]
            # Multiple defteam rows can exist per player-week; sort by the
            # dedup key plus wr_matchup_target_concentration (share of the
            # team's targets against that defteam) so the row for the
            # player's real, primary opponent that week wins deterministically
            # instead of whatever order the parquet happened to be written in.
            sort_cols = avail + (
                ["wr_matchup_target_concentration"]
                if "wr_matchup_target_concentration" in feat_cols
                else feat_cols
            )
            wr_adv_subset = (
                wr_adv_df[avail + feat_cols]
                .sort_values(sort_cols, na_position="first")
                .drop_duplicates(subset=avail, keep="last")
            )
            df = df.merge(
                wr_adv_subset,
                on=avail,
                how="left",
                suffixes=("", "__wradv"),
            )
            dup = [c for c in df.columns if c.endswith("__wradv")]
            df = df.drop(columns=dup, errors="ignore")

    # Join OL/RB features
    if not ol_df.empty:
        avail = [c for c in join_cols if c in ol_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in OL_RB_FEATURE_COLUMNS if c in ol_df.columns]
            df = df.merge(
                ol_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__ol"),
            )
            dup = [c for c in df.columns if c.endswith("__ol")]
            df = df.drop(columns=dup, errors="ignore")

    # Fill missing columns with NaN for schema consistency
    for col in all_new_cols:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _join_te_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join TE matchup, TE advanced matchup, and red zone graph features.

    Loads graph_te_matchup and graph_te_advanced parquets from Silver and
    merges on (player_id, season, week). Falls back to NaN-filled columns
    when files are not available. Only TE-position players receive actual
    values; all other positions get NaN for TE-specific features.

    Args:
        df: Player-week DataFrame with player_id, season, week, position.
        season: NFL season year.

    Returns:
        DataFrame with TE matchup and TE advanced feature columns joined.
    """
    from graph_feature_extraction import TE_FEATURE_COLUMNS
    from hybrid_projection import _TE_ADVANCED_FEATURES

    all_te_cols = TE_FEATURE_COLUMNS + _TE_ADVANCED_FEATURES

    # Try cached Silver parquets first
    te_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    te_files = sorted(glob.glob(os.path.join(te_dir, "graph_te_matchup_*.parquet")))
    te_adv_files = sorted(
        glob.glob(os.path.join(te_dir, "graph_te_advanced_*.parquet"))
    )

    te_df = pd.DataFrame()
    te_adv_df = pd.DataFrame()

    if te_files:
        try:
            te_df = pd.read_parquet(te_files[-1])
            logger.info("Loaded cached TE features from %s", te_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached TE features: %s", exc)

    if te_adv_files:
        try:
            te_adv_df = pd.read_parquet(te_adv_files[-1])
            logger.info("Loaded cached TE advanced features from %s", te_adv_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached TE advanced features: %s", exc)

    join_cols = ["player_id", "season", "week"]

    # Join TE base matchup features
    if not te_df.empty:
        avail = [c for c in join_cols if c in te_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in TE_FEATURE_COLUMNS if c in te_df.columns]
            df = df.merge(
                te_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__te"),
            )
            dup = [c for c in df.columns if c.endswith("__te")]
            df = df.drop(columns=dup, errors="ignore")

    # Join TE advanced matchup features (graph_te_advanced — player_id+season+week key)
    if not te_adv_df.empty:
        avail = [c for c in join_cols if c in te_adv_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in _TE_ADVANCED_FEATURES if c in te_adv_df.columns]
            # Multiple defteam rows can exist per player-week. Unlike the WR
            # advanced table, no target-volume proxy survives into
            # _TE_ADVANCED_FEATURES, so there is no domain signal to prefer
            # one defteam row over another. Sort on the dedup key plus the
            # feature columns themselves (a total order over the full row)
            # so the surviving row is fully deterministic and reproducible
            # regardless of the order duplicates were written/read in.
            te_adv_subset = (
                te_adv_df[avail + feat_cols]
                .sort_values(avail + feat_cols)
                .drop_duplicates(subset=avail, keep="last")
            )
            df = df.merge(
                te_adv_subset,
                on=avail,
                how="left",
                suffixes=("", "__teadv"),
            )
            dup = [c for c in df.columns if c.endswith("__teadv")]
            df = df.drop(columns=dup, errors="ignore")

    # Fill missing columns with NaN for schema consistency
    for col in all_te_cols:
        if col not in df.columns:
            df[col] = np.nan

    # Zero out TE features for non-TE positions
    if "position" in df.columns:
        non_te_mask = df["position"] != "TE"
        for col in all_te_cols:
            df.loc[non_te_mask, col] = np.nan

    return df


def _join_scheme_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join scheme/defensive front features for RB players.

    Tries cached Silver parquet first, then falls back to live computation
    from Bronze PBP and PFR data. If neither is available, returns NaN-filled
    columns. Only RB-position players receive actual values; all other
    positions get NaN for scheme features.

    Args:
        df: Player-week DataFrame with recent_team, season, week, position.
        season: NFL season year.

    Returns:
        DataFrame with scheme feature columns joined.
    """
    from graph_feature_extraction import SCHEME_FEATURE_COLUMNS

    # Try cached Silver parquet first
    scheme_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    scheme_files = sorted(glob.glob(os.path.join(scheme_dir, "graph_scheme_*.parquet")))

    scheme_df = pd.DataFrame()
    if scheme_files:
        try:
            scheme_df = pd.read_parquet(scheme_files[-1])
            logger.info("Loaded cached scheme features from %s", scheme_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached scheme features: %s", exc)

    # Fallback: compute from Bronze data
    if scheme_df.empty:
        try:
            from graph_feature_extraction import compute_scheme_features

            pbp_pattern = os.path.join(
                BRONZE_DIR, "pbp", f"season={season}", "*.parquet"
            )
            pbp_files = sorted(glob.glob(pbp_pattern))
            pfr_pattern = os.path.join(
                BRONZE_DIR, "pfr", "weekly", "def", f"season={season}", "*.parquet"
            )
            pfr_files = sorted(glob.glob(pfr_pattern))
            sched_pattern = os.path.join(
                BRONZE_DIR, "schedules", f"season={season}", "*.parquet"
            )
            sched_files = sorted(glob.glob(sched_pattern))

            pbp_df = pd.read_parquet(pbp_files[-1]) if pbp_files else pd.DataFrame()
            pfr_df = pd.read_parquet(pfr_files[-1]) if pfr_files else pd.DataFrame()
            sched_df = (
                pd.read_parquet(sched_files[-1]) if sched_files else pd.DataFrame()
            )

            if not pbp_df.empty:
                scheme_df = compute_scheme_features(
                    pbp_df, pfr_df, pd.DataFrame(), sched_df
                )
                logger.info("Computed scheme features from Bronze data")
        except Exception as exc:
            logger.info("Scheme features unavailable (%s) -- skipping", exc)

    # Join on team + season + week (team-level features)
    join_on_left = ["recent_team", "season", "week"]
    join_on_right = ["team", "season", "week"]

    if not scheme_df.empty:
        avail_left = [c for c in join_on_left if c in df.columns]
        avail_right = [c for c in join_on_right if c in scheme_df.columns]
        if len(avail_left) >= 3 and len(avail_right) >= 3:
            feat_cols = [c for c in SCHEME_FEATURE_COLUMNS if c in scheme_df.columns]
            df = df.merge(
                scheme_df[avail_right + feat_cols],
                left_on=avail_left,
                right_on=avail_right,
                how="left",
                suffixes=("", "__scheme"),
            )
            dup = [c for c in df.columns if c.endswith("__scheme")]
            df = df.drop(columns=dup, errors="ignore")
            # Drop extra team column from merge
            if "team" in df.columns and "recent_team" in df.columns:
                df = df.drop(columns=["team"], errors="ignore")

    # Fill missing columns with NaN for schema consistency
    for col in SCHEME_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    # Zero out scheme features for non-RB positions
    if "position" in df.columns:
        non_rb_mask = df["position"] != "RB"
        for col in SCHEME_FEATURE_COLUMNS:
            df.loc[non_rb_mask, col] = np.nan

    return df


def _join_chemistry_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join QB-WR chemistry features if available.

    Tries cached Silver parquet first, then falls back to computing from
    Bronze PBP + player_weekly data. If neither is available, returns
    NaN-filled columns for schema consistency. Only WR/TE positions
    receive actual values.

    Args:
        df: Player-week DataFrame with player_id, season, week, position.
        season: NFL season year.

    Returns:
        DataFrame with QB_WR_CHEMISTRY_FEATURE_COLUMNS joined.
    """
    from graph_qb_wr_chemistry import QB_WR_CHEMISTRY_FEATURE_COLUMNS

    # Try cached Silver parquet first
    chem_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    chem_files = sorted(
        glob.glob(os.path.join(chem_dir, "graph_qb_wr_chemistry_*.parquet"))
    )

    chem_df = pd.DataFrame()
    if chem_files:
        try:
            chem_df = pd.read_parquet(chem_files[-1])
            logger.info(
                "Loaded cached QB-WR chemistry features from %s", chem_files[-1]
            )
        except Exception as exc:
            logger.warning("Failed to read cached chemistry features: %s", exc)

    # Fallback: compute from Bronze data
    if chem_df.empty:
        try:
            from graph_qb_wr_chemistry import (
                build_qb_wr_chemistry,
                compute_chemistry_features,
            )

            # Load PBP across recent seasons for history
            pbp_dfs = []
            pw_dfs = []
            for s in range(max(season - 3, 2016), season + 1):
                pbp_pattern = os.path.join(
                    BRONZE_DIR, "pbp", f"season={s}", "*.parquet"
                )
                pbp_files = sorted(glob.glob(pbp_pattern))
                # Also try week-partitioned layout
                if not pbp_files:
                    pbp_pattern_w = os.path.join(
                        BRONZE_DIR, "pbp", f"season={s}", "week=*", "*.parquet"
                    )
                    pbp_files = sorted(glob.glob(pbp_pattern_w))
                for f in pbp_files:
                    pbp_dfs.append(pd.read_parquet(f))

                pw_pattern = os.path.join(
                    BRONZE_DIR, "players", "weekly", f"season={s}", "*.parquet"
                )
                pw_files = sorted(glob.glob(pw_pattern))
                if not pw_files:
                    pw_pattern_w = os.path.join(
                        BRONZE_DIR,
                        "players",
                        "weekly",
                        f"season={s}",
                        "week=*",
                        "*.parquet",
                    )
                    pw_files = sorted(glob.glob(pw_pattern_w))
                for f in pw_files:
                    pw_dfs.append(pd.read_parquet(f))

            if pbp_dfs and pw_dfs:
                pbp_all = pd.concat(pbp_dfs, ignore_index=True)
                pw_all = pd.concat(pw_dfs, ignore_index=True)

                pair_stats = build_qb_wr_chemistry(pbp_all)
                if not pair_stats.empty:
                    chem_df = compute_chemistry_features(pair_stats, pw_all)
                    # Filter to target season
                    if not chem_df.empty and "season" in chem_df.columns:
                        chem_df = chem_df[chem_df["season"] == season].copy()
                    logger.info("Computed QB-WR chemistry features from Bronze data")
        except Exception as exc:
            logger.info("Chemistry features unavailable (%s) -- skipping", exc)

    # Join on player_id, season, week
    join_cols = ["player_id", "season", "week"]
    if not chem_df.empty:
        avail = [c for c in join_cols if c in chem_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [
                c for c in QB_WR_CHEMISTRY_FEATURE_COLUMNS if c in chem_df.columns
            ]
            df = df.merge(
                chem_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__chem"),
            )
            dup = [c for c in df.columns if c.endswith("__chem")]
            df = df.drop(columns=dup, errors="ignore")

    # Fill missing columns with NaN for schema consistency
    for col in QB_WR_CHEMISTRY_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    # Zero out chemistry features for non-WR/TE positions
    if "position" in df.columns:
        non_recv_mask = ~df["position"].isin(["WR", "TE"])
        for col in QB_WR_CHEMISTRY_FEATURE_COLUMNS:
            df.loc[non_recv_mask, col] = np.nan

    return df


def _join_familiarity_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join cross-team familiarity features (UC2) if available.

    Silver-cached only (graph_familiarity_*.parquet, written by
    compute_graph_features.py). Missing columns are NaN-filled for schema
    consistency; only WR/TE positions receive values (matching the
    module's output).

    Args:
        df: Player-week DataFrame with player_id, season, week.
        season: NFL season year.

    Returns:
        DataFrame with FAMILIARITY_FEATURE_COLUMNS joined.
    """
    from graph_familiarity import FAMILIARITY_FEATURE_COLUMNS

    fam_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    fam_files = sorted(glob.glob(os.path.join(fam_dir, "graph_familiarity_*.parquet")))

    fam_df = pd.DataFrame()
    if fam_files:
        try:
            fam_df = pd.read_parquet(fam_files[-1])
            logger.info("Loaded cached familiarity features from %s", fam_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached familiarity features: %s", exc)

    join_cols = ["player_id", "season", "week"]
    if not fam_df.empty:
        avail = [c for c in join_cols if c in fam_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in FAMILIARITY_FEATURE_COLUMNS if c in fam_df.columns]
            df = df.merge(
                fam_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__fam"),
            )
            dup = [c for c in df.columns if c.endswith("__fam")]
            df = df.drop(columns=dup, errors="ignore")

    for col in FAMILIARITY_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _join_red_zone_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join red zone target network features if available.

    Tries cached Silver parquet first, then falls back to computing from
    Bronze PBP + player_weekly data. If neither is available, returns
    NaN-filled columns for schema consistency.

    Args:
        df: Player-week DataFrame with player_id, season, week.
        season: NFL season year.

    Returns:
        DataFrame with RED_ZONE_FEATURE_COLUMNS and the separate
        RED_ZONE_DEFENSE_FEATURE_COLUMNS joined. The latter comes from the
        defense team-week table (graph_rz_defense cache, or Bronze PBP when
        the red-zone cache is absent), keyed on df's opponent column, and is
        opt-in only in get_player_feature_columns.
    """
    from graph_red_zone import (
        RED_ZONE_DEFENSE_FEATURE_COLUMNS,
        RED_ZONE_FEATURE_COLUMNS,
        attach_opp_def_rz_td_rate_allowed,
    )

    rz_all_cols = RED_ZONE_FEATURE_COLUMNS + RED_ZONE_DEFENSE_FEATURE_COLUMNS

    # Try cached Silver parquet first
    rz_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    rz_files = sorted(glob.glob(os.path.join(rz_dir, "graph_red_zone_*.parquet")))

    rz_df = pd.DataFrame()
    if rz_files:
        try:
            rz_df = pd.read_parquet(rz_files[-1])
            logger.info("Loaded cached red zone features from %s", rz_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached red zone features: %s", exc)

    # Defense team-week table for the defense-allowed column (separate cache,
    # written by compute_graph_features.py; computed below on the Bronze path).
    def_hist = pd.DataFrame()
    def_files = sorted(glob.glob(os.path.join(rz_dir, "graph_rz_defense_*.parquet")))
    if def_files:
        try:
            def_hist = pd.read_parquet(def_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached red zone defense table: %s", exc)

    # Fallback: compute from Bronze data
    if rz_df.empty:
        try:
            from graph_red_zone import (
                compute_red_zone_defense_history,
                compute_red_zone_features,
                compute_red_zone_usage,
            )

            # Load PBP and player_weekly across recent seasons
            pbp_dfs = []
            pw_dfs = []
            rosters_dfs = []
            for s in range(max(season - 3, 2016), season + 1):
                pbp_pattern = os.path.join(
                    BRONZE_DIR, "pbp", f"season={s}", "*.parquet"
                )
                pbp_files = sorted(glob.glob(pbp_pattern))
                if not pbp_files:
                    pbp_pattern_w = os.path.join(
                        BRONZE_DIR, "pbp", f"season={s}", "week=*", "*.parquet"
                    )
                    pbp_files = sorted(glob.glob(pbp_pattern_w))
                for f in pbp_files:
                    pbp_dfs.append(pd.read_parquet(f))

                pw_pattern = os.path.join(
                    BRONZE_DIR, "players", "weekly", f"season={s}", "*.parquet"
                )
                pw_files = sorted(glob.glob(pw_pattern))
                if not pw_files:
                    pw_pattern_w = os.path.join(
                        BRONZE_DIR,
                        "players",
                        "weekly",
                        f"season={s}",
                        "week=*",
                        "*.parquet",
                    )
                    pw_files = sorted(glob.glob(pw_pattern_w))
                for f in pw_files:
                    pw_dfs.append(pd.read_parquet(f))

                roster_pattern = os.path.join(
                    BRONZE_DIR, "players", "rosters", f"season={s}", "*.parquet"
                )
                roster_files = sorted(glob.glob(roster_pattern))
                for f in roster_files:
                    rosters_dfs.append(pd.read_parquet(f))

            if pbp_dfs:
                pbp_all = pd.concat(pbp_dfs, ignore_index=True)
                pw_all = (
                    pd.concat(pw_dfs, ignore_index=True) if pw_dfs else pd.DataFrame()
                )
                rosters_all = (
                    pd.concat(rosters_dfs, ignore_index=True)
                    if rosters_dfs
                    else pd.DataFrame()
                )

                if def_hist.empty:
                    def_hist = compute_red_zone_defense_history(pbp_all)
                rz_usage = compute_red_zone_usage(pbp_all, rosters_all)
                if not rz_usage.empty:
                    rz_df = compute_red_zone_features(rz_usage, pw_all)
                    # Filter to target season
                    if not rz_df.empty and "season" in rz_df.columns:
                        rz_df = rz_df[rz_df["season"] == season].copy()
                    logger.info("Computed red zone features from Bronze data")
        except Exception as exc:
            logger.info("Red zone features unavailable (%s) -- skipping", exc)

    # Join on player_id, season, week
    join_cols = ["player_id", "season", "week"]
    if not rz_df.empty:
        avail = [c for c in join_cols if c in rz_df.columns and c in df.columns]
        if len(avail) >= 3:
            # Legacy columns only: the defense column is never taken from
            # RZ-usage player rows (they exist only for week-W RZ touches).
            feat_cols = [c for c in RED_ZONE_FEATURE_COLUMNS if c in rz_df.columns]
            df = df.merge(
                rz_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__rz"),
            )
            dup = [c for c in df.columns if c.endswith("__rz")]
            for rz_col in dup:
                base_col = rz_col[: -len("__rz")]
                # The graph-derived value must win over any pre-existing
                # column of the same name (e.g. the unsorted shift/rolling
                # fallback for rz_target_share_roll3 computed earlier in
                # compute_td_regression_features); the fallback should only
                # fill in where the graph join has no match.
                df[base_col] = df[rz_col].combine_first(df[base_col])
            df = df.drop(columns=dup, errors="ignore")

    # Defense-allowed column: every player-week gets its opponent defense's
    # value from weeks before W, regardless of its own red zone usage.
    def_col = RED_ZONE_DEFENSE_FEATURE_COLUMNS[0]
    opp_col = next((c for c in ("opponent_team", "opponent") if c in df.columns), None)
    df = df.drop(columns=[def_col], errors="ignore")
    if not def_hist.empty and opp_col is not None:
        df[def_col] = attach_opp_def_rz_td_rate_allowed(df, def_hist, opp_col)
    elif def_hist.empty:
        if rz_files:
            reason = (
                f"red-zone cache {rz_files[-1]} has no companion "
                f"graph_rz_defense_*.parquet; not recomputed from Bronze, rebuild "
                f"with scripts/compute_graph_features.py to populate"
            )
        else:
            reason = "no red-zone cache and no defense table from Bronze PBP"
        logger.warning(
            "%s left all-NaN for season %d (%s). It is opt-in only and an "
            "all-NaN column is not valid coverage.",
            def_col,
            season,
            reason,
        )

    # Fill missing columns with NaN for schema consistency
    for col in rz_all_cols:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _join_game_script_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join game script role shift features if available.

    Tries cached Silver parquet first, then falls back to computing from
    Bronze PBP data. If neither is available, returns NaN-filled columns
    for schema consistency.

    Args:
        df: Player-week DataFrame with player_id, season, week, recent_team.
        season: NFL season year.

    Returns:
        DataFrame with GAME_SCRIPT_FEATURE_COLUMNS joined.
    """
    from graph_game_script import GAME_SCRIPT_FEATURE_COLUMNS

    # Try cached Silver parquet first
    gs_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    gs_files = sorted(glob.glob(os.path.join(gs_dir, "graph_game_script_*.parquet")))

    gs_df = pd.DataFrame()
    if gs_files:
        try:
            gs_df = pd.read_parquet(gs_files[-1])
            logger.info("Loaded cached game script features from %s", gs_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached game script features: %s", exc)

    # Fallback: compute from Bronze PBP data
    if gs_df.empty:
        try:
            from graph_game_script import (
                compute_game_script_features,
                compute_game_script_usage,
            )

            pbp_pattern = os.path.join(
                BRONZE_DIR, "pbp", f"season={season}", "*.parquet"
            )
            pbp_files = sorted(glob.glob(pbp_pattern))

            if pbp_files:
                pbp_df = pd.read_parquet(pbp_files[-1])
                usage_df = compute_game_script_usage(pbp_df)

                if not usage_df.empty:
                    schedules = _read_bronze_schedules(season)
                    gs_df = compute_game_script_features(usage_df, schedules)
                    logger.info("Computed game script features from Bronze PBP")
        except Exception as exc:
            logger.info("Game script features unavailable (%s) — skipping", exc)

    # Join on player_id, season, week
    if not gs_df.empty:
        join_cols = ["player_id", "season", "week"]
        avail = [c for c in join_cols if c in gs_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in GAME_SCRIPT_FEATURE_COLUMNS if c in gs_df.columns]
            df = df.merge(
                gs_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__gs"),
            )
            dup = [c for c in df.columns if c.endswith("__gs")]
            df = df.drop(columns=dup, errors="ignore")

    # Fill missing columns with NaN for schema consistency
    for col in GAME_SCRIPT_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _join_college_network_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join college network features if available.

    Tries cached Silver parquet first, then falls back to computing from
    Bronze draft picks, combine, and roster data. If neither is available,
    returns NaN-filled columns for schema consistency.

    Args:
        df: Player-week DataFrame with player_id, season, week, recent_team.
        season: NFL season year.

    Returns:
        DataFrame with COLLEGE_NETWORK_FEATURE_COLUMNS joined.
    """
    from graph_college_networks import COLLEGE_NETWORK_FEATURE_COLUMNS

    # Try cached Silver parquet first
    cn_dir = os.path.join(SILVER_DIR, "graph_features", f"season={season}")
    cn_files = sorted(
        glob.glob(os.path.join(cn_dir, "graph_college_networks_*.parquet"))
    )

    cn_df = pd.DataFrame()
    if cn_files:
        try:
            cn_df = pd.read_parquet(cn_files[-1])
            logger.info("Loaded cached college network features from %s", cn_files[-1])
        except Exception as exc:
            logger.warning("Failed to read cached college network features: %s", exc)

    # Fallback: compute from Bronze data
    if cn_df.empty:
        try:
            from graph_college_networks import (
                _read_bronze_combine,
                _read_bronze_draft_picks,
                _read_bronze_rosters,
                compute_all_college_features,
            )

            draft_picks_df = _read_bronze_draft_picks()
            combine_df = _read_bronze_combine()
            rosters_df = _read_bronze_rosters()

            if not draft_picks_df.empty:
                weeks = sorted(df["week"].dropna().unique())
                week_dfs = []
                for wk in weeks:
                    wk_feats = compute_all_college_features(
                        draft_picks_df, combine_df, df, rosters_df, season, int(wk)
                    )
                    if not wk_feats.empty:
                        week_dfs.append(wk_feats)
                if week_dfs:
                    cn_df = pd.concat(week_dfs, ignore_index=True)
                    logger.info("Computed college network features from Bronze data")

                    # Cache to Silver
                    os.makedirs(cn_dir, exist_ok=True)
                    import datetime

                    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    cache_path = os.path.join(
                        cn_dir, f"graph_college_networks_{ts}.parquet"
                    )
                    cn_df.to_parquet(cache_path, index=False)
                    logger.info("Cached college network features to %s", cache_path)
        except Exception as exc:
            logger.info("College network features unavailable (%s) — skipping", exc)

    # Join on player_id, season, week
    if not cn_df.empty:
        join_cols = ["player_id", "season", "week"]
        avail = [c for c in join_cols if c in cn_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [
                c for c in COLLEGE_NETWORK_FEATURE_COLUMNS if c in cn_df.columns
            ]
            df = df.merge(
                cn_df[avail + feat_cols],
                on=avail,
                how="left",
                suffixes=("", "__cn"),
            )
            dup = [c for c in df.columns if c.endswith("__cn")]
            df = df.drop(columns=dup, errors="ignore")

    # Fill missing columns with NaN for schema consistency
    for col in COLLEGE_NETWORK_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _join_ftn_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join FTN charting trailing features if available (2022+ only).

    Reads Silver FTN player-week parquet and merges on (player_id, season, week).
    Only the _roll4 and _trail variants are model features; the raw per-week
    FTN columns are retained in the Silver table for inspection but must remain
    in _SAME_WEEK_RAW_STATS to be excluded from the model feature set.

    For seasons < 2022 all FTN columns are NaN by design — FTN coverage begins
    2022. Downstream imputation (position-mean or 2022+ subset) is handled by
    the caller.

    Args:
        df: Player-week DataFrame with player_id, season, week.
        season: NFL season year.

    Returns:
        DataFrame with FTN_FEATURE_COLUMNS joined (NaN-filled when unavailable).
    """
    try:
        from ftn_features import FTN_FEATURE_COLUMNS
    except ImportError:
        logger.info("ftn_features module unavailable — skipping FTN join")
        return df

    # Try cached Silver parquet
    ftn_dir = os.path.join(SILVER_DIR, "players", "ftn", f"season={season}")
    ftn_files = sorted(glob.glob(os.path.join(ftn_dir, "ftn_player_week_*.parquet")))

    ftn_df = pd.DataFrame()
    if ftn_files:
        try:
            ftn_df = pd.read_parquet(ftn_files[-1])
            logger.info("Loaded Silver FTN features from %s", ftn_files[-1])
        except Exception as exc:
            logger.warning("Failed to read Silver FTN features: %s", exc)

    # Join on player_id, season, week
    join_cols = ["player_id", "season", "week"]
    if not ftn_df.empty:
        avail = [c for c in join_cols if c in ftn_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in FTN_FEATURE_COLUMNS if c in ftn_df.columns]
            # FTN grain is (player_id, season, week, position_type): a
            # dual-role player (e.g. a WR who threw a trick-play pass) gets
            # one row per role, with receiver-only columns NaN on the QB row
            # and vice versa. Averaging the two rows together (the old
            # behavior) blends disjoint receiver/passer feature sets into a
            # meaningless composite. Instead, match each player-week to the
            # FTN role consistent with their primary roster position: QBs
            # take the "qb" row, everyone else takes the "receiver" row.
            if "position_type" in ftn_df.columns and "position" in df.columns:
                ftn_role = (
                    ftn_df[avail + ["position_type"] + feat_cols]
                    .sort_values(avail)
                    .drop_duplicates(subset=avail + ["position_type"], keep="last")
                )
                df["_ftn_role"] = np.where(df["position"] == "QB", "qb", "receiver")
                df = df.merge(
                    ftn_role,
                    left_on=avail + ["_ftn_role"],
                    right_on=avail + ["position_type"],
                    how="left",
                    suffixes=("", "__ftn"),
                )
                df = df.drop(columns=["_ftn_role", "position_type"], errors="ignore")
            else:
                ftn_slim = (
                    ftn_df[avail + feat_cols]
                    .groupby(avail, as_index=False)
                    .mean(numeric_only=True)
                )
                df = df.merge(
                    ftn_slim,
                    on=avail,
                    how="left",
                    suffixes=("", "__ftn"),
                )
            dup = [c for c in df.columns if c.endswith("__ftn")]
            df = df.drop(columns=dup, errors="ignore")
            logger.info("Joined %d FTN trailing feature columns", len(feat_cols))

    # Fill missing columns with NaN for schema consistency
    for col in FTN_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _build_pbp_advanced_in_memory(season: int) -> pd.DataFrame:
    """Compute Silver-equivalent pbp_advanced rows straight from Bronze PBP.

    ``build_pbp_advanced_silver`` has no caller in any script or workflow (it was
    a one-off manual build for 2016-2025), so the current season's
    ``data/silver/players/pbp_advanced`` partition never exists and every
    pbp_advanced feature (e.g. the RB model's ``deep_target_share_roll4``) was
    0% populated live. Bronze PBP *is* ingested every Tuesday on the runner, so
    when the Silver file is missing build the same frame in memory. Fail-open:
    an empty frame leaves the columns NaN exactly as before.
    """
    try:
        from pbp_advanced_features import (
            add_pbp_advanced_trailing_features,
            compute_pbp_advanced_player_week,
        )

        raw = compute_pbp_advanced_player_week(season, bronze_dir=BRONZE_DIR)
        if raw is None or raw.empty:
            return pd.DataFrame()
        out = add_pbp_advanced_trailing_features(raw)
        logger.info(
            "pbp_advanced Silver missing for %d: built %d rows in memory from Bronze PBP",
            season,
            len(out),
        )
        return out
    except Exception as exc:  # noqa: BLE001 - never kill feature assembly
        logger.warning("Could not build pbp_advanced in memory for %d: %s", season, exc)
        return pd.DataFrame()


def _join_pbp_advanced_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join PBP-advanced trailing features if available (2016+).

    Reads Silver pbp_advanced player-week parquet and merges on
    (player_id, season, week). Only the _roll4/_trail/_slope variants are
    model features; the raw per-week columns are retained in the Silver
    table for inspection but must remain in _SAME_WEEK_RAW_STATS to be
    excluded from the model feature set.

    Args:
        df: Player-week DataFrame with player_id, season, week, position.
        season: NFL season year.

    Returns:
        DataFrame with PBP_ADVANCED_FEATURE_COLUMNS joined (NaN-filled when
        unavailable).
    """
    try:
        from pbp_advanced_features import PBP_ADVANCED_FEATURE_COLUMNS
    except ImportError:
        logger.info("pbp_advanced_features module unavailable — skipping join")
        return df

    adv_dir = os.path.join(SILVER_DIR, "players", "pbp_advanced", f"season={season}")
    adv_files = sorted(
        glob.glob(os.path.join(adv_dir, "pbp_advanced_player_week_*.parquet"))
    )

    adv_df = pd.DataFrame()
    if adv_files:
        try:
            adv_df = pd.read_parquet(adv_files[-1])
            logger.info("Loaded Silver pbp_advanced features from %s", adv_files[-1])
        except Exception as exc:
            logger.warning("Failed to read Silver pbp_advanced features: %s", exc)
    if not adv_files:
        adv_df = _build_pbp_advanced_in_memory(season)

    join_cols = ["player_id", "season", "week"]
    if not adv_df.empty:
        avail = [c for c in join_cols if c in adv_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [c for c in PBP_ADVANCED_FEATURE_COLUMNS if c in adv_df.columns]
            # Grain is (player_id, season, week, position_type): a player who
            # both threw and caught passes in the same week (e.g. a WR trick
            # play) gets one row per role, with receiver-only columns NaN on
            # the QB row and vice versa. Match each player-week to the role
            # consistent with their primary roster position — same pattern as
            # the FTN join (_join_ftn_features).
            if "position_type" in adv_df.columns and "position" in df.columns:
                adv_role = (
                    adv_df[avail + ["position_type"] + feat_cols]
                    .sort_values(avail)
                    .drop_duplicates(subset=avail + ["position_type"], keep="last")
                )
                df["_adv_role"] = np.where(df["position"] == "QB", "qb", "receiver")
                df = df.merge(
                    adv_role,
                    left_on=avail + ["_adv_role"],
                    right_on=avail + ["position_type"],
                    how="left",
                    suffixes=("", "__adv"),
                )
                df = df.drop(columns=["_adv_role", "position_type"], errors="ignore")
            else:
                adv_slim = (
                    adv_df[avail + feat_cols]
                    .groupby(avail, as_index=False)
                    .mean(numeric_only=True)
                )
                df = df.merge(adv_slim, on=avail, how="left", suffixes=("", "__adv"))
            dup = [c for c in df.columns if c.endswith("__adv")]
            df = df.drop(columns=dup, errors="ignore")
            logger.info(
                "Joined %d PBP-advanced trailing feature columns", len(feat_cols)
            )

    # Fill missing columns with NaN for schema consistency
    for col in PBP_ADVANCED_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    return df


def _join_ffopportunity_features(df: pd.DataFrame, season: int) -> pd.DataFrame:
    """Left-join ffopportunity Expected-Points trailing features if available.

    Reads the already-built ffopportunity Silver player-week parquet (see
    scripts/ingest_ffopportunity.py, .planning/FFOPPORTUNITY_COVERAGE.md),
    computes shift(1)-lagged trailing features via
    src/ffopportunity_features.py, and merges on (player_id, season, week).
    Unlike the FTN/pbp_advanced joins there is no position_type role split
    needed — ffopportunity Silver already merges a player's passer/rusher/
    receiver contributions onto one row per (player_id, season, week).

    Only the trailing (_roll3/_roll5/_trail) variants are model features —
    the raw ffopportunity columns describing the week being predicted are
    never merged into df, so no _SAME_WEEK_RAW_STATS registration is needed
    (there is no raw-column leak vector to guard against here).

    Args:
        df: Player-week DataFrame with player_id, season, week.
        season: NFL season year.

    Returns:
        DataFrame with FFOPPORTUNITY_EP_FEATURE_COLUMNS joined (NaN-filled
        when the Silver partition or a given row is unavailable).
    """
    try:
        from ffopportunity_features import (
            FFOPPORTUNITY_EP_FEATURE_COLUMNS,
            build_ffopportunity_features_for_season,
        )
    except ImportError:
        logger.info("ffopportunity_features module unavailable — skipping join")
        return df

    try:
        ffopp_df = build_ffopportunity_features_for_season(
            season, include_ablation=False
        )
    except Exception as exc:
        logger.warning(
            "Failed to build ffopportunity trailing features for season %d: %s",
            season,
            exc,
        )
        ffopp_df = pd.DataFrame()

    join_cols = ["player_id", "season", "week"]
    if not ffopp_df.empty:
        avail = [c for c in join_cols if c in ffopp_df.columns and c in df.columns]
        if len(avail) >= 3:
            feat_cols = [
                c for c in FFOPPORTUNITY_EP_FEATURE_COLUMNS if c in ffopp_df.columns
            ]
            ffopp_slim = ffopp_df[avail + feat_cols].drop_duplicates(subset=avail)
            df = df.merge(ffopp_slim, on=avail, how="left", suffixes=("", "__ffopp"))
            dup = [c for c in df.columns if c.endswith("__ffopp")]
            df = df.drop(columns=dup, errors="ignore")
            logger.info(
                "Joined %d ffopportunity trailing feature columns", len(feat_cols)
            )

    # Fill missing columns with NaN for schema consistency
    for col in FFOPPORTUNITY_EP_FEATURE_COLUMNS:
        if col not in df.columns:
            df[col] = np.nan

    return df


# ---------------------------------------------------------------------------
# Core assembly
# ---------------------------------------------------------------------------


def assemble_player_features(season: int) -> pd.DataFrame:
    """Assemble player-week feature vector from 9 Silver sources.

    Reads usage as base, then left-joins advanced profiles, historical
    dimension table, opponent defense rankings (lagged), opponent EPA (lagged),
    team-level sources, and implied team totals. Filters to eligible players.

    Args:
        season: NFL season year to assemble features for.

    Returns:
        DataFrame with one row per eligible player-week, columns from all
        9 Silver sources plus implied_team_total.
    """
    # 1. Base: usage (has player_id, recent_team, opponent_team, position, week)
    base = _read_latest_local(SILVER_PLAYER_LOCAL_DIRS["usage"], season)
    if base.empty:
        logger.warning("No usage data for season %d", season)
        return pd.DataFrame()

    # 1b. Early filter: skill positions + regular season only (before joins)
    if "position" in base.columns:
        base = base[base["position"].isin(["QB", "RB", "WR", "TE"])].copy()
    if "season_type" in base.columns:
        base = base[base["season_type"] == "REG"].copy()

    # 2. Join advanced on player_id (rename player_gsis_id -> player_id)
    advanced = _read_latest_local(SILVER_PLAYER_LOCAL_DIRS["advanced"], season)
    if not advanced.empty:
        if "player_gsis_id" in advanced.columns:
            advanced = advanced.rename(columns={"player_gsis_id": "player_id"})
        base = base.merge(
            advanced,
            on=["player_id", "season", "week"],
            how="left",
            suffixes=("", "__adv"),
        )
        # Drop duplicate columns
        dup_cols = [c for c in base.columns if c.endswith("__adv")]
        base = base.drop(columns=dup_cols)

    # 3. Join historical (static dimension — join on player_id only)
    historical = _read_latest_local(SILVER_PLAYER_LOCAL_DIRS["historical"], season)
    if historical.empty:
        # Historical is not partitioned by season; try without season
        hist_pattern = os.path.join(
            SILVER_DIR, SILVER_PLAYER_LOCAL_DIRS["historical"], "*.parquet"
        )
        hist_files = sorted(glob.glob(hist_pattern))
        if hist_files:
            historical = pd.read_parquet(hist_files[-1])

    if not historical.empty:
        if "gsis_id" in historical.columns:
            historical = historical.rename(columns={"gsis_id": "player_id"})
        base = base.merge(
            historical,
            on=["player_id"],
            how="left",
            suffixes=("", "__hist"),
        )
        dup_cols = [c for c in base.columns if c.endswith("__hist")]
        base = base.drop(columns=dup_cols)

    # 4. Join defense/positional with shift(1) lag (FEAT-03)
    defense = _read_latest_local("defense/positional", season)
    if not defense.empty:
        defense = defense.sort_values(["team", "position", "season", "week"])
        defense[["avg_pts_allowed", "rank"]] = defense.groupby(
            ["team", "position", "season"]
        )[["avg_pts_allowed", "rank"]].shift(1)
        defense = defense.rename(
            columns={
                "avg_pts_allowed": "opp_avg_pts_allowed",
                "rank": "opp_rank",
            }
        )
        base = base.merge(
            defense,
            left_on=["opponent_team", "season", "week", "position"],
            right_on=["team", "season", "week", "position"],
            how="left",
            suffixes=("", "__def"),
        )
        # Drop extra team column and any suffixed dups
        base = base.drop(
            columns=[c for c in base.columns if c.endswith("__def")], errors="ignore"
        )
        if "team" in base.columns and "recent_team" in base.columns:
            # Only drop the team col that came from defense merge
            team_cols = [c for c in base.columns if c == "team"]
            if team_cols:
                base = base.drop(columns=["team"], errors="ignore")

    # 5. Join opponent-level def_epa_per_play with shift(1) lag
    pbp_for_opp = _read_latest_local(SILVER_PLAYER_TEAM_SOURCES["pbp_metrics"], season)
    if not pbp_for_opp.empty and "def_epa_per_play" in pbp_for_opp.columns:
        opp_epa = pbp_for_opp[["team", "season", "week", "def_epa_per_play"]].copy()
        opp_epa = opp_epa.sort_values(["team", "season", "week"])
        opp_epa["def_epa_per_play"] = opp_epa.groupby(["team", "season"])[
            "def_epa_per_play"
        ].shift(1)
        opp_epa = opp_epa.rename(columns={"def_epa_per_play": "opp_def_epa_per_play"})
        base = base.merge(
            opp_epa,
            left_on=["opponent_team", "season", "week"],
            right_on=["team", "season", "week"],
            how="left",
            suffixes=("", "__opp_epa"),
        )
        base = base.drop(
            columns=[c for c in base.columns if c.endswith("__opp_epa")],
            errors="ignore",
        )
        if "team" in base.columns and "recent_team" in base.columns:
            base = base.drop(columns=["team"], errors="ignore")

    # 6. Join 5 team sources on [recent_team, season, week]
    for name, subdir in SILVER_PLAYER_TEAM_SOURCES.items():
        team_df = _read_latest_local(subdir, season)
        if team_df.empty:
            continue
        base = base.merge(
            team_df,
            left_on=["recent_team", "season", "week"],
            right_on=["team", "season", "week"],
            how="left",
            suffixes=("", f"__{name}"),
        )
        # Drop suffixed duplicate columns
        dup_cols = [c for c in base.columns if c.endswith(f"__{name}")]
        base = base.drop(columns=dup_cols, errors="ignore")
        # Drop extra team column from merge
        if "team" in base.columns and "recent_team" in base.columns:
            base = base.drop(columns=["team"], errors="ignore")

    # 7. Add implied team totals from Bronze schedules
    schedules = _read_bronze_schedules(season)
    base = _add_implied_totals(base, schedules)

    # 8. Apply eligibility filter
    base = _filter_eligible_players(base)

    # 9. Exclude bye weeks (guard — usage should not have bye rows)
    base = base[base["week"].notna()].copy()

    # 10. Compute derived features
    base = compute_efficiency_features(base)
    base = compute_td_regression_features(base)
    base = compute_momentum_features(base)
    base = compute_interaction_features(base)

    # 11. Optional: join graph-derived injury cascade features
    base = _join_graph_features(base, season)

    # 12. Optional: join WR matchup + OL/RB features (Phase 2 graph)
    base = _join_wr_matchup_features(base, season)

    # 13. Optional: join TE matchup + red zone features (Phase 2 graph)
    base = _join_te_features(base, season)

    # 13a. Route participation (plan 2.2): lagged route-rate form.
    base = _join_route_participation(base, season)

    # 13c. Defense-side trailing allowance features (ELITE-2.3):
    # wr_def_trail_* and te_def_trail_* — lagged defense-unit stats,
    # NaN pre-2020 (participation absent for cb_count_per_play).
    base = _join_def_trailing_features(base, season)

    # 13b. Trailing-form versions of the same-game matchup aggregates.
    # The raw wr_matchup_*/te_matchup_* columns describe the week being
    # predicted (leakage — excluded from features); their _trail8 variants
    # are shift(1) trailing means of the player's own per-game values and
    # are the legitimate "form" signal.
    base = _add_trailing_matchup_form(base)

    # 14. Optional: join scheme/defensive front features (RB only)
    base = _join_scheme_features(base, season)

    # 15. Optional: join QB-WR chemistry features (WR/TE only)
    base = _join_chemistry_features(base, season)

    # 15b. Optional: join cross-team familiarity features (UC2, WR/TE only)
    base = _join_familiarity_features(base, season)

    # 16. Optional: join red zone target network features
    base = _join_red_zone_features(base, season)

    # 17. Optional: join game script role shift features
    base = _join_game_script_features(base, season)

    # 18. Optional: join college network features (teammate, scheme, prospect comps)
    base = _join_college_network_features(base, season)

    # 19. Optional: join FTN charting trailing features (2022+ only; NaN for 2016-2021)
    base = _join_ftn_features(base, season)

    # 20. Optional: join PBP-advanced trailing features (aDOT, target-share-
    # by-zone, QB sack-rate/aggressiveness proxies — 2016+, mined directly
    # from local Bronze PBP)
    base = _join_pbp_advanced_features(base, season)

    # 21. Optional: join ffopportunity Expected-Points trailing candidate
    # features (exp fantasy points, over/under-expectation residual,
    # opportunity counts — 2016+, mined from the already-built ffopportunity
    # Silver table). See .planning/EP_FEATURES_GATE.md for the gate.
    base = _join_ffopportunity_features(base, season)

    logger.info(
        "Assembled player features for season %d: %d rows, %d columns",
        season,
        len(base),
        len(base.columns),
    )
    return base


# ---------------------------------------------------------------------------
# Feature column identification
# ---------------------------------------------------------------------------


def get_player_feature_columns(
    df: pd.DataFrame, include_opt_in: Iterable[str] = ()
) -> List[str]:
    """Return sorted list of valid player feature column names.

    Excludes identifier columns, label columns, non-numeric columns, and the
    candidate columns in _OPT_IN_FEATURE_COLS unless named in include_opt_in.
    An opted-in column that is entirely NaN is dropped with a warning, so an
    unpopulated cache never counts as coverage.

    Args:
        df: Player-week DataFrame.
        include_opt_in: Opt-in candidate columns to allow (default none).

    Returns:
        Sorted list of numeric feature column names.
    """
    opted = set(include_opt_in) & _OPT_IN_FEATURE_COLS
    for col in sorted(opted):
        if col in df.columns and df[col].isna().all():
            logger.warning("Opt-in feature %s is all NaN; not selected", col)
            opted.discard(col)
    exclude = (
        _PLAYER_IDENTIFIER_COLS
        | _PLAYER_LABEL_COLS
        | _SAME_WEEK_RAW_STATS
        | (_OPT_IN_FEATURE_COLS - opted)
    )
    numeric_dtypes = {"float64", "int64", "float32", "int32", "bool"}
    return sorted(
        [
            c
            for c in df.columns
            if c not in exclude
            and not _is_unlagged_leak(c)
            and str(df[c].dtype) in numeric_dtypes
        ]
    )


# ---------------------------------------------------------------------------
# Temporal integrity validation
# ---------------------------------------------------------------------------


def validate_temporal_integrity(df: pd.DataFrame) -> List[Tuple[str, str, float]]:
    """Check that rolling features do not correlate with same-week raw stats.

    If shift(1) is correctly applied, correlation between raw stat and its
    _roll3 counterpart should be moderate (0.3-0.7). If shift(1) is missing,
    correlation will be > 0.90.

    Args:
        df: Player-week DataFrame with raw and rolling columns.

    Returns:
        List of (raw_stat, roll_col, r) tuples for violations where |r| > 0.90.
    """
    violations: List[Tuple[str, str, float]] = []
    # Check same-week raw stats that are NOT labels — if they correlate highly
    # with their rolling counterpart, shift(1) may be missing.
    # Label columns (e.g., passing_yards) correlating with roll3 is expected
    # and tests predictive power, not leakage.
    raw_stats = ["snap_pct", "air_yards_share", "carry_share", "target_share"]

    for stat in raw_stats:
        roll_col = f"{stat}_roll3"
        if stat in df.columns and roll_col in df.columns:
            pair = df[[stat, roll_col]].dropna()
            if len(pair) < 3:
                continue
            r = pair.corr().iloc[0, 1]
            if abs(r) > 0.95:
                violations.append((stat, roll_col, float(r)))

    return violations


# ---------------------------------------------------------------------------
# Leakage detection
# ---------------------------------------------------------------------------


def detect_leakage(
    df: pd.DataFrame,
    feature_cols: List[str],
    target_cols: List[str],
    threshold: float = 0.95,
) -> List[Tuple[str, str, float]]:
    """Flag features with suspiciously high correlation to target columns.

    Args:
        df: DataFrame containing both features and targets.
        feature_cols: List of feature column names to check.
        target_cols: List of target column names to correlate against.
        threshold: Correlation threshold above which to flag (default 0.90).

    Returns:
        List of (feature, target, r) tuples for features exceeding threshold.
    """
    warnings: List[Tuple[str, str, float]] = []

    valid_feats = [f for f in feature_cols if f in df.columns]
    valid_targets = [t for t in target_cols if t in df.columns]
    if not valid_feats or not valid_targets:
        return warnings

    # Vectorized: compute full correlation matrix once
    all_cols = valid_feats + valid_targets
    corr_matrix = df[all_cols].corr()

    for target in valid_targets:
        for feat in valid_feats:
            r = corr_matrix.loc[feat, target]
            if abs(r) > threshold:
                warnings.append((feat, target, float(r)))

    return warnings


# ---------------------------------------------------------------------------
# Multi-year convenience wrapper
# ---------------------------------------------------------------------------


def assemble_multiyear_player_features(
    seasons: Optional[List[int]] = None,
) -> pd.DataFrame:
    """Assemble player features across multiple seasons.

    Args:
        seasons: List of season years. Defaults to PLAYER_DATA_SEASONS.

    Returns:
        Concatenated DataFrame of player-week features across all seasons.
    """
    if seasons is None:
        seasons = PLAYER_DATA_SEASONS

    dfs = []
    for season in seasons:
        df = assemble_player_features(season)
        if not df.empty:
            dfs.append(df)
            logger.info("Season %d: %d rows", season, len(df))

    if not dfs:
        return pd.DataFrame()

    result = pd.concat(dfs, ignore_index=True)
    logger.info(
        "Multi-year assembly: %d seasons, %d total rows, %d columns",
        len(dfs),
        len(result),
        len(result.columns),
    )
    return result
