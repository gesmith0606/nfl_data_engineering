"""Which weekly Gold board answers for a scoring format (shared by the API and graders).

One rule, so the website and the graders can never disagree about which file
is "the board" for a format:

* Only a file named ``projections_<format>_YYYYMMDD_HHMMSS.parquet`` is that
  format's board. ``*ppr*`` style globs match ``half_ppr`` too, which is how
  the graders used to grade half-PPR numbers under a PPR label.
* ppr/standard are derived from the half_ppr board and share its timestamp. If
  half_ppr has moved on since (a Sunday refresh whose derivation failed), the
  derived board is stale: no board.
* Older partitions hold unscoped files (no format prefix); those still answer
  for any format, but only while the partition has no format-named board.
* Files are ordered by the timestamp in their name (UTC), never mtime: a fresh
  clone gives every file the same mtime.

``as_of`` replays the rule against the directory as it stood at that instant:
only files whose name timestamp is strictly earlier count (files without one
are ignored). The graders use it to freeze a player's forecast at kickoff.
"""

from __future__ import annotations

import datetime as dt
import glob
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Tuple, Union
from zoneinfo import ZoneInfo

import pandas as pd

logger = logging.getLogger(__name__)

FILENAME_TS_RE = re.compile(r"(\d{8}_\d{6})")
SCORING_FORMATS = ("ppr", "half_ppr", "standard")
SOURCE_FORMAT = "half_ppr"

PathLike = Union[str, Path]
_ET = ZoneInfo("America/New_York")  # nflverse schedule times are US Eastern wall clock


def filename_sort_key(p: Path) -> Tuple[str, str]:
    """(name timestamp or "", name): newest file sorts last."""
    m = FILENAME_TS_RE.search(p.name)
    return (m.group(1) if m else "", p.name)


def filename_timestamp(p: PathLike) -> Optional[datetime]:
    """UTC instant embedded in a filename, or None when it has none."""
    m = FILENAME_TS_RE.search(Path(p).name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def generated_at(p: PathLike) -> Optional[datetime]:
    """When a file was generated: its name timestamp, else its mtime (UTC).

    For metadata such as an API's ``data_as_of``. mtime is only a fallback
    for names without a timestamp: a checkout resets it. None if the file
    is gone.
    """
    ts = filename_timestamp(p)
    if ts is not None:
        return ts
    try:
        return datetime.fromtimestamp(Path(p).stat().st_mtime, tz=timezone.utc)
    except OSError:
        return None


def _visible(files: Iterable[Path], as_of: Optional[datetime]) -> List[Path]:
    if as_of is None:
        return list(files)
    out = []
    for p in files:
        ts = filename_timestamp(p)
        if ts is not None and ts < as_of:
            out.append(p)
    return out


def _newest(files: Iterable[Path]) -> Optional[Path]:
    files = sorted(files, key=filename_sort_key)
    return files[-1] if files else None


def scoring_board(
    directory: PathLike, scoring_format: str, as_of: Optional[datetime] = None
) -> Optional[Path]:
    """Newest weekly board for exactly *scoring_format*, never another format's.

    Args:
        directory: a ``.../season=YYYY/week=W`` partition (need not exist).
        scoring_format: ``ppr`` / ``half_ppr`` / ``standard``.
        as_of: tz-aware instant; only files named before it are considered.

    Returns:
        The board's path, or None when this format has no (current) board.
    """
    files = _visible(Path(directory).glob("*.parquet"), as_of)
    exact = _newest(
        p for p in files if p.name.startswith(f"projections_{scoring_format}_")
    )
    if exact is not None:
        if scoring_format != SOURCE_FORMAT:
            source = _newest(
                p for p in files if p.name.startswith(f"projections_{SOURCE_FORMAT}_")
            )
            if (
                source is not None
                and filename_sort_key(source)[0] > filename_sort_key(exact)[0]
            ):
                return None
        return exact
    legacy = [
        p
        for p in files
        if not any(p.name.startswith(f"projections_{f}_") for f in SCORING_FORMATS)
    ]
    if len(legacy) != len(files):
        return None  # scoring-named boards exist, but not for this format
    return _newest(legacy)


def missing_board_reason(
    directory: PathLike, scoring_format: str, as_of: Optional[datetime] = None
) -> str:
    """Why :func:`scoring_board` returned None, in words for a report."""
    files = _visible(Path(directory).glob("*.parquet"), as_of)
    when = f" before {as_of.isoformat()}" if as_of is not None else ""
    if not files:
        return f"no board file{when}"
    if any(p.name.startswith(f"projections_{scoring_format}_") for p in files):
        return f"{scoring_format} board older than the newest {SOURCE_FORMAT} board{when} (stale derivation)"
    return f"no {scoring_format} board{when} (other formats exist; not substituted)"


# --- per-kickoff cutoff helpers shared by the season scorecard and weekly grader ---


def consensus_snapshots(
    data_root: str, season: int, week: int, scoring: str, source: str = "sleeper"
) -> List[pd.DataFrame]:
    """Every Silver consensus snapshot for a week, oldest capture first.

    Each frame is ``player_id, week, consensus, consensus_capture_utc``. The capture
    time is the source rows' ``projected_at`` (when the source was fetched), not the
    Silver filename: Silver files are re-processed later (2026 weeks 1-3 were all
    rewritten on 09-23 from captures taken before each week's games).
    """
    out = []
    pat = os.path.join(
        data_root,
        "silver",
        "external_projections",
        f"season={season}",
        f"week={week:02d}",
        "*.parquet",
    )
    for f in sorted(glob.glob(pat)):
        df = pd.read_parquet(f)
        if "source" in df.columns:
            df = df[df["source"] == source]
        if "scoring_format" in df.columns:
            df = df[df["scoring_format"] == scoring]
        df = df.dropna(subset=["player_id"])
        if df.empty:
            continue
        if "projected_at" in df.columns and df["projected_at"].notna().any():
            captured = pd.to_datetime(
                df["projected_at"], utc=True, errors="coerce"
            ).max()
        else:
            ts = filename_timestamp(f)
            captured = pd.Timestamp(ts) if ts else pd.NaT
        if pd.isna(captured):
            logger.warning("%s: no capture time, ignored", f)
            continue
        df = df.rename(columns={"projected_points": "consensus"})
        df = df.sort_values("consensus", ascending=False).drop_duplicates("player_id")
        df["week"] = week
        df["consensus_capture_utc"] = captured
        out.append(df[["player_id", "week", "consensus", "consensus_capture_utc"]])
    return sorted(out, key=lambda d: d["consensus_capture_utc"].iloc[0])


def pick_snapshot(
    snaps: List[pd.DataFrame], as_of: Optional[pd.Timestamp]
) -> pd.DataFrame:
    """Newest snapshot whose capture time is strictly before ``as_of``."""
    ok = [
        s for s in snaps if as_of is None or s["consensus_capture_utc"].iloc[0] < as_of
    ]
    return (
        ok[-1]
        if ok
        else pd.DataFrame(
            columns=["player_id", "week", "consensus", "consensus_capture_utc"]
        )
    )


def team_kickoffs_utc(schedule: pd.DataFrame, week: int) -> dict:
    """``team -> kickoff (UTC)`` for ``week``.

    nflverse ``gameday``/``gametime`` are US Eastern wall-clock times; ZoneInfo applies
    EDT or EST for that date, so a September 13:00 is 17:00Z and a December one 18:00Z.
    A game row without a readable date/time is skipped (its players are excluded).
    """
    out = {}
    if schedule is None or schedule.empty:
        return out
    for row in schedule[schedule["week"] == week].itertuples(index=False):
        try:
            day = dt.date.fromisoformat(str(row.gameday)[:10])
            hh, mm = str(row.gametime).split(":")[:2]
            ko = dt.datetime(day.year, day.month, day.day, int(hh), int(mm), tzinfo=_ET)
        except (ValueError, TypeError, AttributeError):
            logger.warning(
                "week %s %s@%s: unreadable kickoff (%r %r)",
                week,
                row.away_team,
                row.home_team,
                row.gameday,
                row.gametime,
            )
            continue
        ts = pd.Timestamp(ko).tz_convert("UTC")
        out[str(row.home_team)] = ts
        out[str(row.away_team)] = ts
    return out
