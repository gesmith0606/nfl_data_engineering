"""
Service layer for reading and filtering player projections.

Supports two data backends:
  1. PostgreSQL -- when DATABASE_URL is set (production)
  2. Parquet    -- local file reads (development fallback)

Preseason Fallback
------------------
When the requested weekly Parquet for a *current or future* season is either
missing or older than ``WEEKLY_STALENESS_THRESHOLD_DAYS`` days, the service
automatically serves the preseason projections for that season instead.  The
response is labelled ``source="preseason_fallback"`` so callers can surface a
freshness indicator without breaking schema compatibility.

Historical seasons (``season < current year``) are never subject to this
check — their frozen data is intentional.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd

# src/ is importable via the web.api package bootstrap (web/api/__init__.py) --
# same convention game_service.py uses for game_archive.
from game_archive import get_player_game_log
from board_selection import generated_at
from board_selection import scoring_board as _shared_scoring_board

from src.sleeper_player_map import normalize_name

from ..config import (
    DATA_DIR,
    GOLD_PROJECTIONS_DIR,
    WEEKLY_STALENESS_THRESHOLD_DAYS,
    current_nfl_season,
)
from ..db import get_connection, is_db_enabled

logger = logging.getLogger(__name__)


def _comparison_delta(row) -> Optional[float]:
    """delta_vs_ours = mean(external sources present) - ours.

    Returns None when `ours` is missing or no external sources have data.
    Module-level (M-04 fix): avoids redefining on every request.
    """
    ours = row.get("ours")
    externals = [
        row.get(s) for s in ("espn", "sleeper", "yahoo") if pd.notna(row.get(s))
    ]
    if pd.isna(ours) or not externals:
        return None
    return round(sum(externals) / len(externals) - float(ours), 2)


@dataclass(frozen=True)
class ProjectionMetaInfo:
    """Upstream metadata for a projection read.

    ``data_as_of`` is the ISO 8601 UTC generation time (filename timestamp,
    else mtime) of the most recent parquet for
    the requested ``(season, week)``. ``source_path`` is the project-relative
    path to that parquet. Both are ``None`` when the PostgreSQL backend
    served the query (no filesystem origin).

    ``source`` is either ``"weekly"`` (normal path) or ``"preseason_fallback"``
    when the weekly file was missing / stale and the preseason projections for
    the season were served instead.
    """

    season: int
    week: int
    data_as_of: Optional[str]
    source_path: Optional[str]
    source: str = "weekly"
    latest_available_week: Optional[int] = None


# ---------------------------------------------------------------------------
# Parquet helpers (development fallback)
# ---------------------------------------------------------------------------


#: Gold filenames embed a YYYYMMDD_HHMMSS generation timestamp. Sort on it,
#: NOT on filesystem mtime: in the HF Spaces deployment the repo is cloned
#: fresh at build time, so every file shares the clone-time mtime and an
#: mtime sort picks an arbitrary file (this served the 2026-04-10 parquet
#: as "latest" in the 2026-06-12 incident).
_FILENAME_TS_RE = re.compile(r"(\d{8}_\d{6})")


def _filename_sort_key(p: Path) -> Tuple[str, str]:
    m = _FILENAME_TS_RE.search(p.name)
    return (m.group(1) if m else "", p.name)


def _latest_parquet(directory: Path, pattern: str = "*.parquet") -> Optional[Path]:
    """Return the newest Parquet in *directory* by filename-embedded timestamp.

    Args:
        directory: Directory to scan (non-recursive).
        pattern: Glob pattern; pass e.g. ``"projections_half_ppr_*.parquet"``
            to scope weekly reads to one scoring format.
    """
    parquets = sorted(directory.glob(pattern), key=_filename_sort_key)
    if not parquets:
        return None
    return parquets[-1]


def _scoring_board(directory: Path, scoring_format: str) -> Optional[Path]:
    """Newest weekly board for exactly *scoring_format*, never another format's.

    Older partitions hold unscoped files (no ``projections_<format>_`` prefix);
    those are still served for any format. But once a partition has
    scoring-named boards and none is for the requested format, return ``None``
    rather than a different format's points under this format's label (until
    2026-11, ppr/standard silently received half_ppr numbers). A derived
    ppr/standard board older than the newest half_ppr board is stale: None.

    The rule lives in ``src/board_selection.py`` so the graders use it too.
    """
    return _shared_scoring_board(directory, scoring_format)


# Project root anchored off this file: web/api/services/projection_service.py
# -> parents[0]=services, [1]=api, [2]=web, [3]=<project>
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _project_relative(path: Path) -> str:
    """Return *path* relative to the project root when possible, else absolute."""
    try:
        return str(path.resolve().relative_to(_PROJECT_ROOT))
    except ValueError:
        return str(path)


def _data_as_of(path: Path) -> Optional[str]:
    """ISO 8601 UTC generation time of *path*: its filename timestamp, else mtime.

    mtime alone is wrong in deployment: a fresh clone stamps every file with
    clone time.
    """
    ts = generated_at(path)
    return ts.isoformat() if ts is not None else None


# ---------------------------------------------------------------------------
# Preseason fallback helpers
# ---------------------------------------------------------------------------

#: Directory pattern for preseason projections (no week partition).
_PRESEASON_DIR_NAME = "preseason"


def _preseason_dir(season: int) -> Path:
    """Return the local preseason projections directory for ``season``."""
    return GOLD_PROJECTIONS_DIR / _PRESEASON_DIR_NAME / f"season={season}"


def _weekly_file_is_stale(parquet_path: Path) -> bool:
    """Return True when the file is older than the staleness threshold.

    Prefers the YYYYMMDD_HHMMSS timestamp embedded in the filename over
    filesystem mtime: in the HF Spaces deployment the repo is cloned fresh at
    build time, so mtime equals build time and would make every committed
    file — however old its contents — look fresh.
    """
    file_ts = generated_at(parquet_path)
    if file_ts is None:
        # File vanished between discovery and stat — treat as stale.
        return True
    age = datetime.now(tz=timezone.utc) - file_ts
    return age > timedelta(days=WEEKLY_STALENESS_THRESHOLD_DAYS)


def _should_apply_fallback(season: int) -> bool:
    """Return True when the preseason fallback is applicable for ``season``.

    Only current and future seasons warrant a freshness check.  Historical
    seasons have intentionally frozen data — treating them as stale would
    incorrectly return preseason projections in place of valid backtest data.

    "Current" is the NFL season, not the calendar year: in January the season
    that started the previous autumn is still being played (weeks 17-18 and
    the playoffs), and must keep its freshness protection.
    """
    return season >= current_nfl_season()


class ProjectionsNotPublished(FileNotFoundError):
    """The requested week has no weekly board yet, but the season has started.

    Subclasses ``FileNotFoundError`` so every existing caller that already
    handles "no data" keeps working, while the projections router can catch it
    first and answer with an explicit "not published" payload. Crucially the
    service never substitutes the preseason board (season totals) here.
    """

    def __init__(
        self,
        season: int,
        week: int,
        latest_week: Optional[int],
        week_has_other_format: bool = False,
    ):
        self.season = season
        self.week = week
        self.latest_week = latest_week
        # True when the week has a board, just not one servable for the
        # requested scoring format.
        self.week_has_other_format = week_has_other_format
        super().__init__(
            f"Week {week} projections for season={season} are not published yet"
            + (f"; latest available is week {latest_week}" if latest_week else "")
        )


def _weekly_boards(season: int) -> dict:
    """Map week -> newest parquet for every published weekly board."""
    season_dir = GOLD_PROJECTIONS_DIR / f"season={season}"
    boards: dict = {}
    if not season_dir.exists():
        return boards
    for week_dir in season_dir.glob("week=*"):
        try:
            wk = int(week_dir.name.split("=", 1)[1])
        except (IndexError, ValueError):
            continue
        path = _latest_parquet(week_dir)
        if path is not None:
            boards[wk] = path
    return boards


def _resolve_weekly_state(
    season: int, week: int, parquet_path: Optional[Path]
) -> Tuple[str, Optional[int]]:
    """Decide what a ``(season, week)`` request may serve.

    Returns ``(state, latest_available_week)`` where state is ``"weekly"``,
    ``"preseason_fallback"`` or ``"not_published"``.

    The preseason board (season totals) is only legitimate before the season's
    first weekly board exists. Once the season has started -- more than one
    weekly board, or any non-stale one -- a request for an unpublished week must
    never fall back to season totals, and an existing (merely old) board is
    served as-is rather than replaced by them.
    """
    if not _should_apply_fallback(season):
        return "weekly", None
    boards = _weekly_boards(season)
    latest = max(boards) if boards else None
    started = len(boards) > 1 or any(
        not _weekly_file_is_stale(p) for p in boards.values()
    )
    if parquet_path is not None:
        if started or not _weekly_file_is_stale(parquet_path):
            return "weekly", latest
        return "preseason_fallback", latest
    if started:
        return "not_published", latest
    return "preseason_fallback", latest


def _normalize_preseason_df(
    df: pd.DataFrame,
    season: int,
    week: int,
    scoring_format: str,
) -> pd.DataFrame:
    """Normalize a raw preseason DataFrame to match the weekly response schema.

    The preseason parquet uses different column names and lacks per-week stat
    projections (floor/ceiling).  This function:
      * renames columns to the weekly convention,
      * sets ``week`` to the requested week number,
      * synthesises ``projected_floor``/``projected_ceiling`` via the same
        position-specific variance factors used by the projection engine when
        a preseason file has neither column.

    Args:
        df: Raw DataFrame from the preseason parquet.
        season: Requested NFL season year.
        week: Requested NFL week number (1-18).
        scoring_format: Scoring format string (ppr / half_ppr / standard).

    Returns:
        Normalised DataFrame whose columns are compatible with
        ``_df_to_projection_list`` in the router.
    """
    rename_map = {
        "recent_team": "team",
        "passing_yards": "proj_pass_yards",
        "passing_tds": "proj_pass_tds",
        "rushing_yards": "proj_rush_yards",
        "rushing_tds": "proj_rush_tds",
        "receptions": "proj_rec",
        "receiving_yards": "proj_rec_yards",
        "receiving_tds": "proj_rec_tds",
        "interceptions": "proj_interceptions",
        "targets": "proj_targets",
        "carries": "proj_carries",
        # Preseason-specific names
        "projected_season_points": "projected_points",
        "proj_season": "season",
    }
    df = df.rename(columns={k: v for k, v in rename_map.items() if k in df.columns})

    # Set season/week to the requested slice so the API envelope is honest.
    df["season"] = season
    df["week"] = week
    df["scoring_format"] = scoring_format

    # Derive floor/ceiling from projected_points when the preseason file does
    # not carry them.  Variance factors mirror projection_engine.py defaults.
    _POSITION_VARIANCE = {"QB": 0.45, "RB": 0.40, "WR": 0.38, "TE": 0.35}
    _DEFAULT_VARIANCE = 0.40

    if "projected_points" in df.columns:
        if "projected_floor" not in df.columns:
            variance = df["position"].map(_POSITION_VARIANCE).fillna(_DEFAULT_VARIANCE)
            df["projected_floor"] = (df["projected_points"] * (1.0 - variance)).round(2)

        if "projected_ceiling" not in df.columns:
            variance = df["position"].map(_POSITION_VARIANCE).fillna(_DEFAULT_VARIANCE)
            df["projected_ceiling"] = (df["projected_points"] * (1.0 + variance)).round(
                2
            )

    # Ensure projected_points >= 0 (business rule for skill positions).
    if "projected_points" in df.columns:
        df["projected_points"] = df["projected_points"].clip(lower=0)

    return df


def _get_preseason_projections_parquet(
    season: int,
    week: int,
    scoring_format: str,
    position: Optional[str] = None,
    team: Optional[str] = None,
    limit: int = 200,
) -> pd.DataFrame:
    """Read preseason projections for ``season`` and normalise to weekly schema.

    Args:
        season: NFL season year.
        week: Requested week number — stamped onto every row so the response
            envelope remains consistent (actual projections are season-level).
        scoring_format: One of ppr / half_ppr / standard.
        position: Optional position filter.
        team: Optional team abbreviation filter.
        limit: Maximum rows to return.

    Returns:
        Normalised DataFrame ready for ``_df_to_projection_list``.

    Raises:
        FileNotFoundError: When no preseason parquet exists for ``season``.
    """
    preseason_dir = _preseason_dir(season)
    if not preseason_dir.exists():
        raise FileNotFoundError(f"No preseason projection data for season={season}")

    # Scoring-scoped filenames (season_proj_{scoring}_*.parquet) landed
    # 2026-08 after a --scoring ppr regeneration silently became "latest" for
    # every caller regardless of requested scoring_format (points were read
    # as-is and merely relabelled below -- WR mean drift-gate incident).
    # Fall back to the legacy unscored glob for archives written before that.
    parquet_path = _latest_parquet(
        preseason_dir, pattern=f"season_proj_{scoring_format}_*.parquet"
    )
    if parquet_path is None:
        parquet_path = _latest_parquet(preseason_dir)
    if parquet_path is None:
        raise FileNotFoundError(f"No preseason parquet files in {preseason_dir}")

    logger.info(
        "Preseason fallback: reading %s for season=%s week=%s",
        parquet_path,
        season,
        week,
    )
    df = pd.read_parquet(parquet_path)
    df = _normalize_preseason_df(df, season, week, scoring_format)

    if position:
        df = df[df["position"].str.upper() == position.upper()]
    if team and "team" in df.columns:
        df = df[df["team"].str.upper() == team.upper()]

    df = df.sort_values("projected_points", ascending=False).head(limit)
    return df


def get_preseason_projections(
    season: int,
    scoring_format: str,
    position: Optional[str] = None,
    team: Optional[str] = None,
    limit: int = 200,
) -> pd.DataFrame:
    """Explicitly read the preseason SEASON-TOTAL board (week stamped as 1).

    For season-long views (the Season Rankings page) that previously relied on
    the implicit week-1 fallback. Raises ``FileNotFoundError`` if absent.
    """
    return _get_preseason_projections_parquet(
        season, 1, scoring_format, position, team, limit
    )


def get_projection_meta(
    season: int, week: int, scoring_format: Optional[str] = None
) -> ProjectionMetaInfo:
    """Return source-parquet metadata for a given season/week.

    Never raises: when no data exists, returns a ``ProjectionMetaInfo`` with
    ``data_as_of=None`` and ``source_path=None`` so the caller can still echo
    the requested slice in the response envelope.
    """
    if is_db_enabled():
        # Postgres backend — no filesystem origin.
        return ProjectionMetaInfo(
            season=season, week=week, data_as_of=None, source_path=None
        )

    week_dir = GOLD_PROJECTIONS_DIR / f"season={season}" / f"week={week}"
    if not week_dir.exists():
        parquet_path = None
    elif scoring_format:
        parquet_path = _scoring_board(week_dir, scoring_format)
    else:
        parquet_path = _latest_parquet(week_dir)

    # Mirror the _get_projections_parquet decision so the envelope reports
    # the file actually served, not the one that was requested.
    state, latest_week = _resolve_weekly_state(season, week, parquet_path)
    if state == "not_published":
        return ProjectionMetaInfo(
            season=season,
            week=week,
            data_as_of=None,
            source_path=None,
            source="not_published",
            latest_available_week=latest_week,
        )
    if state == "preseason_fallback":
        preseason_dir = _preseason_dir(season)
        preseason_path = (
            _latest_parquet(preseason_dir) if preseason_dir.exists() else None
        )
        if preseason_path is not None:
            return ProjectionMetaInfo(
                season=season,
                week=week,
                data_as_of=_data_as_of(preseason_path),
                source_path=_project_relative(preseason_path),
                source="preseason_fallback",
                latest_available_week=latest_week,
            )

    if parquet_path is None:
        return ProjectionMetaInfo(
            season=season, week=week, data_as_of=None, source_path=None
        )

    return ProjectionMetaInfo(
        season=season,
        week=week,
        data_as_of=_data_as_of(parquet_path),
        source_path=_project_relative(parquet_path),
    )


def get_latest_slice() -> ProjectionMetaInfo:
    """Return the latest (season, week) across **all** projection seasons.

    Phase 66 / v7.0 graceful defaulting helper used by ``/api/lineups`` and
    any downstream that needs "latest played anywhere" without knowing the
    current season ahead of time.

    Returns ``ProjectionMetaInfo(season=0, week=None, ...)`` when no data
    exists. Never raises.
    """
    if not GOLD_PROJECTIONS_DIR.exists():
        return ProjectionMetaInfo(
            season=0, week=None, data_as_of=None, source_path=None  # type: ignore[arg-type]
        )

    best: Optional[ProjectionMetaInfo] = None
    for season_dir in GOLD_PROJECTIONS_DIR.glob("season=*"):
        try:
            season_num = int(season_dir.name.split("=", 1)[1])
        except (IndexError, ValueError):
            continue
        candidate = get_latest_week(season_num)
        if candidate.week is None:
            continue
        if best is None or (candidate.season, candidate.week) > (
            best.season,
            best.week or 0,
        ):
            best = candidate

    if best is None:
        return ProjectionMetaInfo(
            season=0, week=None, data_as_of=None, source_path=None  # type: ignore[arg-type]
        )
    return best


def get_latest_week(season: int) -> ProjectionMetaInfo:
    """Scan ``data/gold/projections/season=<season>/week=*/`` and return the
    highest week number that has at least one parquet file.

    Returns ``ProjectionMetaInfo(week=None, data_as_of=None, source_path=None)``
    when no data exists for the requested season. Never raises — callers
    always receive a typed response even during the offseason.
    """
    season_dir = GOLD_PROJECTIONS_DIR / f"season={season}"
    if not season_dir.exists():
        return _latest_week_preseason_fallback(season)

    best_week: Optional[int] = None
    best_path: Optional[Path] = None
    best_as_of: Optional[str] = None
    for week_dir in season_dir.glob("week=*"):
        try:
            week_num = int(week_dir.name.split("=", 1)[1])
        except (IndexError, ValueError):
            continue
        parquet_path = _latest_parquet(week_dir)
        if parquet_path is None:
            continue
        if best_week is None or week_num > best_week:
            as_of = _data_as_of(parquet_path)
            if as_of is None:
                # Race: file deleted between glob and stat. Skip silently.
                continue
            best_week = week_num
            best_path = parquet_path
            best_as_of = as_of

    if best_week is None or best_path is None:
        return _latest_week_preseason_fallback(season)

    return ProjectionMetaInfo(
        season=season,
        week=best_week,
        data_as_of=best_as_of,
        source_path=_project_relative(best_path),
    )


def _latest_week_preseason_fallback(season: int) -> ProjectionMetaInfo:
    """Resolve latest-week from the preseason vintage when no weekly slice exists.

    In the offseason ``projections/preseason/season=<season>/`` is the only
    Gold slice for the upcoming season (the ``season=<season>/week=N`` dirs
    don't exist until week 1 is generated). Report it as week 1 — the
    projections UI keys its default week off this endpoint, and week-1
    requests already serve the preseason file via the projections fallback.
    Returns the week=None envelope when the preseason slice is also absent.
    """
    preseason_dir = GOLD_PROJECTIONS_DIR / "preseason" / f"season={season}"
    preseason_path = _latest_parquet(preseason_dir) if preseason_dir.exists() else None
    if preseason_path is None:
        return ProjectionMetaInfo(
            season=season, week=None, data_as_of=None, source_path=None  # type: ignore[arg-type]
        )
    return ProjectionMetaInfo(
        season=season,
        week=1,
        data_as_of=_data_as_of(preseason_path),
        source_path=_project_relative(preseason_path),
        # Future-safe: LatestWeekResponse doesn't serialise source today,
        # but if it ever does this path must not claim to be "weekly".
        source="preseason_fallback",
    )


def _normalize_partition_keys(
    df: pd.DataFrame, season: int, week: int, source: Path
) -> pd.DataFrame:
    """Serve the partition's season/week on every archived row.

    The 2026 Week 15 half_ppr board has a null ``season`` on 391 of 396 rows,
    which the router serialized as season 0. The file sits under
    ``season=/week=`` so those keys are authoritative: nulls are filled from
    them, and a disagreeing value is logged and overwritten.
    """
    for col, val in (("season", season), ("week", week)):
        if col in df.columns:
            present = pd.to_numeric(df[col], errors="coerce").dropna()
            if (present != val).any():
                logger.warning(
                    "%s: %s values %s disagree with partition %s=%s; serving the "
                    "partition value",
                    source,
                    col,
                    sorted(present[present != val].astype(int).unique().tolist()),
                    col,
                    val,
                )
        df[col] = int(val)
    return df


def _get_projections_parquet(
    season: int,
    week: int,
    scoring_format: str,
    position: Optional[str] = None,
    team: Optional[str] = None,
    limit: int = 200,
) -> pd.DataFrame:
    """Read projections from local Parquet files.

    For current/future seasons, falls back to the preseason projections
    when the weekly parquet is missing or stale (see module docstring).
    """
    week_dir = GOLD_PROJECTIONS_DIR / f"season={season}" / f"week={week}"
    # Prefer the file matching the requested scoring format; fall back to any
    # parquet for older partitions written before scoring-named files existed.
    parquet_path = None
    if week_dir.exists():
        parquet_path = _scoring_board(week_dir, scoring_format)

    state, latest_week = _resolve_weekly_state(season, week, parquet_path)
    if state == "not_published":
        raise ProjectionsNotPublished(
            season,
            week,
            latest_week,
            week_has_other_format=week in _weekly_boards(season),
        )
    if state == "preseason_fallback":
        try:
            return _get_preseason_projections_parquet(
                season, week, scoring_format, position, team, limit
            )
        except FileNotFoundError:
            if parquet_path is None:
                raise FileNotFoundError(
                    f"No projection data for season={season} week={week} "
                    f"and no preseason data to fall back to"
                )
            logger.warning(
                "Weekly parquet %s is stale but no preseason data exists "
                "for season=%s; serving the stale file",
                parquet_path,
                season,
            )

    if parquet_path is None:
        raise FileNotFoundError(f"No projection data for season={season} week={week}")

    logger.info("Reading projections from %s", parquet_path)
    df = pd.read_parquet(parquet_path)

    rename_map = {
        "recent_team": "team",
        # Parquet stat columns are unprefixed; map to the proj_ names the router expects
        "passing_yards": "proj_pass_yards",
        "passing_tds": "proj_pass_tds",
        "rushing_yards": "proj_rush_yards",
        "rushing_tds": "proj_rush_tds",
        "receptions": "proj_rec",
        "receiving_yards": "proj_rec_yards",
        "receiving_tds": "proj_rec_tds",
        "interceptions": "proj_interceptions",
        "targets": "proj_targets",
        "carries": "proj_carries",
        # Preseason uses projected_season_points; normalize to projected_points
        "projected_season_points": "projected_points",
        "proj_season": "season",
        "proj_week": "week",
    }
    # Gold weekly boards write the stat columns already ``proj_``-prefixed
    # (proj_passing_yards, proj_receptions, ...), which the unprefixed map above
    # never matched -> every per-stat field served null.
    rename_map.update(
        {
            "proj_passing_yards": "proj_pass_yards",
            "proj_passing_tds": "proj_pass_tds",
            "proj_rushing_yards": "proj_rush_yards",
            "proj_rushing_tds": "proj_rush_tds",
            "proj_receptions": "proj_rec",
            "proj_receiving_yards": "proj_rec_yards",
            "proj_receiving_tds": "proj_rec_tds",
        }
    )
    # Weekly boards carry both ``season``/``week`` and ``proj_season``/
    # ``proj_week``; renaming the latter onto the former made duplicate columns,
    # so row.get("season") returned a Series and the router coerced it to 0.
    for src, dst in (("proj_season", "season"), ("proj_week", "week")):
        if src in df.columns and dst in df.columns:
            df = df.drop(columns=[src])
    df = df.rename(columns={k: v for k, v in rename_map.items() if k in df.columns})
    df = df.loc[:, ~df.columns.duplicated()]
    df = _normalize_partition_keys(df, season, week, parquet_path)
    df["scoring_format"] = scoring_format

    if position:
        df = df[df["position"].str.upper() == position.upper()]
    if team:
        df = df[df["team"].str.upper() == team.upper()]

    df = df.sort_values("projected_points", ascending=False).head(limit)
    return df


_SEARCH_COLUMNS = ["player_id", "player_name", "team", "position"]
_SEARCH_POSITIONS = ("QB", "RB", "FB", "WR", "TE", "K")


def _name_key(name: str) -> str:
    """Letters and digits only, lower case: "J.Allen" -> "jallen"."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


@lru_cache(maxsize=8)
def _read_player_names(paths: Tuple[str, ...]) -> pd.DataFrame:
    """One row per player from Bronze files, the first file listed winning.

    Cached by path: ingestion writes a new timestamped file each run.
    """
    frames = []
    for path in paths:
        df = pd.read_parquet(path)
        if "player_display_name" in df.columns:  # weekly stats, one row per game
            df = df.assign(
                short_name=df["player_name"],  # as the boards write it
                player_name=df["player_display_name"],
                team=df["recent_team"],
                points=df.groupby("player_id")["fantasy_points_ppr"].transform("sum"),
            )
            df = df.sort_values("week", kind="stable").drop_duplicates(
                "player_id", keep="last"
            )
        else:
            df = df.assign(short_name=None, points=0.0)
        frames.append(df[[*_SEARCH_COLUMNS, "short_name", "points"]])
    names = pd.concat(frames, ignore_index=True)
    names = names[names["position"].isin(_SEARCH_POSITIONS)]
    names = names.dropna(subset=["player_id", "player_name"])
    names = names.drop_duplicates("player_id").reset_index(drop=True)
    # Every spelling a player goes by, as "|joshallen|jallen|". Normalizing turns
    # Tony into Anthony, so the name as written is kept too.
    raw = names["player_name"].map(_name_key)
    tokens = names["player_name"].map(normalize_name).str.split()
    full = tokens.str.join("")
    initials = raw.str[:1] + tokens.str[1:].str.join("")  # roster files have no short
    short = names["short_name"].map(_name_key, na_action="ignore").fillna(initials)
    names["keys"] = "|" + full + "|" + raw + "|" + short + "|"
    return names


def _player_names(season: int) -> Optional[pd.DataFrame]:
    """Full names, GSIS ids, team and position for *season*, or None.

    Weekly stats hold everyone who has played, this year's rookies and injured
    players included; the roster file adds those who have not. Projection
    boards are no use here: they shorten names and drop injured players.
    """
    players = DATA_DIR / "bronze" / "players"
    paths = []
    for directory in (players / "weekly", players / "rosters"):
        season_dir = directory / f"season={season}"
        files = sorted(season_dir.glob("*.parquet"), key=lambda p: p.stem[-15:])
        if files:
            paths.append(str(files[-1]))
    return _read_player_names(tuple(paths)) if paths else None


def _search_player_names(names: pd.DataFrame, query: str) -> pd.DataFrame:
    """Players matching *query*: exact names first, then most points scored."""
    keys = {_name_key(query), normalize_name(query).replace(" ", "")} - {""}
    if not keys:
        return names.iloc[0:0][_SEARCH_COLUMNS]
    match = names["keys"].map(lambda known: any(k in known for k in keys))
    exact = names["keys"].map(lambda known: any(f"|{k}|" in known for k in keys))
    hits = names.assign(exact=exact)[match].sort_values(
        ["exact", "points"], ascending=False, kind="stable"
    )
    return hits[_SEARCH_COLUMNS].head(50)


def _search_players_parquet(
    query: str,
    season: int,
    week: int,
) -> pd.DataFrame:
    """Search players from local Parquet files."""
    week_dir = GOLD_PROJECTIONS_DIR / f"season={season}" / f"week={week}"
    if not week_dir.exists():
        raise FileNotFoundError(f"No projection data for season={season} week={week}")

    parquet_path = _latest_parquet(week_dir)
    if parquet_path is None:
        raise FileNotFoundError(f"No parquet files in {week_dir}")

    df = pd.read_parquet(parquet_path)
    df = df.rename(columns={"recent_team": "team"})

    mask = df["player_name"].str.lower().str.contains(query.lower(), na=False)
    results = df.loc[mask, ["player_id", "player_name", "team", "position"]]
    return results.drop_duplicates().head(50)


# ---------------------------------------------------------------------------
# PostgreSQL helpers (production)
# ---------------------------------------------------------------------------


def _get_projections_db(
    season: int,
    week: int,
    scoring_format: str,
    position: Optional[str] = None,
    team: Optional[str] = None,
    limit: int = 200,
) -> pd.DataFrame:
    """Read projections from PostgreSQL."""
    conditions = [
        "season = %s",
        "week = %s",
        "scoring_format = %s",
    ]
    params: list = [season, week, scoring_format]

    if position:
        conditions.append("UPPER(position) = UPPER(%s)")
        params.append(position)
    if team:
        conditions.append("UPPER(team) = UPPER(%s)")
        params.append(team)

    where = " AND ".join(conditions)
    params.append(limit)

    sql = (
        f"SELECT * FROM projections WHERE {where} "
        f"ORDER BY projected_points DESC LIMIT %s"
    )

    with get_connection() as conn:
        df = pd.read_sql_query(sql, conn, params=params)
    return df


def _search_players_db(
    query: str,
    season: int,
    week: int,
) -> pd.DataFrame:
    """Search players from PostgreSQL."""
    sql = (
        "SELECT DISTINCT player_id, player_name, team, position "
        "FROM projections "
        "WHERE season = %s AND week = %s "
        "  AND LOWER(player_name) LIKE LOWER(%s) "
        "LIMIT 50"
    )
    with get_connection() as conn:
        df = pd.read_sql_query(sql, conn, params=[season, week, f"%{query}%"])
    return df


# ---------------------------------------------------------------------------
# Public API (auto-selects backend)
# ---------------------------------------------------------------------------


def get_projections(
    season: int,
    week: int,
    scoring_format: str,
    position: Optional[str] = None,
    team: Optional[str] = None,
    limit: int = 200,
) -> pd.DataFrame:
    """Load cached projections and return a filtered DataFrame.

    Tries PostgreSQL when DATABASE_URL is set; falls back to Parquet on any
    DB error (covers bad credentials, network failures, or stale pool state
    across worker processes).

    Args:
        season: NFL season year.
        week: Week number (1-18).
        scoring_format: One of ppr / half_ppr / standard.
        position: Optional position filter (QB/RB/WR/TE/K).
        team: Optional team abbreviation filter.
        limit: Maximum rows to return (default 200).

    Returns:
        DataFrame with projection data, sorted by projected_points desc.

    Raises:
        FileNotFoundError: If no data exists for the given season/week.
    """
    if is_db_enabled():
        try:
            logger.debug("Using PostgreSQL backend for projections")
            return _get_projections_db(
                season, week, scoring_format, position, team, limit
            )
        except Exception as exc:
            logger.warning("PostgreSQL read failed (%s); falling back to Parquet", exc)
    logger.debug("Using Parquet backend for projections")
    return _get_projections_parquet(season, week, scoring_format, position, team, limit)


def _resolve_comparison_slice(
    silver_root: Path, season: int, week: int
) -> Tuple[Optional[Path], int, int, bool]:
    """Find the external_projections Silver parquet for (season, week).

    ``weekly-external-projections.yml`` ingests ESPN/Sleeper/Yahoo on its own
    cron, independent of our Gold projections, and can lag or gap behind the
    requested slice (P1 audit 2026-08-01: 2026 has no partition at all yet).
    Walk back to the latest available (season, week) at or before the
    request — mirroring the fallback convention already used by
    ``team_defense_service._load_positional`` / ``team_roster_service`` —
    instead of silently returning an all-empty/all-null comparison for a slice
    that was never going to have data.

    Returns ``(path, resolved_season, resolved_week, fallback)``. ``path`` is
    ``None`` when no external_projections Silver data exists for any slice.
    """
    week_dir = silver_root / f"season={season}" / f"week={week:02d}"
    exact = _latest_parquet(week_dir) if week_dir.exists() else None
    if exact is not None:
        return exact, season, week, False

    candidates: list[Tuple[int, int, Path]] = []
    if silver_root.exists():
        for season_dir in silver_root.glob("season=*"):
            try:
                s = int(season_dir.name.split("=", 1)[1])
            except (IndexError, ValueError):
                continue
            for wk_dir in season_dir.glob("week=*"):
                try:
                    w = int(wk_dir.name.split("=", 1)[1])
                except (IndexError, ValueError):
                    continue
                p = _latest_parquet(wk_dir)
                if p is not None:
                    candidates.append((s, w, p))

    if not candidates:
        return None, season, week, False

    at_or_before = [c for c in candidates if (c[0], c[1]) <= (season, week)]
    pool = at_or_before or candidates
    resolved_season, resolved_week, path = max(pool, key=lambda c: (c[0], c[1]))
    return path, resolved_season, resolved_week, True


def get_comparison(
    season: int,
    week: int,
    scoring_format: str = "half_ppr",
    position: Optional[str] = None,
    limit: int = 200,
) -> dict:
    """Read the latest external_projections Silver Parquet and pivot to wide format.

    Returns a dict matching the ProjectionComparison Pydantic model. Falls back
    to the latest available (season, week) slice — with ``fallback``/
    ``fallback_season``/``fallback_week`` set — when the requested one has no
    data, and to an empty rows list only when NO slice has ever been
    ingested (D-06 fail-open).

    Args:
        season: NFL season year.
        week: NFL week number.
        scoring_format: Scoring format (ppr / half_ppr / standard).
        position: Optional position filter (QB/RB/WR/TE/K).
        limit: Max rows to return.

    Returns:
        Dict with keys: season, week, scoring_format, rows, source_labels,
        data_as_of, fallback, fallback_season, fallback_week.
    """
    # C-01 fix: anchor to NFL_DATA_DIR (env-overridable, __file__-resolved)
    # instead of CWD. Railway uvicorn's CWD is not the repo root.
    silver_root = DATA_DIR / "silver" / "external_projections"

    source_labels = {
        "ours": "Our projections",
        "espn": "ESPN",
        "sleeper": "Sleeper",
        "yahoo": "Yahoo via FantasyPros consensus",
    }
    data_as_of = {}

    latest, resolved_season, resolved_week, fallback = _resolve_comparison_slice(
        silver_root, season, week
    )
    fallback_fields = {
        "fallback": fallback,
        "fallback_season": resolved_season if fallback else None,
        "fallback_week": resolved_week if fallback else None,
    }
    if latest is None:
        return {
            "season": season,
            "week": week,
            "scoring_format": scoring_format,
            "rows": [],
            "source_labels": source_labels,
            "data_as_of": data_as_of,
            **fallback_fields,
        }

    try:
        long = pd.read_parquet(latest)
    except Exception as exc:
        logger.warning("Could not read external Silver %s: %s", latest, exc)
        return {
            "season": season,
            "week": week,
            "scoring_format": scoring_format,
            "rows": [],
            "source_labels": source_labels,
            "data_as_of": data_as_of,
            **fallback_fields,
        }

    # Filter to scoring format
    if "scoring_format" in long.columns:
        long = long[long["scoring_format"] == scoring_format]

    # Per-source freshness for the chip (max projected_at per source)
    if "projected_at" in long.columns:
        for src, group in long.groupby("source"):
            try:
                data_as_of[str(src)] = str(group["projected_at"].max())
            except Exception as exc:
                logger.debug("Could not compute data_as_of for source=%s: %s", src, exc)

    if long.empty:
        return {
            "season": season,
            "week": week,
            "scoring_format": scoring_format,
            "rows": [],
            "source_labels": source_labels,
            "data_as_of": data_as_of,
            **fallback_fields,
        }

    # Pivot wide: index = (player_id, player_name, position, team), columns = source
    # Map yahoo_proxy_fp → yahoo for the API surface (provenance preserved in source_labels).
    long = long.copy()
    long["source"] = long["source"].replace({"yahoo_proxy_fp": "yahoo"})

    # Aggregate duplicates with mean (rare — different ingest passes for same week)
    grouped = long.groupby(
        ["player_id", "player_name", "position", "team", "source"],
        dropna=False,
        as_index=False,
    )["projected_points"].mean()

    wide = grouped.pivot_table(
        index=["player_id", "player_name", "position", "team"],
        columns="source",
        values="projected_points",
        aggfunc="first",
    ).reset_index()
    wide.columns.name = None

    # Ensure all 4 source columns exist
    for src in ("ours", "espn", "sleeper", "yahoo"):
        if src not in wide.columns:
            wide[src] = None

    # Overlay live "ours" projections for the RESOLVED slice. The archived
    # Silver snapshot's "ours" rows are only as fresh as whatever Gold
    # weekly parquet existed at ingestion time -- for old fallback slices
    # (e.g. the external-projections cron ran before our own weekly Gold
    # projections for that week were generated) "ours" can be permanently
    # empty even though live Gold data exists today. A live lookup keyed on
    # the same (resolved_season, resolved_week) the externals resolved to
    # always wins when available; the archived value is kept as-is when live
    # data can't be found (e.g. Gold history has since been pruned).
    try:
        live_ours = get_projections(
            resolved_season, resolved_week, scoring_format, limit=1000
        )
    except FileNotFoundError:
        live_ours = None
    if (
        live_ours is not None
        and not live_ours.empty
        and "player_id" in live_ours.columns
    ):
        ours_map = dict(
            zip(live_ours["player_id"].astype(str), live_ours["projected_points"])
        )
        wide["ours"] = (
            wide["player_id"].astype(str).map(ours_map).combine_first(wide["ours"])
        )

    wide["delta_vs_ours"] = wide.apply(_comparison_delta, axis=1)

    if position:
        wide = wide[wide["position"] == position.upper()]

    # Sort by ours desc (then by mean of externals)
    wide = wide.sort_values(by="ours", ascending=False, na_position="last").head(limit)

    rows = []
    for _, row in wide.iterrows():

        def _f(x):
            return float(x) if pd.notna(x) else None

        rows.append(
            {
                "player_id": (
                    str(row["player_id"]) if pd.notna(row["player_id"]) else ""
                ),
                "player_name": str(row.get("player_name") or ""),
                "position": (
                    str(row["position"]) if pd.notna(row.get("position")) else None
                ),
                "team": str(row["team"]) if pd.notna(row.get("team")) else None,
                "ours": _f(row.get("ours")),
                "espn": _f(row.get("espn")),
                "sleeper": _f(row.get("sleeper")),
                "yahoo": _f(row.get("yahoo")),
                "delta_vs_ours": _f(row.get("delta_vs_ours")),
            }
        )

    return {
        "season": season,
        "week": week,
        "scoring_format": scoring_format,
        "rows": rows,
        "source_labels": source_labels,
        "data_as_of": data_as_of,
        **fallback_fields,
    }


def search_players(
    query: str,
    season: int,
    week: Optional[int],
) -> pd.DataFrame:
    """Search for players whose name matches *query* (case-insensitive).

    Searches the season's full player names. Only when Bronze has no names
    for the season does it search that week's board (PostgreSQL first, then
    Parquet).

    Args:
        query: Partial player name to search for.
        season: NFL season year.
        week: Week of the board to fall back to, if any.

    Returns:
        DataFrame of matching players (player_id, player_name, team, position).

    Raises:
        FileNotFoundError: If no data exists.
    """
    names = _player_names(season)
    if names is not None:
        return _search_player_names(names, query)
    if week is None:
        raise FileNotFoundError(f"No player names for season={season}")
    if is_db_enabled():
        try:
            return _search_players_db(query, season, week)
        except Exception as exc:
            logger.warning(
                "PostgreSQL search failed (%s); falling back to Parquet", exc
            )
    return _search_players_parquet(query, season, week)


# ---------------------------------------------------------------------------
# Player projection-history (projected vs actual overlay, Parquet-only --
# there is no Postgres actuals table, matching game_archive's Parquet-only
# design for player-log data)
# ---------------------------------------------------------------------------

_PROJECTION_HISTORY_MAX_WEEK = 18


def _sf(val) -> Optional[float]:
    """Coerce a value to float, mapping NaN/None/unparsable to None."""
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _ss(val) -> Optional[str]:
    """Coerce a value to str, mapping NaN/None/empty to None."""
    if val is None:
        return None
    try:
        if val != val:  # NaN check
            return None
    except (TypeError, ValueError):
        pass
    s = str(val)
    return None if s.lower() in ("nan", "none", "") else s


def get_player_projection_weeks(
    player_id: str,
    season: int,
    scoring_format: str = "half_ppr",
) -> Tuple[Dict[int, dict], bool]:
    """Scan every archived Gold projection week for `season` for one player.

    Reads ``GOLD_PROJECTIONS_DIR/season=<season>/week=<1..18>/`` -- the same
    per-week Gold partitions ``scripts/weekly_grading_report.py`` reads for
    grading -- and pulls out this player's ``projected_points``/floor/ceiling
    plus identity columns for each week a matching row is found.

    Args:
        player_id: NFL player ID.
        season: NFL season year.
        scoring_format: ppr / half_ppr / standard -- prefers the
            scoring-specific parquet, falling back to any parquet in the
            week dir (mirrors ``_get_projections_parquet``).

    Returns:
        Tuple of:
          - Dict mapping week number -> dict with projected_points,
            projected_floor, projected_ceiling, player_name, team, position.
            Only weeks where this player_id matched a row are included.
          - bool: True when at least one week directory under the season
            had a non-empty parquet (regardless of whether it matched this
            player) -- lets the caller distinguish "no archived projections
            for this season at all" from "player not in this season's data".
    """
    season_dir = GOLD_PROJECTIONS_DIR / f"season={season}"
    weeks_map: Dict[int, dict] = {}
    season_has_data = False

    if not season_dir.exists():
        return weeks_map, season_has_data

    for week in range(1, _PROJECTION_HISTORY_MAX_WEEK + 1):
        week_dir = season_dir / f"week={week}"
        if not week_dir.exists():
            continue

        parquet_path = _scoring_board(week_dir, scoring_format)
        if parquet_path is None:
            continue

        try:
            df = pd.read_parquet(parquet_path)
        except Exception as exc:
            logger.warning(
                "Could not read projections parquet %s: %s", parquet_path, exc
            )
            continue

        if df.empty:
            continue
        season_has_data = True

        if "recent_team" in df.columns and "team" not in df.columns:
            df = df.rename(columns={"recent_team": "team"})
        if (
            "projected_season_points" in df.columns
            and "projected_points" not in df.columns
        ):
            df = df.rename(columns={"projected_season_points": "projected_points"})

        match = df[df["player_id"].astype(str) == str(player_id)]
        if match.empty:
            continue

        row = match.iloc[0]
        weeks_map[week] = {
            "projected_points": _sf(row.get("projected_points")),
            "projected_floor": _sf(row.get("projected_floor")),
            "projected_ceiling": _sf(row.get("projected_ceiling")),
            "player_name": _ss(row.get("player_name")),
            "team": _ss(row.get("team")),
            "position": _ss(row.get("position")),
        }

    return weeks_map, season_has_data


def get_player_projection_history(
    player_id: str,
    season: int,
    scoring_format: str = "half_ppr",
) -> dict:
    """Merge per-week Gold projections with Bronze actuals for one player.

    Data sources (see module + ``game_archive`` docstrings):
      - Projected: ``data/gold/projections/season=<season>/week=<1..18>/``
        (committed to git, deployed to the HF Spaces image).
      - Actual: ``game_archive.get_player_game_log`` reads
        ``data/bronze/players/weekly/season=<season>`` -- NOT committed to
        git and NOT copied by any deploy image (see ``deploy/huggingface/``
        and ``web/Dockerfile``), so ``actual_points`` will be null for every
        week in the current deployed backend until that path is added to
        the .gitignore allowlist the way TD-08/TD-09 did for other Bronze
        paths. This function still serves the projected side honestly.

    Args:
        player_id: NFL player ID.
        season: NFL season year (caller should restrict to >= 2016 --
            ``game_archive`` has no actuals before that).
        scoring_format: ppr / half_ppr / standard.

    Returns:
        Dict shaped for ``PlayerProjectionHistoryResponse``: player_id,
        player_name, team, position, season, scoring_format, weeks (list of
        per-week dicts), reason.

    Raises:
        FileNotFoundError: When archived data exists for this season (on
            either side) but none of it matches `player_id` -- the router
            translates this to 404, consistent with sibling player/game
            endpoints.
    """
    proj_weeks, season_has_proj_data = get_player_projection_weeks(
        player_id, season, scoring_format
    )

    actuals_by_week: Dict[int, Optional[float]] = {}
    actuals_available = False
    try:
        log_df = get_player_game_log(player_id, season, scoring_format)
        actuals_available = True  # season is in the supported stats range
        if not log_df.empty:
            for _, row in log_df.iterrows():
                actuals_by_week[int(row["week"])] = _sf(row.get("fantasy_points"))
    except FileNotFoundError:
        # Season predates player-stats coverage, or the local Bronze
        # partition simply isn't present (dev/deploy data gap -- see
        # docstring above). Either way: no actuals signal for this season.
        pass

    weeks_set = sorted(set(proj_weeks) | set(actuals_by_week))

    known = _player_names(season)
    if known is not None:
        known = known[known["player_id"] == player_id]
    identity = {} if known is None or known.empty else known.iloc[0].to_dict()

    if not weeks_set:
        if identity:  # on a roster, but no games and never projected
            return {
                **{k: identity[k] for k in _SEARCH_COLUMNS},
                "season": season,
                "scoring_format": scoring_format,
                "weeks": [],
                "reason": f"No games or projections yet in {season}.",
            }
        if season_has_proj_data or actuals_available:
            # The season has archived data (for someone) but nothing
            # matched this player_id on either side -- likely a bad/unknown
            # player_id rather than a genuinely data-free season.
            raise FileNotFoundError(
                f"Player {player_id} not found in season={season} "
                f"projection or actuals history"
            )
        return {
            "player_id": player_id,
            "player_name": None,
            "team": None,
            "position": None,
            "season": season,
            "scoring_format": scoring_format,
            "weeks": [],
            "reason": (
                f"No archived projections or actuals found for season={season}."
            ),
        }

    player_name = team = position = None
    for week in sorted(proj_weeks):
        p = proj_weeks[week]
        player_name = p.get("player_name") or player_name
        team = p.get("team") or team
        position = p.get("position") or position
    # Played, but never projected: the actuals carry no name.
    player_name = player_name or identity.get("player_name")
    team = team or identity.get("team")
    position = position or identity.get("position")

    weeks = [
        {
            "week": week,
            "projected_points": proj_weeks.get(week, {}).get("projected_points"),
            "actual_points": actuals_by_week.get(week),
            "projected_floor": proj_weeks.get(week, {}).get("projected_floor"),
            "projected_ceiling": proj_weeks.get(week, {}).get("projected_ceiling"),
        }
        for week in weeks_set
    ]

    return {
        "player_id": player_id,
        "player_name": player_name,
        "team": team,
        "position": position,
        "season": season,
        "scoring_format": scoring_format,
        "weeks": weeks,
        "reason": None,
    }
