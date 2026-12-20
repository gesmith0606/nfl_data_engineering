"""ML Projection Router: routes per-position predictions to ML or heuristic.

Reads the ship gate report to determine which positions use ML models
(verdict=SHIP) and which fall back to the heuristic projection engine
(verdict=SKIP). For WR/TE, applies hybrid residual correction on top of
heuristic projections. Provides MAPIE confidence intervals for ML positions
and team-total coherence checks.

Routing (v4.4, 2026-08-15 — see .planning/HYBRID_SHIP_2026_08_15.md):
    QB -> HYBRID (heuristic + LGB residual; retrained on repaired
          snap_pct/NGS/PFR/QBR features, leak-verified, sealed 2025
          6.459 -> 5.773 MAE)
    RB -> HYBRID (heuristic + LGB residual; same repair/retrain,
          sealed 2025 5.109 -> 4.920 MAE)
    WR -> HYBRID (heuristic + residual; SHIPPED v4.3 blend-consistent Ridge,
          unchanged by the 2026-08-15 retrain (which came out worse and was
          rejected) — now with the correction clamp applied)
    TE -> HYBRID (heuristic + Ridge residual w/ graph features; sealed 2025
          gate 3.521 -> 3.361 MAE after the leakage + week-alignment fixes)

Exports:
    generate_ml_projections: Main entry point for mixed ML/heuristic projections.
    check_team_total_coherence: Warn when team fantasy totals exceed implied total.
    compute_mapie_intervals: MAPIE-based prediction intervals (optional dependency;
        real/tested but not currently invoked by generate_ml_projections — see
        MODEL_REVIEW_2026_08_15.md finding #13. ML-position floor/ceiling uses
        the heuristic add_floor_ceiling() spread, not calibrated intervals.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from projection_engine import (
    POSITION_STAT_PROFILE,
    add_floor_ceiling,
    apply_team_constraints,
    generate_weekly_projections,
    prior_season_feature_rows,
)
from player_model_training import (
    get_stat_type,
    load_player_model,
    predict_player_stats,
)
from scoring_calculator import calculate_fantasy_points_df

logger = logging.getLogger(__name__)

# Positions using hybrid residual correction (heuristic + LightGBM residual).
# Phase 55: LGB residual with SHAP-60 features improves WR/TE over heuristic.
#
# v4.1 Phase 1 INVESTIGATION: RB and QB routing attempted but both reverted.
#   RB: 2025 holdout degraded MAE 5.39 -> 5.98 (upward bias from full feature set).
#   QB: 2025 holdout catastrophically degraded MAE 8.64 -> 16.15 (unstable extrapolation
#       on travel_miles, temperature features + duplicate-row bug in merge path).
#
# v4.1 Phase 2 PARTIAL SHIP:
#   RB v2: 5.39 -> 5.42 MAE (deduplicated 2025 backtest), Bias=+0.06 — SHIP
#     (training holdout 2.44 MAE reflects a narrower eval slice; production
#     result is approximately parity with heuristic, bias near-zero — acceptable)
#   QB v2: 2025 full-season backtest shows Bias=+11.33 (mean correction +11.82).
#     Model massively over-corrects every QB despite top-20 pruning. Root cause:
#     QB residuals are non-stationary across seasons; pruned features still drive
#     unstable extrapolation. QB stays on heuristic until bias is corrected.
# Models: models/residual/rb_residual_{lgb,imputer}_v2.pkl (promoted to production)
#         models/residual/qb_residual_{lgb,imputer}_v2.pkl (saved, not activated)
# v4.2 (2026-06-10): TE ships, WR does not.
# After the feature-leakage fix and the week-alignment fix below, Ridge
# residuals (60 SHAP features incl. graph features, trained 2016-2024
# against the v4.2 heuristic) were gated on sealed 2025:
#   TE: 3.521 -> 3.361 MAE (bias +0.14) — SHIP
#   WR: 4.057 -> 4.144 MAE (bias +0.73) — FAIL; WR residuals are
#       non-stationary (leak-free 2022-24 eval showed -0.11, 2025 reversed).
# RB residuals degrade even leak-free (2022-24: +0.01..+0.18) — heuristic.
#
# v4.3 (2026-06-12): WR ships after the blend-consistency fix (743009f
# protocol applied to WR — the pre-blend WR rejection above predates it).
# Blend-consistent Ridge (trained 2016-2021, v4.2+blend baseline), evaluated
# through the production backtest path on 2022-24 matched consensus:
#   WR: gap +0.09 -> -0.047 (beats Sleeper), Spearman -0.056 -> +0.017.
#   RB: retried with the same protocol — null effect, killed again.
# Sealed amber-2025 confirmation recorded in .planning/holdout_ledger.json.
#
# v4.4 (2026-08-15, HYBRID_SHIP_2026_08_15.md): QB/RB retrained on repaired
# snap_pct/NGS/PFR/QBR features (SILVER_REGEN_REPORT.md fix) — the June SKIP
# verdicts were measured on all-NaN inputs. Leak-verified (feature audit +
# within-season label-shuffle test collapsed sealed-2025 skill from -0.685 to
# -0.053; sanity spot-check on 2025 QB weeks showed real, explainable misses,
# not suspiciously-perfect leaked predictions) then re-gated on sealed 2025:
#   QB: heuristic-only 6.459 -> hybrid 5.773 MAE (bias +0.05) — SHIP.
#   RB: heuristic-only 5.109 -> hybrid 4.920 MAE (bias +0.16) — SHIP.
# All four HYBRID positions now also carry a correction-magnitude clamp
# (correction_clip_abs in each meta, p99 |train residual|) applied inside
# apply_residual_correction() — blowup insurance for the WR extrapolation
# failure mode documented in BENCHMARK_REFRESH_2026_08_15.md section 5.
HYBRID_POSITIONS = {"TE", "WR", "QB", "RB"}

# ---------------------------------------------------------------------------
# MAPIE optional import
# ---------------------------------------------------------------------------
try:
    from mapie.regression import MapieRegressor  # type: ignore[import-untyped]

    HAS_MAPIE = True
except ImportError:
    HAS_MAPIE = False


# ---------------------------------------------------------------------------
# Ship gate loading
# ---------------------------------------------------------------------------


def _load_ship_gate(model_dir: str = "models/player") -> Dict[str, str]:
    """Read ship_gate_report.json and return per-position verdicts.

    If QB is absent from the report but QB model files exist on disk,
    QB is inferred as SHIP (models were trained successfully in Phase 41
    but QB was excluded from the ship gate evaluation pipeline).

    Args:
        model_dir: Base directory containing ship_gate_report.json and
            position subdirectories with model files.

    Returns:
        Dict mapping position code to verdict string ('SHIP' or 'SKIP').
        Empty dict if report file is missing.
    """
    report_path = os.path.join(model_dir, "ship_gate_report.json")

    if not os.path.exists(report_path):
        logger.warning(
            "Ship gate report not found at %s; falling back to full heuristic",
            report_path,
        )
        return {}

    with open(report_path, "r") as f:
        report = json.load(f)

    verdicts: Dict[str, str] = {}
    for entry in report.get("positions", []):
        verdicts[entry["position"]] = entry["verdict"]

    # v4.1-p5 (SUPERSEDED 2026-08-15, see HYBRID_SHIP_2026_08_15.md): QB XGB
    # SHIP path was disabled here and QB force-SKIPped regardless of model
    # files on disk, because heuristic-only QB MAE beat the old XGB SHIP path
    # once POSITION_BIAS_CORRECTION (+2.3 pts, still applied in the heuristic
    # engine below every position) was accounted for. That verdict predates
    # the snap_pct/NGS/PFR/QBR Silver repair; QB is no longer force-SKIPped
    # here — it now routes through the HYBRID_POSITIONS check below like
    # WR/TE, gated on the same v4.2+blend meta-stamp discipline.

    # NOTE: RB SHIP override disabled (Exp 4b — 2026-04-13).
    # Production 2022-2024 backtest shows RB XGBoost (5.25 MAE) is worse than
    # heuristic-only (5.00 MAE). The "3.27 vs 5.06" experiment result was from
    # an earlier, stale ship gate and does not reflect current production.
    # RB now respects the ship gate SKIP verdict (pure heuristic).
    # if verdicts.get("RB") == "SKIP":
    #     rb_model_path = os.path.join(model_dir, "rb", "rushing_yards.json")
    #     if os.path.exists(rb_model_path):
    #         verdicts["RB"] = "SHIP"
    #         logger.info("RB promoted to SHIP (XGB MAE < heuristic MAE)")

    # TE HYBRID override (v4.2, 2026-06-10).
    # The Exp-4 over-correction (mean +0.80 vs bias -0.38) traced to feature
    # leakage (raw same-week NGS/team metrics, same-game wr/te_matchup_*
    # graph aggregates) plus an off-by-one in the inference feature-week.
    # With both fixed and models retrained against the v4.2 heuristic, the
    # sealed 2025 gate shipped TE (3.521 -> 3.361 MAE) and rejected WR
    # (4.057 -> 4.144, bias +0.73). Guard: only activate when the on-disk
    # model meta is stamped heuristic_version == v4.2 — stale models SKIP.
    residual_dir = os.path.join(os.path.dirname(os.path.abspath(model_dir)), "residual")
    for position in HYBRID_POSITIONS:
        meta_path = os.path.join(residual_dir, f"{position.lower()}_residual_meta.json")
        if not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, "r") as f:
                residual_meta = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        # Accept ONLY v4.2+blend: the inference baseline now includes the
        # veteran prior blend, so a residual trained on the pre-blend "v4.2"
        # baseline is known-broken here (TE swung -0.38 -> +0.15 vs consensus
        # before the blend-consistent retrain). Restoring a *.pre_blend_backup
        # model therefore demotes the position to SKIP instead of silently
        # re-activating the mismatched model.
        _hv = residual_meta.get("heuristic_version", "")
        if _hv == "v4.2+blend":
            verdicts[position] = "HYBRID"
            logger.info(
                "%s promoted to HYBRID (residual model present, heuristic_version=%s)",
                position,
                _hv,
            )
        elif _hv == "v4.2":
            logger.warning(
                "%s residual model is stamped v4.2 (pre-blend baseline) — "
                "stale for the blended inference path; position stays SKIP. "
                "Retrain via train_residual_models to restore HYBRID.",
                position,
            )

    return verdicts


# ---------------------------------------------------------------------------
# Fallback player detection
# ---------------------------------------------------------------------------


def _is_fallback_player(row: pd.Series, min_games: int = 3) -> bool:
    """Determine if a player should fall back to heuristic projections.

    A player is a fallback candidate if:
    (a) All rolling feature columns (roll3/roll6) are NaN -- indicates a rookie
        or player with no recent history.
    (b) The player has fewer than min_games games played.

    Args:
        row: A single player row from Silver-layer DataFrame.
        min_games: Minimum games played to trust ML predictions. Default 3.

    Returns:
        True if player should use heuristic fallback.
    """
    # Check rolling columns
    rolling_cols = [c for c in row.index if "roll3" in c or "roll6" in c]
    if rolling_cols:
        rolling_values = row[rolling_cols]
        if rolling_values.isna().all():
            return True

    # Check games played threshold
    games_col = None
    for candidate in ["games_played", "game_count", "n_games"]:
        if candidate in row.index:
            games_col = candidate
            break

    if games_col is not None:
        games = row[games_col]
        if pd.notna(games) and games < min_games:
            return True

    return False


# ---------------------------------------------------------------------------
# MAPIE confidence intervals
# ---------------------------------------------------------------------------


def compute_mapie_intervals(
    model: Any,
    X_train: Any,
    y_train: Any,
    X_predict: Any,
    alpha: float = 0.20,
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Compute MAPIE prediction intervals for a pre-fit model.

    Uses MapieRegressor with method='plus' and cv='prefit' to wrap an
    already-trained model. The calibration step uses X_train/y_train
    residuals to estimate prediction intervals without retraining.

    Args:
        model: Pre-fitted sklearn-compatible estimator.
        X_train: Training features for calibration (residual estimation).
        y_train: Training targets for calibration.
        X_predict: Features to generate intervals for.
        alpha: Significance level. 0.20 gives 80% prediction interval.

    Returns:
        Tuple of (point_predictions, lower_bounds, upper_bounds) as numpy
        arrays, or None if MAPIE is not available or an error occurs.
    """
    if not HAS_MAPIE:
        return None

    try:
        mapie = MapieRegressor(estimator=model, method="plus", cv="prefit")
        mapie.fit(X_train, y_train)
        preds, intervals = mapie.predict(X_predict, alpha=alpha)
        lower = intervals[:, 0, 0]
        upper = intervals[:, 1, 0]
        return preds, lower, upper
    except Exception as e:
        logger.warning("MAPIE interval computation failed: %s; using heuristic", e)
        return None


# ---------------------------------------------------------------------------
# Fantasy interval computation from stat-level intervals
# ---------------------------------------------------------------------------


def compute_fantasy_intervals(
    stat_intervals: Dict[str, Tuple[float, float, float]],
    scoring_format: str = "half_ppr",
) -> Tuple[float, float, float]:
    """Compute floor/ceiling fantasy points from per-stat intervals.

    Floor uses lower bounds for positive stats and upper bound for
    interceptions (worst case). Ceiling uses upper bounds for positive
    stats and lower bound for interceptions (best case).

    Args:
        stat_intervals: Dict mapping stat name to (point, lower, upper).
        scoring_format: Fantasy scoring format for point calculation.

    Returns:
        Tuple of (projected_points, projected_floor, projected_ceiling).
    """
    negative_stats = {"interceptions", "fumbles_lost"}

    floor_stats = {}
    ceiling_stats = {}
    point_stats = {}

    for stat, (point, lower, upper) in stat_intervals.items():
        point_stats[stat] = point
        if stat in negative_stats:
            # For negative stats: floor uses upper (more INTs), ceiling uses lower
            floor_stats[stat] = upper
            ceiling_stats[stat] = lower
        else:
            floor_stats[stat] = max(0.0, lower)
            ceiling_stats[stat] = upper

    # Convert to DataFrames for calculate_fantasy_points_df
    point_df = pd.DataFrame([point_stats])
    floor_df = pd.DataFrame([floor_stats])
    ceiling_df = pd.DataFrame([ceiling_stats])

    pts = calculate_fantasy_points_df(point_df, scoring_format, output_col="pts")[
        "pts"
    ].iloc[0]
    floor_pts = calculate_fantasy_points_df(floor_df, scoring_format, output_col="pts")[
        "pts"
    ].iloc[0]
    ceiling_pts = calculate_fantasy_points_df(
        ceiling_df, scoring_format, output_col="pts"
    )["pts"].iloc[0]

    return float(pts), float(floor_pts), float(ceiling_pts)


# ---------------------------------------------------------------------------
# Feature column loading
# ---------------------------------------------------------------------------


def _load_feature_cols(model_dir: str) -> Dict[str, List[str]]:
    """Load feature columns per stat-type group from feature_selection directory.

    Args:
        model_dir: Base model directory containing feature_selection/ subdir.

    Returns:
        Dict mapping stat-type group name to list of feature column names.
    """
    fs_dir = os.path.join(model_dir, "feature_selection")
    result: Dict[str, List[str]] = {}

    for group in ["yardage", "td", "volume", "turnover"]:
        path = os.path.join(fs_dir, f"{group}_features.json")
        if os.path.exists(path):
            with open(path, "r") as f:
                data = json.load(f)
            # Feature files may be either a bare list or {"group": ..., "features": [...]}.
            if isinstance(data, dict) and "features" in data:
                result[group] = list(data["features"])
            elif isinstance(data, list):
                result[group] = list(data)
            else:
                logger.warning(
                    "Unexpected feature file format at %s; treating as empty", path
                )
                result[group] = []
        else:
            logger.warning("Feature file not found: %s", path)
            result[group] = []

    return result


# ---------------------------------------------------------------------------
# Team-total coherence check
# ---------------------------------------------------------------------------


def check_team_total_coherence(
    projections: pd.DataFrame,
    implied_totals: Optional[Dict[str, float]],
    threshold: float = 1.10,
    scoring_format: str = "half_ppr",
) -> List[str]:
    """Check if projected fantasy points exceed implied team totals.

    For each team in implied_totals, sums projected_points of all team
    players. If the sum exceeds implied_total * threshold, a warning
    string is appended. No adjustments are made to projections.

    Args:
        projections: DataFrame with 'recent_team' and 'projected_points'.
        implied_totals: Dict of {team_abbr: implied_points}. If None,
            returns empty list.
        threshold: Multiplier threshold (default 1.10 = 110%).

    Returns:
        List of warning strings for teams exceeding threshold.
    """
    if implied_totals is None or projections.empty:
        return []

    if (
        "recent_team" not in projections.columns
        or "projected_points" not in projections.columns
    ):
        return []

    warnings: List[str] = []
    team_sums = projections.groupby("recent_team")["projected_points"].sum()

    # An implied total is a team's expected real NFL SCORE (~14-30 pts); a
    # team's summed QB+RB+WR+TE fantasy points is a different quantity
    # entirely (~50-90). Comparing them directly made this check fire for
    # every team, every week — 32 warnings a run that nobody could act on.
    # projection_engine already carries the empirically calibrated conversion
    # (2025: per-team seasonal fantasy points / games / avg implied total), so
    # convert the implied total into an expected fantasy budget first.
    from projection_engine import _IMPLIED_TO_FANTASY_MULT  # noqa: E402

    mult = _IMPLIED_TO_FANTASY_MULT.get(
        scoring_format, _IMPLIED_TO_FANTASY_MULT["half_ppr"]
    )

    for team, implied in implied_totals.items():
        if team in team_sums.index:
            total = team_sums[team]
            budget = implied * mult
            limit = budget * threshold
            if total > limit:
                warnings.append(
                    f"Team {team}: projected {total:.1f} fantasy pts exceeds "
                    f"{threshold:.0%} of its {budget:.1f}-pt fantasy budget "
                    f"(implied total {implied:.1f} x {mult:.2f}, limit "
                    f"{limit:.1f})"
                )

    return warnings


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def generate_ml_projections(
    silver_df: pd.DataFrame,
    opp_rankings: pd.DataFrame,
    season: int,
    week: int,
    scoring_format: str = "half_ppr",
    schedules_df: Optional[pd.DataFrame] = None,
    implied_totals: Optional[Dict[str, float]] = None,
    model_dir: str = "models/player",
    apply_constraints: bool = False,
    feature_df: Optional[pd.DataFrame] = None,
    weekly_df: Optional[pd.DataFrame] = None,
    snap_counts_df: Optional[pd.DataFrame] = None,
    route_df: Optional[pd.DataFrame] = None,
    depth_charts_df: Optional[pd.DataFrame] = None,
    fresh_rolling: bool = True,
    include_bye_returns: bool = True,
    coverage_min_ratio: Optional[float] = None,
) -> pd.DataFrame:
    """Generate projections routing each position to ML or heuristic.

    Reads the ship gate report to determine routing. Positions with
    verdict=SHIP use ML models; verdict=SKIP use the heuristic engine.
    Individual players within SHIP positions may still fall back to
    heuristic if they lack sufficient data (rookies, <3 games).

    Output schema matches generate_weekly_projections() with an
    additional 'projection_source' column ('ml' or 'heuristic').

    Args:
        silver_df: Silver-layer DataFrame (all positions, rolling features).
        opp_rankings: Opponent positional rankings (Silver layer).
        season: NFL season year.
        week: NFL week number (the week being projected).
        scoring_format: Fantasy scoring format.
        schedules_df: Optional game schedule DataFrame for bye detection.
        implied_totals: Optional dict of {team: implied_points}.
        model_dir: Base directory for models and ship gate report.
        apply_constraints: If True and implied_totals is provided, apply
            team-level constraints via ``apply_team_constraints()``
            after all projections are merged. Default False.
        feature_df: Optional full-feature DataFrame from
            ``assemble_multiyear_player_features()``. When provided,
            HYBRID positions use this richer feature set for residual
            correction instead of the basic silver_df features.
        fresh_rolling: Forwarded to ``generate_weekly_projections`` (default
            True) — the heuristic baseline uses games 1..W-1 instead of
            stopping at W-2. Residual models were trained on week-W rows whose
            rolling columns already cover 1..W-1, so this aligns the served
            baseline with training (see ``.planning/WEEKLY_DOUBLE_LAG_GATE.md``).
        include_bye_returns: Forwarded to ``generate_weekly_projections``
            (default True).
        coverage_min_ratio: Forwarded to ``apply_residual_correction``: skip a
            hybrid position's residual when its serve-time feature matrix is
            less than this fraction as populated as at training (see
            ``residual_coverage``). None disables it (backtests); the weekly
            run passes ``residual_coverage.MIN_RATIO``.

    Returns:
        Combined projections DataFrame sorted by projected_points desc,
        with projection_source column indicating 'ml', 'hybrid', or
        'heuristic'. 'hybrid' means a residual correction was actually added to
        that row (``residual_correction_applied``); a hybrid-position row whose
        residual was skipped reads 'heuristic' and carries
        ``residual_skip_reason``.
    """
    verdicts = _load_ship_gate(model_dir)

    # If no ship gate report, fall back to full heuristic
    if not verdicts:
        logger.warning("No ship gate verdicts; using full heuristic projections")
        result = generate_weekly_projections(
            silver_df,
            opp_rankings,
            season,
            week,
            scoring_format,
            schedules_df,
            implied_totals,
            weekly_df=weekly_df,
            snap_counts_df=snap_counts_df,
            route_df=route_df,
            depth_charts_df=depth_charts_df,
            fresh_rolling=fresh_rolling,
            include_bye_returns=include_bye_returns,
        )
        result = add_floor_ceiling(result)
        result["projection_source"] = "heuristic"
        return result

    # Separate positions by verdict
    ship_positions = [p for p, v in verdicts.items() if v == "SHIP"]
    skip_positions = [p for p, v in verdicts.items() if v == "SKIP"]
    hybrid_positions = [p for p, v in verdicts.items() if v == "HYBRID"]

    # Also include any position not in verdicts as skip (defensive)
    all_positions = list(POSITION_STAT_PROFILE.keys())
    for pos in all_positions:
        if pos not in verdicts:
            skip_positions.append(pos)

    all_projections: List[pd.DataFrame] = []

    # ---- Generate heuristic projections once (needed for SKIP + HYBRID) ----
    need_heuristic = bool(skip_positions or hybrid_positions)
    heuristic_all = pd.DataFrame()
    if need_heuristic:
        heuristic_all = generate_weekly_projections(
            silver_df,
            opp_rankings,
            season,
            week,
            scoring_format,
            schedules_df,
            implied_totals,
            weekly_df=weekly_df,
            snap_counts_df=snap_counts_df,
            route_df=route_df,
            depth_charts_df=depth_charts_df,
            fresh_rolling=fresh_rolling,
            include_bye_returns=include_bye_returns,
        )
        heuristic_all = add_floor_ceiling(heuristic_all)

    # ---- Heuristic positions (SKIP) ----
    if skip_positions and not heuristic_all.empty:
        heuristic_result = heuristic_all[
            heuristic_all["position"].isin(skip_positions)
        ].copy()
        heuristic_result["projection_source"] = "heuristic"
        if not heuristic_result.empty:
            all_projections.append(heuristic_result)

    # ---- Hybrid positions (heuristic + residual correction) ----
    if hybrid_positions and not heuristic_all.empty:
        from hybrid_projection import (
            RESIDUAL_APPLIED_COL,
            RESIDUAL_SKIP_REASON_COL,
            apply_residual_correction,
            label_projection_source,
        )

        for position in hybrid_positions:
            hybrid_result = heuristic_all[heuristic_all["position"] == position].copy()
            if hybrid_result.empty:
                continue

            # Get feature data for these players — prefer full feature_df.
            # Training pairs the week-W feature row (rolling columns lagged
            # through W-1 internally) with the week-W residual, so inference
            # must use the week-W row too. The previous week-1 selection fed
            # the model rows one week staler than training (v4.2 audit:
            # off-by-one contributed to the v4.1 hybrid over-correction).
            # Live projections of an unplayed week have no week-W row yet —
            # fall back to the latest EARLIER week's rows in that case (never
            # a week after W: a historical replay frame can contain them).
            feat_source = (
                feature_df
                if feature_df is not None and not feature_df.empty
                else silver_df
            )
            target_df = feat_source[
                (feat_source["season"] == season)
                & (feat_source["week"] == week)
                & (feat_source["position"] == position)
            ]
            if target_df.empty and week <= 1:
                # Week 1 of a new season: same prior-season seed the heuristic
                # used (each player's final regular-season row), so the
                # residual model corrects the rows it was actually built on.
                seeded = prior_season_feature_rows(feat_source, season - 1)
                target_df = seeded[seeded["position"] == position]
                if not target_df.empty:
                    logger.info(
                        "%s: week 1 residual features seeded from %d final %d rows",
                        position,
                        len(target_df),
                        season - 1,
                    )
            if target_df.empty:
                latest = feat_source[
                    (feat_source["season"] == season)
                    & (feat_source["week"] < week)
                    & (feat_source["position"] == position)
                ]["week"].max()
                if pd.notna(latest):
                    target_df = feat_source[
                        (feat_source["season"] == season)
                        & (feat_source["week"] == latest)
                        & (feat_source["position"] == position)
                    ]
                    logger.info(
                        "%s: no week-%d feature rows (live projection); "
                        "using latest earlier week %s",
                        position,
                        week,
                        latest,
                    )

            # Align the merge key inside apply_residual_correction: the
            # heuristic rows carry week = W-1 (their feature-source week),
            # but the feature rows selected above carry the projected week
            # (or the latest played week in live mode).
            if not target_df.empty:
                hybrid_result["week"] = int(target_df["week"].iloc[0])

            if not target_df.empty:
                # Determine residual model directory
                residual_dir = os.path.join(
                    os.path.dirname(model_dir) if "player" in model_dir else model_dir,
                    "residual",
                )
                hybrid_result = apply_residual_correction(
                    hybrid_result,
                    target_df,
                    position,
                    model_dir=residual_dir,
                    coverage_min_ratio=coverage_min_ratio,
                )
            else:
                # No feature rows at all: nothing was corrected, say so.
                hybrid_result[RESIDUAL_APPLIED_COL] = False
                hybrid_result[RESIDUAL_SKIP_REASON_COL] = "no_feature_rows"

            # Restore the projected week on the output rows — the merge
            # alignment above set "week" to the feature-row week (W or
            # latest-played in live mode); consumers reading "week" instead
            # of "proj_week" must see the projected week.
            hybrid_result["week"] = week

            # Recalculate floor/ceiling after correction
            hybrid_result = add_floor_ceiling(hybrid_result)
            # Label by what happened, not by the route taken: the correction
            # may have been skipped (no model / no features / coverage guard).
            hybrid_result["projection_source"] = label_projection_source(
                hybrid_result
            )
            all_projections.append(hybrid_result)

    # ---- ML positions (SHIP) ----
    # XGBoost SHIP models expect the full assembled feature vector (80+ columns
    # including QBR fields). feature_df, when provided by the caller via
    # assemble_player_features(), contains all required columns. Without it,
    # models would receive only silver_df columns and throw a feature_names
    # mismatch error. The feature_df is filtered inside _generate_ml_for_position
    # to week-1 (prior week) to maintain temporal integrity.
    for position in ship_positions:
        ml_result = _generate_ml_for_position(
            silver_df=silver_df,
            opp_rankings=opp_rankings,
            season=season,
            week=week,
            position=position,
            scoring_format=scoring_format,
            schedules_df=schedules_df,
            implied_totals=implied_totals,
            model_dir=model_dir,
            feature_df=feature_df,
            weekly_df=weekly_df,
            snap_counts_df=snap_counts_df,
            route_df=route_df,
            depth_charts_df=depth_charts_df,
            fresh_rolling=fresh_rolling,
            include_bye_returns=include_bye_returns,
        )
        if ml_result is not None and not ml_result.empty:
            all_projections.append(ml_result)

    if not all_projections:
        logger.warning("No projections generated from any source")
        return pd.DataFrame()

    combined = pd.concat(all_projections, ignore_index=True)

    # Ensure standard output columns exist
    for col in ["projected_floor", "projected_ceiling"]:
        if col not in combined.columns:
            combined[col] = np.nan

    # Sort and rank
    combined = combined.sort_values("projected_points", ascending=False).reset_index(
        drop=True
    )
    if "position_rank" not in combined.columns:
        combined["position_rank"] = (
            combined.groupby("position")["projected_points"]
            .rank(ascending=False, method="first")
            .astype(int)
        )
    combined["overall_rank"] = range(1, len(combined) + 1)

    # Team constraints (opt-in)
    if apply_constraints and implied_totals is not None:
        combined = apply_team_constraints(
            combined,
            implied_totals,
            scoring_format=scoring_format,
        )
        logger.info("Team constraints applied to ML projections")

    # Team-total coherence check
    warnings = check_team_total_coherence(combined, implied_totals)
    for w in warnings:
        logger.warning(w)

    return combined


# ---------------------------------------------------------------------------
# Per-position ML projection
# ---------------------------------------------------------------------------


def _generate_ml_for_position(
    silver_df: pd.DataFrame,
    opp_rankings: pd.DataFrame,
    season: int,
    week: int,
    position: str,
    scoring_format: str = "half_ppr",
    schedules_df: Optional[pd.DataFrame] = None,
    implied_totals: Optional[Dict[str, float]] = None,
    model_dir: str = "models/player",
    feature_df: Optional[pd.DataFrame] = None,
    weekly_df: Optional[pd.DataFrame] = None,
    snap_counts_df: Optional[pd.DataFrame] = None,
    route_df: Optional[pd.DataFrame] = None,
    depth_charts_df: Optional[pd.DataFrame] = None,
    fresh_rolling: bool = True,
    include_bye_returns: bool = True,
) -> Optional[pd.DataFrame]:
    """Generate ML projections for a single SHIP position.

    Players who are fallback candidates (rookies, <3 games) are routed
    to the heuristic engine instead.

    Args:
        silver_df: Silver-layer DataFrame (used for heuristic fallback and
            player identification when feature_df is not provided).
        opp_rankings: Opponent rankings.
        season: Season year.
        week: Projection week.
        position: Position code (e.g., 'QB').
        scoring_format: Scoring format.
        schedules_df: Schedule for bye detection.
        implied_totals: Team implied totals.
        model_dir: Model directory.
        feature_df: Optional full assembled feature DataFrame from
            ``assemble_player_features()``. When provided, used as the ML
            feature source instead of silver_df. This is required for
            positions (e.g., QB) whose models expect QBR columns that are
            absent from silver_df but present in the assembled feature vector.
            silver_df is still used for heuristic fallback routing.

    Returns:
        DataFrame with projections, or None on failure.
    """
    try:
        # Select the feature source: prefer assembled feature_df when available,
        # fall back to silver_df. Both are filtered to week-1 (prior week) to
        # prevent same-week leakage.
        feat_source = feature_df if feature_df is not None else silver_df

        # Filter to position, use week-1 as feature source
        target_df = feat_source[
            (feat_source["season"] == season)
            & (feat_source["week"] == week - 1)
            & (feat_source["position"] == position)
        ].copy()

        if target_df.empty:
            # Fallback: most recent week
            latest = feat_source[
                (feat_source["season"] == season)
                & (feat_source["position"] == position)
            ]["week"].max()
            if pd.notna(latest):
                target_df = feat_source[
                    (feat_source["season"] == season)
                    & (feat_source["week"] == latest)
                    & (feat_source["position"] == position)
                ].copy()

        if target_df.empty:
            logger.warning("No data for %s in season %d; skipping ML", position, season)
            return None

        # Identify fallback players
        fallback_mask = target_df.apply(_is_fallback_player, axis=1)
        ml_players = target_df[~fallback_mask].copy()
        fallback_players = target_df[fallback_mask].copy()

        results: List[pd.DataFrame] = []

        # ---- ML predictions for eligible players ----
        if not ml_players.empty:
            feature_cols = _load_feature_cols(model_dir)
            stats = POSITION_STAT_PROFILE.get(position, [])

            # Load models
            model_dict: Dict[str, Dict[str, Any]] = {}
            for stat in stats:
                try:
                    model = load_player_model(position, stat, model_dir)
                    model_dict[stat] = {"model": model}
                except Exception as e:
                    logger.warning("Could not load %s/%s model: %s", position, stat, e)

            if not model_dict:
                logger.warning("No models loaded for %s; using heuristic", position)
                # Fall through to heuristic for all players
                fallback_players = target_df.copy()
            else:
                # Predict
                pred_df = predict_player_stats(
                    model_dict, ml_players, position, feature_cols
                )

                # Rename pred_{stat} to proj_{stat} for output consistency
                rename_map = {}
                for stat in stats:
                    pred_col = f"pred_{stat}"
                    proj_col = f"proj_{stat}"
                    if pred_col in pred_df.columns:
                        rename_map[pred_col] = proj_col
                pred_df = pred_df.rename(columns=rename_map)

                # Calculate fantasy points from predicted stats.
                # Build a clean scoring frame from ONLY the proj_{stat} columns —
                # renaming in-place would collide with raw {stat} columns already
                # present in pred_df (merged from silver_df), yielding duplicate
                # column names that break calculate_fantasy_points_df with
                # "'<' not supported between str and int" via pandas index join.
                scoring_data = {}
                for s in stats:
                    proj_col = f"proj_{s}"
                    if proj_col in pred_df.columns:
                        scoring_data[s] = pred_df[proj_col].values
                scoring_input = pd.DataFrame(scoring_data, index=pred_df.index)
                scoring_input = calculate_fantasy_points_df(
                    scoring_input,
                    scoring_format=scoring_format,
                    output_col="projected_points",
                )

                # Build output
                ml_out = pd.DataFrame()
                for col in ["player_id", "player_name", "position", "recent_team"]:
                    if col in pred_df.columns:
                        ml_out[col] = pred_df[col].values

                for stat in stats:
                    proj_col = f"proj_{stat}"
                    if proj_col in pred_df.columns:
                        ml_out[proj_col] = pred_df[proj_col].values

                ml_out["projected_points"] = scoring_input["projected_points"].values

                # Floor/ceiling: heuristic spread around the point estimate.
                # NOTE (MODEL_REVIEW_2026_08_15.md finding #13): this used to
                # branch on HAS_MAPIE and call a function named
                # _apply_mapie_intervals that never actually computed a MAPIE
                # interval — both branches did the same add_floor_ceiling()
                # call regardless, which implied a calibration this path never
                # performed. Collapsed to one honest call. compute_mapie_intervals()
                # below is real, tested, working MAPIE code (see
                # test_ml_projection_router.py) — it's just unused here
                # because MAPIE's prefit calibration needs the model's
                # training X/y, which this per-request inference path doesn't
                # have. Wiring it for real means threading training data (or a
                # pre-computed calibration set) through to this call site —
                # not done here; use it directly if/when that plumbing exists.
                ml_out = add_floor_ceiling(ml_out)

                ml_out["projection_source"] = "ml"
                results.append(ml_out)

        # ---- Heuristic fallback for rookies/thin-data ----
        if not fallback_players.empty:
            heuristic_all = generate_weekly_projections(
                silver_df,
                opp_rankings,
                season,
                week,
                scoring_format,
                schedules_df,
                implied_totals,
                weekly_df=weekly_df,
                snap_counts_df=snap_counts_df,
                route_df=route_df,
                depth_charts_df=depth_charts_df,
                fresh_rolling=fresh_rolling,
                include_bye_returns=include_bye_returns,
            )
            heuristic_all = add_floor_ceiling(heuristic_all)
            fallback_ids = set(fallback_players["player_id"].values)
            heuristic_pos = heuristic_all[
                (heuristic_all["position"] == position)
                & (heuristic_all["player_id"].isin(fallback_ids))
            ].copy()
            heuristic_pos["projection_source"] = "heuristic"
            if not heuristic_pos.empty:
                results.append(heuristic_pos)

        if not results:
            return None

        return pd.concat(results, ignore_index=True)

    except Exception as e:
        logger.error(
            "ML projection failed for %s: %s; falling back to heuristic", position, e
        )
        # Full heuristic fallback on error
        heuristic = generate_weekly_projections(
            silver_df,
            opp_rankings,
            season,
            week,
            scoring_format,
            schedules_df,
            implied_totals,
            weekly_df=weekly_df,
            snap_counts_df=snap_counts_df,
            route_df=route_df,
            depth_charts_df=depth_charts_df,
            fresh_rolling=fresh_rolling,
            include_bye_returns=include_bye_returns,
        )
        heuristic = add_floor_ceiling(heuristic)
        heuristic = heuristic[heuristic["position"] == position].copy()
        heuristic["projection_source"] = "heuristic"
        return heuristic
