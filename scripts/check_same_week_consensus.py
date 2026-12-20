#!/usr/bin/env python3
"""Verify the same-week external consensus feed is on disk before a board is built.

The Tuesday pipeline (09:00 UTC) used to build week W's board before week W's
Sleeper projections were ingested (14:00 UTC), so the Sleeper anchor, the
consensus fallback and the star-ranking check all ran on last week's numbers
(docs/audits/2026-12-20, finding 1). This check is the gate between "ingest the
feed" and "generate the board": it passes only when a file for the requested
season and week exists and was captured recently.

Stdlib only, so a workflow can call it before installing requirements.

Exit codes: 0 fresh, 1 missing or stale.
"""

import argparse
import glob
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LAYER_DIRS = {
    "bronze": os.path.join("data", "bronze", "external_projections", "sleeper"),
    "silver": os.path.join("data", "silver", "external_projections"),
}

_TS = re.compile(r"_(\d{8})_(\d{6})\.[A-Za-z0-9]+$")


def capture_time(filename: str) -> Optional[datetime]:
    """Return the UTC capture time embedded in ``*_YYYYMMDD_HHMMSS.ext``."""
    match = _TS.search(os.path.basename(filename))
    if not match:
        return None
    try:
        parsed = datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def newest_capture(
    root: str, layer: str, season: int, week: int
) -> Tuple[Optional[str], Optional[datetime]]:
    """Newest timestamped file for exactly this season and week, or (None, None)."""
    base = os.path.join(root, LAYER_DIRS[layer], f"season={season}")
    best: Tuple[Optional[str], Optional[datetime]] = (None, None)
    # Writers have used both padded and unpadded week directories.
    for week_dir in {f"week={week:02d}", f"week={week}"}:
        for path in glob.glob(os.path.join(base, week_dir, "*.parquet")):
            ts = capture_time(path)
            if ts is not None and (best[1] is None or ts > best[1]):
                best = (path, ts)
    return best


def check(
    root: str,
    season: int,
    week: int,
    layers: List[str],
    max_age_hours: float,
    now: Optional[datetime] = None,
) -> List[str]:
    """Return one problem string per layer that is missing or stale."""
    now = now or datetime.now(timezone.utc)
    problems: List[str] = []
    for layer in layers:
        path, ts = newest_capture(root, layer, season, week)
        if path is None or ts is None:
            problems.append(
                f"{layer}: no consensus file for season={season} week={week} "
                f"under {LAYER_DIRS[layer]}"
            )
            continue
        age = now - ts
        if age > timedelta(hours=max_age_hours):
            problems.append(
                f"{layer}: {os.path.basename(path)} was captured "
                f"{age.total_seconds() / 3600:.1f}h ago (limit {max_age_hours:g}h)"
            )
        else:
            print(
                f"OK {layer}: {os.path.basename(path)} captured "
                f"{ts:%Y-%m-%d %H:%M} UTC for season={season} week={week}"
            )
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--week", type=int, required=True)
    parser.add_argument(
        "--layer",
        choices=["bronze", "silver", "both"],
        default="both",
        help="Which copy of the feed to require (default: both).",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=6.0,
        help="Oldest acceptable capture, in hours (default: 6).",
    )
    parser.add_argument("--root", default=PROJECT_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    layers = ["bronze", "silver"] if args.layer == "both" else [args.layer]
    problems = check(args.root, args.season, args.week, layers, args.max_age_hours)
    for problem in problems:
        print(f"MISSING {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
