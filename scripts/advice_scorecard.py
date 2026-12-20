#!/usr/bin/env python3
"""Read-only scorecard: did the advice help? Baselines, not targets.

    python scripts/advice_scorecard.py
    python scripts/advice_scorecard.py --advice-version 2026-12-20 --out /tmp/card.md

Reads the waiver replay tables (default ``data/cache/waiver_replay/season=2026``,
gitignored) and the frozen lineup replay fixture. Writes nothing unless
``--out`` is given (``.csv`` or markdown). See ``src/advice_scorecard.py``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src import advice_scorecard as sc  # noqa: E402

DEFAULT_REPLAY = REPO_ROOT / "data" / "cache" / "waiver_replay" / "season=2026"


def _read(path: Path) -> Optional[pd.DataFrame]:
    return pd.read_csv(path, dtype=str) if path.exists() else None


def _lineups(fixture: Optional[Path], league: str) -> Optional[pd.DataFrame]:
    from scripts import replay_lineups as rl

    path = fixture or rl.FIXTURE
    if not Path(path).exists():
        return None
    return sc.lineup_frame(rl.replay(rl.load_fixture(Path(path))), league)


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--replay-dir", type=Path, default=DEFAULT_REPLAY)
    p.add_argument("--lineup-fixture", type=Path, default=None)
    p.add_argument("--lineup-league", default="mantis")
    p.add_argument("--advice-version", default=sc.UNLABELLED)
    p.add_argument("--out", type=Path, default=None, help=".csv or markdown file")
    a = p.parse_args(argv)

    decisions = _read(a.replay_dir / "decisions.csv")
    misses = _read(a.replay_dir / "misses.csv")
    lineups = _lineups(a.lineup_fixture, a.lineup_league)
    metrics = sc.build_metrics(decisions, misses, lineups, a.advice_version)
    text = sc.render(metrics)
    print(text)
    if a.out:
        if a.out.suffix == ".csv":
            rows = [
                dict(metric=m.name, version=m.version, n=m.n, missing=m.missing,
                     scope=m.scope, value=m.value())
                for m in metrics
            ]  # fmt: skip
            pd.DataFrame(rows).to_csv(a.out, index=False)
        else:
            a.out.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
