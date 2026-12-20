"""Derive ppr / standard weekly boards from the published half_ppr board.

The three scoring formats differ ONLY in points per reception (1.0 / 0.5 /
0.0; see ``config.SCORING_CONFIGS``). Re-scoring the stat line does not
reproduce the published ``projected_points`` (the consensus anchor, dispersion
shrink and consensus fills move points after the stat line is fixed), so the
other formats are derived as a *delta* on the published number::

    ppr      = half_ppr + 0.5 * projected_receptions
    standard = half_ppr - 0.5 * projected_receptions   (floored at 0)

The same delta is applied to ``projected_floor`` / ``projected_ceiling`` so
``floor <= points <= ceiling`` is preserved, then ranks are rebuilt with the
shared ``ranking_score.assign_ranks`` helper.
"""

import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

try:  # package import (tests, web) vs. flat ``src`` on sys.path (scripts)
    from config import SCORING_CONFIGS
    from ranking_score import apply_ranking_scores, assign_ranks
except ImportError:  # pragma: no cover
    from src.config import SCORING_CONFIGS
    from src.ranking_score import apply_ranking_scores, assign_ranks

logger = logging.getLogger(__name__)

SOURCE_FORMAT = "half_ppr"
DERIVED_FORMATS: Tuple[str, ...] = ("ppr", "standard")
SKILL_POSITIONS = ("RB", "WR", "TE")
RECEPTIONS_COL = "proj_receptions"
FALLBACK_SOURCE = "consensus_fallback"

_BOARD_RE = re.compile(r"^projections_half_ppr_(\d{8}_\d{6})\.parquet$")


def reception_delta(target: str) -> float:
    """Points per reception of ``target`` minus half_ppr's (+0.5 / 0.0 / -0.5)."""
    return float(
        SCORING_CONFIGS[target]["reception"]
        - SCORING_CONFIGS[SOURCE_FORMAT]["reception"]
    )


def _partition_value(out: pd.DataFrame, col: str, expected: Optional[int]) -> int:
    """Resolve ``col`` (season/week) for the board and stamp it on every row.

    The partition (``expected``) is the source of truth: null cells are filled
    from it and a non-null cell that disagrees raises. Without a partition the
    board's single non-null value is used (the 2026 Week 15 board had a null
    season on 391 of 396 rows, so the first row is not a safe source).
    """
    values = (
        pd.to_numeric(out[col], errors="coerce").dropna().astype(int).unique()
        if col in out.columns
        else []
    )
    if expected is None:
        if len(values) > 1:
            raise ValueError(f"board mixes {col} values {sorted(values)}")
        if len(values) == 0:
            return 0
        expected = int(values[0])
    conflicts = sorted(int(v) for v in values if int(v) != int(expected))
    if conflicts:
        raise ValueError(
            f"board {col} {conflicts} conflicts with partition {col}={expected}"
        )
    out[col] = int(expected)
    return int(expected)


#: Columns that identify a weekly board row's partition.
PARTITION_KEY_COLS: Tuple[str, ...] = ("season", "week", "proj_season", "proj_week")


def stamp_partition_keys(df: pd.DataFrame, season: int, week: int) -> pd.DataFrame:
    """Return a copy of a WEEKLY board with its partition keys on every row.

    Sets ``season``, ``week``, ``proj_season`` and ``proj_week`` (adding any
    that are missing) to the target partition as int64. Call it right before
    every weekly Gold projections write; never on preseason boards. Values,
    row order and row count are unchanged.

    Why: engine rows had no ``season`` column, so the consensus-fallback
    concat left it null on most rows (2026 Week 15: 391 of 396), and the old
    Out/bye zeroing set ``proj_season``/``proj_week`` to 0, which the Sunday
    refresh then carried forward onto rows it revived.

    Raises:
        ValueError: when ``season``/``week`` is not an integer, or out of range
            (season >= 1999, week 1-22).
    """
    for name, val, lo, hi in (("season", season, 1999, 2100), ("week", week, 1, 22)):
        if isinstance(val, bool) or not pd.api.types.is_integer(val):
            raise ValueError(f"cannot stamp board: {name}={val!r} is not an integer")
        if not lo <= int(val) <= hi:
            raise ValueError(f"cannot stamp board: {name}={val} outside {lo}-{hi}")
    out = df.copy()
    for col, val in zip(PARTITION_KEY_COLS, (season, week, season, week)):
        out[col] = pd.Series(int(val), index=out.index, dtype="int64")
    return out


def partition_from_path(path: Path) -> Tuple[Optional[int], Optional[int]]:
    """Parse ``(season, week)`` from a ``.../season=YYYY/week=W/`` path."""
    season = week = None
    for part in Path(path).parts:
        key, _, val = part.partition("=")
        if key in ("season", "week") and val.isdigit():
            if key == "season":
                season = int(val)
            else:
                week = int(val)
    return season, week


def derive_board(
    half_ppr: pd.DataFrame,
    target: str,
    derived_from: Optional[str] = None,
    season: Optional[int] = None,
    week: Optional[int] = None,
) -> pd.DataFrame:
    """Return ``half_ppr`` re-expressed in ``target`` scoring.

    Rows whose reception projection is unknown (null on an RB/WR/TE row, or a
    ``consensus_fallback`` skill row that carries points but zeroed stat
    columns) keep their half_ppr number and are marked
    ``scoring_derivation_flag=True``. QB/K/DEF rows have no receptions, so they
    are unchanged and unflagged.

    Args:
        half_ppr: The published half_ppr board.
        target: ``"ppr"`` or ``"standard"``.
        derived_from: File name recorded in the ``derived_from`` column.
        season: Partition season. When given, null ``season`` cells are
            filled from it and a conflicting non-null value raises.
        week: Partition week, same rules as ``season``.

    Returns:
        New board with ``scoring_format``, ``derived_from``,
        ``scoring_derivation_flag`` columns, ranks rebuilt and sorted by
        ``overall_rank`` when present.

    Raises:
        ValueError: On an unknown target or a season/week that conflicts with
            the partition.
    """
    if target not in DERIVED_FORMATS:
        raise ValueError(f"target must be one of {DERIVED_FORMATS}, got {target!r}")
    out = half_ppr.copy()
    if len(out):
        season = _partition_value(out, "season", season)
        week = _partition_value(out, "week", week)
    rec = (
        pd.to_numeric(out[RECEPTIONS_COL], errors="coerce")
        if RECEPTIONS_COL in out.columns
        else pd.Series(float("nan"), index=out.index)
    )
    skill = out["position"].isin(SKILL_POSITIONS)
    fallback = (
        out["projection_source"] == FALLBACK_SOURCE
        if "projection_source" in out.columns
        else pd.Series(False, index=out.index)
    )
    unknown = skill & (rec.isna() | fallback)
    base_pts = pd.to_numeric(out["projected_points"], errors="coerce").fillna(0.0)
    # A row at 0.0 (Out, bye, no projection) stays at 0.0 in every format:
    # reception points must not resurrect a player the board has zeroed.
    zero = base_pts <= 0.0
    delta = (rec.fillna(0.0) * reception_delta(target)).where(~unknown & ~zero, 0.0)
    # Standard scoring cannot take a player below zero; where the full delta
    # does not fit, the result is a floor rather than a derivation.
    clipped = (base_pts + delta) < 0.0

    for col in ("projected_points", "projected_floor", "projected_ceiling"):
        if col in out.columns:
            out[col] = (out[col] + delta).clip(lower=0.0).round(2)
    moved = delta != 0.0
    if "projected_floor" in out.columns:
        out.loc[moved, "projected_floor"] = out.loc[
            moved, ["projected_floor", "projected_points"]
        ].min(axis=1)
    if "projected_ceiling" in out.columns:
        out.loc[moved, "projected_ceiling"] = out.loc[
            moved, ["projected_ceiling", "projected_points"]
        ].max(axis=1)

    out["scoring_format"] = target
    out["derived_from"] = derived_from or ""
    out["scoring_derivation_flag"] = (unknown | clipped).astype(bool)

    if "ranking_score" in out.columns:
        out = apply_ranking_scores(out, None, season or 0, week or 0)
    if "position_rank" in out.columns and len(out):
        out = assign_ranks(out, overall="overall_rank" in out.columns)
        if "overall_rank" in out.columns:
            out = out.sort_values("overall_rank").reset_index(drop=True)
    return out


def _atomic_write(df: pd.DataFrame, path: Path) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def derive_week_dir(
    week_dir: Path, formats: Tuple[str, ...] = DERIVED_FORMATS
) -> List[Path]:
    """Write ppr/standard boards next to the newest half_ppr board in ``week_dir``.

    Output names reuse the source's timestamp
    (``projections_ppr_<ts>.parquet``) so provenance is obvious. Re-running is
    idempotent (files are overwritten). Returns the written paths; empty when
    the directory has no half_ppr board. Season and week come from the
    ``season=/week=`` path, not from the board's rows.
    """
    sources = sorted(
        p
        for p in week_dir.glob("projections_half_ppr_*.parquet")
        if _BOARD_RE.match(p.name)
    )
    if not sources:
        return []
    src = sources[-1]
    ts = _BOARD_RE.match(src.name).group(1)  # type: ignore[union-attr]
    base = pd.read_parquet(src)
    season, week = partition_from_path(week_dir)
    written: List[Path] = []
    for fmt in formats:
        dest = week_dir / f"projections_{fmt}_{ts}.parquet"
        derived = derive_board(
            base, fmt, derived_from=src.name, season=season, week=week
        )
        if len(derived):
            # derive_board resolved season/week onto every row (from the path,
            # else the board's single value); stamp proj_* to match.
            derived = stamp_partition_keys(
                derived, int(derived["season"].iloc[0]), int(derived["week"].iloc[0])
            )
        _atomic_write(derived, dest)
        written.append(dest)
        logger.info("Derived %s -> %s", src.name, dest.name)
    return written


def derive_season(
    gold_dir: Path, season: int, week: Optional[int] = None
) -> Dict[int, List[Path]]:
    """Derive for every week dir of ``season`` (or just ``week``)."""
    result: Dict[int, List[Path]] = {}
    season_dir = gold_dir / "projections" / f"season={season}"
    for wd in sorted(season_dir.glob("week=*")):
        try:
            wk = int(wd.name.split("=", 1)[1])
        except (IndexError, ValueError):
            continue
        if week is not None and wk != week:
            continue
        paths = derive_week_dir(wd)
        if paths:
            result[wk] = paths
    return result
