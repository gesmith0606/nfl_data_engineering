#!/usr/bin/env python3
"""Check that the live API serves the newest committed weekly board.

The backend image is a build-time clone of the repository, so a healthy
``/api/health`` can come from the previous image: on 2026-12-06 both Sunday
injury refreshes committed after the day's only deploy and the site kept the
Tuesday board until Monday (docs/audits/2026-12-20, finding 4). This compares
the file the API says it is serving (``meta.source_path``) with the newest
half-PPR board in the checkout, polling while the image rebuilds.

Stdlib only, so a deploy job can run it from a sparse checkout.

Exit codes: 0 served board is the expected one (or newer), 1 it is older or
the API never answered, 0 with a notice when the checkout has no weekly board.
"""

import argparse
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Callable, List, NamedTuple, Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_BASE_URL = "https://gesmith0606-nfl-data-api.hf.space"

_BOARD = re.compile(r"^projections_half_ppr_(\d{8}_\d{6})\.parquet$")
_PARTITION = re.compile(r"season=(\d+)[/\\]week=(\d+)[/\\]")


class Board(NamedTuple):
    """A weekly half-PPR board identified by partition and filename stamp."""

    season: int
    week: int
    stamp: str
    name: str


def expected_board(root: str) -> Optional[Board]:
    """Newest weekly half-PPR board in the checkout, by filename timestamp."""
    pattern = os.path.join(
        root, "data", "gold", "projections", "season=*", "week=*", "*.parquet"
    )
    best: Optional[Board] = None
    for path in glob.glob(pattern):
        name = os.path.basename(path)
        board = _BOARD.match(name)
        partition = _PARTITION.search(path)
        if not board or not partition:
            continue
        candidate = Board(
            int(partition.group(1)), int(partition.group(2)), board.group(1), name
        )
        if best is None or candidate.stamp > best.stamp:
            best = candidate
    return best


def served_board_name(base_url: str, season: int, week: int) -> Optional[str]:
    """Basename of the file the API serves for this week, None if unavailable."""
    url = (
        f"{base_url.rstrip('/')}/api/projections"
        f"?season={season}&week={week}&scoring=half_ppr&limit=1"
    )
    try:
        with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310
            payload = json.load(response)
    except (urllib.error.URLError, ValueError, OSError) as exc:
        print(f"  API not answering yet: {exc}")
        return None
    source_path = (payload.get("meta") or {}).get("source_path")
    return os.path.basename(source_path) if source_path else None


def is_current(served: Optional[str], expected: Board) -> bool:
    """True when the served file is the expected board or a newer one."""
    match = _BOARD.match(served or "")
    return bool(match) and match.group(1) >= expected.stamp


def wait_for_snapshot(
    expected: Board,
    fetch: Callable[[], Optional[str]],
    timeout_s: float,
    interval_s: float,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Optional[str]:
    """Poll until the served board is current; return the last name seen."""
    deadline = clock() + timeout_s
    while True:
        served = fetch()
        if is_current(served, expected):
            return served
        if clock() >= deadline:
            return served
        print(f"  serving {served or 'nothing'}, want {expected.name}; waiting")
        sleep(interval_s)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--timeout", type=float, default=900.0, help="seconds")
    parser.add_argument("--interval", type=float, default=30.0, help="seconds")
    parser.add_argument("--root", default=PROJECT_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    expected = expected_board(args.root)
    if expected is None:
        print("::notice::No weekly half-PPR board in this checkout; nothing to verify.")
        return 0

    print(
        f"Expecting {expected.name} for season={expected.season} week={expected.week}"
    )
    served = wait_for_snapshot(
        expected,
        lambda: served_board_name(args.base_url, expected.season, expected.week),
        args.timeout,
        args.interval,
    )
    if is_current(served, expected):
        print(f"OK: API serves {served}")
        return 0
    print(
        f"::error::API serves {served or 'no weekly board'} for season="
        f"{expected.season} week={expected.week}; the repository has "
        f"{expected.name}. The site is on an older image."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
