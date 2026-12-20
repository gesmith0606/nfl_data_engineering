"""Tests for web/db/load_data.py — scoring-format file pick and scalar binding."""

import os
import sys
from unittest.mock import MagicMock

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from web.db import load_data as ld  # noqa: E402


def test_latest_parquet_selects_requested_format_by_filename(tmp_path):
    names = [
        "projections_half_ppr_20261001_100000.parquet",
        "projections_half_ppr_20261002_100000.parquet",
        "projections_ppr_20261003_100000.parquet",
        "projections_standard_20261004_100000.parquet",
    ]
    for i, n in enumerate(names):
        f = tmp_path / n
        f.write_bytes(b"")
        # Newest mtime on the format we do NOT want, oldest on the newest name.
        os.utime(f, (1_000_000 - i * 10 + (500 if "standard" in n else 0),) * 2)
    got = ld._latest_parquet(tmp_path, "projections_half_ppr_")
    assert got.name == "projections_half_ppr_20261002_100000.parquet"
    assert ld._latest_parquet(tmp_path, "projections_ppr_").name.startswith(
        "projections_ppr_2026"
    )


def test_upsert_binds_scalar_season_week_despite_duplicate_aliases():
    df = pd.DataFrame(
        {
            "player_id": ["p1"],
            "player_name": ["A"],
            "position": ["WR"],
            "season": [None],
            "week": [None],
            "proj_season": [2026],
            "proj_week": [0],
            "projected_points": [10.0],
        }
    )
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    n = ld._upsert_projections(conn, df, "half_ppr", 2026, 15)
    assert n == 1
    values = cur.execute.call_args[0][1]
    by_col = dict(zip(ld._PROJECTION_COLS, values))
    assert by_col["season"] == 2026 and type(by_col["season"]) is int
    assert by_col["week"] == 15 and type(by_col["week"]) is int
    assert by_col["scoring_format"] == "half_ppr"
    assert all(not isinstance(v, (pd.Series, list, tuple)) for v in values)


def test_projection_board_follows_the_shared_selector(tmp_path):
    import pytest

    for n in (
        "projections_half_ppr_20261216_100000.parquet",
        "projections_ppr_20261216_100000.parquet",
    ):
        (tmp_path / n).write_bytes(b"")
    assert ld._projection_board(tmp_path, "ppr").name.startswith("projections_ppr_")
    # A Sunday refresh rewrote half_ppr but the ppr derivation failed: the
    # older ppr board is stale and must not be loaded.
    (tmp_path / "projections_half_ppr_20261220_100000.parquet").write_bytes(b"")
    assert ld._projection_board(tmp_path, "half_ppr").name.endswith(
        "20261220_100000.parquet"
    )
    with pytest.raises(FileNotFoundError, match="stale"):
        ld._projection_board(tmp_path, "ppr")
    with pytest.raises(FileNotFoundError):
        ld._projection_board(tmp_path, "standard")
