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

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Tuple, Union

FILENAME_TS_RE = re.compile(r"(\d{8}_\d{6})")
SCORING_FORMATS = ("ppr", "half_ppr", "standard")
SOURCE_FORMAT = "half_ppr"

PathLike = Union[str, Path]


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
