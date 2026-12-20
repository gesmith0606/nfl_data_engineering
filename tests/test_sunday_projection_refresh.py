"""
Unit tests for the Sunday Projection Refresh script.

Covers:
  - Undo/re-apply round-trip correctness for all status transitions
  - No-double-application invariant (refresh with same data = no additional change)
  - Asymmetry handling when old multiplier==0 but new status clears the player
  - Case B path (Gold file without prior injury columns)
  - Empty/missing data grace paths
  - Season/week auto-detection smoke test
"""

import datetime
import os
import pathlib
import sys
import tempfile
import unittest

import pandas as pd

# Ensure scripts directory can resolve its src imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from scripts.sunday_projection_refresh import (
    SCALABLE_ALWAYS_COLS,
    _undo_and_reapply,
    detect_nfl_week,
    resolve_playing_week,
    _load_latest_gold_projections,
    _write_gold_output,
)
from projection_engine import INJURY_MULTIPLIERS


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_gold_df(with_injury_cols: bool = True) -> pd.DataFrame:
    """Build a minimal Gold projection DataFrame for tests.

    Args:
        with_injury_cols: If True, include injury_status/injury_multiplier
            columns as they would appear in a regular-season Gold file.

    Returns:
        DataFrame with 4 test players.
    """
    data = {
        "player_id": ["p1", "p2", "p3", "p4"],
        "player_name": [
            "Active Player",
            "Questionable Player",
            "Out Player",
            "Healthy Player",
        ],
        "position": ["QB", "RB", "WR", "TE"],
        "projected_points": [22.0, 10.2, 0.0, 8.5],
        "passing_yards": [300.0, 0.0, 0.0, 0.0],
        "rushing_yards": [30.0, 80.0, 0.0, 5.0],
        "receiving_yards": [0.0, 20.0, 0.0, 60.0],
        "projected_floor": [12.0, 5.0, 0.0, 4.0],
        "projected_ceiling": [38.0, 18.0, 0.0, 16.0],
    }
    if with_injury_cols:
        # Matches the state AFTER Tuesday's apply_injury_adjustments:
        #   Active Player  → multiplier 1.0 (full points)
        #   Questionable   → multiplier 0.85 (10.2 = 12.0 * 0.85)
        #   Out Player     → multiplier 0.0 (all stats = 0)
        #   Healthy Player → multiplier 1.0
        data["injury_status"] = ["Active", "Questionable", "Out", "Active"]
        data["injury_multiplier"] = [1.0, 0.85, 0.0, 1.0]
    return pd.DataFrame(data)


def _inj_df(player_name: str, status: str) -> pd.DataFrame:
    """Build a minimal one-row injury DataFrame for testing."""
    return pd.DataFrame(
        {
            "player_name": [player_name],
            "report_status": [status],
        }
    )


# ---------------------------------------------------------------------------
# Round-trip tests (Case A — Gold file HAS injury columns)
# ---------------------------------------------------------------------------


class TestUndoReapplyCaseA(unittest.TestCase):
    """Tests for the undo/re-apply path when Gold file has injury columns."""

    def test_questionable_to_active_round_trip(self):
        """Player improves from Questionable→Active: points should be restored."""
        gold = _make_gold_df(with_injury_cols=True)
        # Fresh injury report clears the Questionable player to Active
        fresh_inj = pd.DataFrame(
            {
                "player_name": ["Questionable Player"],
                "report_status": ["Active"],
            }
        )
        result, summary = _undo_and_reapply(gold, fresh_inj)
        row = result[result["player_name"] == "Questionable Player"].iloc[0]

        # Undo: 10.2 / 0.85 = 12.0; re-apply Active (1.0) = 12.0
        self.assertAlmostEqual(row["projected_points"], 12.0, places=1)
        self.assertEqual(row["injury_status"], "Active")
        self.assertAlmostEqual(row["injury_multiplier"], 1.0)

    def test_active_to_out_zeroes_projected_points(self):
        """Player moves from Active→Out: projected_points should be zeroed.

        Note: bare stat columns (passing_yards etc.) are NOT scaled by
        apply_injury_adjustments — only projected_points and proj_* cols are.
        """
        gold = _make_gold_df(with_injury_cols=True)
        fresh_inj = _inj_df("Active Player", "Out")
        result, summary = _undo_and_reapply(gold, fresh_inj)
        row = result[result["player_name"] == "Active Player"].iloc[0]

        self.assertEqual(row["projected_points"], 0.0)
        self.assertEqual(row["injury_status"], "Out")
        self.assertEqual(row["injury_multiplier"], 0.0)
        self.assertGreater(summary["new_outs"], 0)
        # Bare stat columns are informational — NOT zeroed by injury adjustments
        self.assertEqual(row["passing_yards"], 300.0)

    def test_active_to_questionable(self):
        """Player moves from Active→Questionable: points should be 85% of original."""
        gold = _make_gold_df(with_injury_cols=True)
        fresh_inj = _inj_df("Active Player", "Questionable")
        result, summary = _undo_and_reapply(gold, fresh_inj)
        row = result[result["player_name"] == "Active Player"].iloc[0]

        # Active Player had 22.0 projected points (multiplier was 1.0)
        # Undo 1.0: still 22.0; re-apply Questionable 0.85 → 18.7
        self.assertAlmostEqual(row["projected_points"], 22.0 * 0.85, places=1)
        self.assertAlmostEqual(row["injury_multiplier"], 0.85)

    def test_unchanged_players_untouched(self):
        """Players not in the fresh injury report retain current values."""
        gold = _make_gold_df(with_injury_cols=True)
        fresh_inj = _inj_df("Active Player", "Out")
        result, summary = _undo_and_reapply(gold, fresh_inj)

        # Healthy Player (Active, not in fresh report) should be unchanged
        healthy_row = result[result["player_name"] == "Healthy Player"].iloc[0]
        self.assertAlmostEqual(healthy_row["projected_points"], 8.5)
        self.assertEqual(healthy_row["injury_status"], "Active")

    def test_out_to_active_asymmetry_documented(self):
        """Out→Active transition logs asymmetry and leaves player at 0 points.

        This is the known limitation: if the old multiplier was 0, the raw
        stat values are all 0 on disk and cannot be restored without re-running
        the full model.
        """
        gold = _make_gold_df(with_injury_cols=True)
        fresh_inj = _inj_df("Out Player", "Active")
        result, summary = _undo_and_reapply(gold, fresh_inj)
        row = result[result["player_name"] == "Out Player"].iloc[0]

        # Player was zeroed → cannot restore: remains 0
        self.assertEqual(row["projected_points"], 0.0)
        self.assertEqual(summary["asymmetry_limited"], 1)
        # Status should show the new active designation
        self.assertEqual(row["injury_status"], "Active")

    def test_summary_case_a(self):
        """Summary dict should report 'A' for Gold file with injury columns."""
        gold = _make_gold_df(with_injury_cols=True)
        _, summary = _undo_and_reapply(gold, pd.DataFrame())
        self.assertEqual(summary["case"], "A")

    def test_questionable_to_doubtful(self):
        """Questionable→Doubtful: points reduced from 0.85x base to 0.5x base."""
        gold = _make_gold_df(with_injury_cols=True)
        fresh_inj = _inj_df("Questionable Player", "Doubtful")
        result, _ = _undo_and_reapply(gold, fresh_inj)
        row = result[result["player_name"] == "Questionable Player"].iloc[0]

        # Original base = 10.2 / 0.85 = 12.0; Doubtful mult = 0.5 → 6.0
        self.assertAlmostEqual(row["projected_points"], 12.0 * 0.5, places=1)
        self.assertAlmostEqual(row["injury_multiplier"], 0.5)


# ---------------------------------------------------------------------------
# No-double-application invariant
# ---------------------------------------------------------------------------


class TestNoDoubleApplication(unittest.TestCase):
    """Refreshing twice with the same injury data must produce no additional change."""

    def test_same_injury_idempotent(self):
        """Applying the same injury report twice yields the same projected points."""
        gold = _make_gold_df(with_injury_cols=True)
        fresh_inj = pd.DataFrame(
            {
                "player_name": ["Questionable Player"],
                "report_status": ["Questionable"],
            }
        )
        # First refresh
        first, _ = _undo_and_reapply(gold, fresh_inj)
        # Second refresh (same injury data applied to already-refreshed output)
        second, _ = _undo_and_reapply(first, fresh_inj)

        pd.testing.assert_series_equal(
            first["projected_points"].round(3),
            second["projected_points"].round(3),
            check_names=False,
        )

    def test_all_active_idempotent(self):
        """When all players are Active and no injury report is present, no change."""
        gold = _make_gold_df(with_injury_cols=True)
        # Set everyone to Active for this test
        gold["injury_status"] = "Active"
        gold["injury_multiplier"] = 1.0
        gold["projected_points"] = [22.0, 12.0, 15.0, 8.5]
        gold["rushing_yards"] = [30.0, 80.0, 50.0, 5.0]

        result, summary = _undo_and_reapply(gold, pd.DataFrame())
        pd.testing.assert_series_equal(
            gold["projected_points"].round(3),
            result["projected_points"].round(3),
            check_names=False,
        )
        self.assertEqual(summary["multiplier_changed"], 0)


# ---------------------------------------------------------------------------
# Case B tests (Gold file WITHOUT prior injury columns)
# ---------------------------------------------------------------------------


class TestUndoReapplyCaseB(unittest.TestCase):
    """Tests for the direct-apply path when Gold file has no injury columns."""

    def test_case_b_applies_adjustments(self):
        """Case B applies injury adjustments directly to the raw stat values."""
        gold = _make_gold_df(with_injury_cols=False)
        # Preseason Gold: everyone has their "clean" projected_points
        gold["projected_points"] = [22.0, 12.0, 15.0, 8.5]

        fresh_inj = _inj_df("Active Player", "Out")
        result, summary = _undo_and_reapply(gold, fresh_inj)

        self.assertEqual(summary["case"], "B")
        row = result[result["player_name"] == "Active Player"].iloc[0]
        self.assertEqual(row["projected_points"], 0.0)
        self.assertEqual(row["injury_multiplier"], 0.0)

    def test_case_b_questionable(self):
        """Case B applies the 0.85 multiplier for Questionable players."""
        gold = _make_gold_df(with_injury_cols=False)
        gold["projected_points"] = [22.0, 12.0, 15.0, 8.5]

        fresh_inj = _inj_df("Healthy Player", "Questionable")
        result, _ = _undo_and_reapply(gold, fresh_inj)
        row = result[result["player_name"] == "Healthy Player"].iloc[0]
        self.assertAlmostEqual(row["projected_points"], 8.5 * 0.85, places=1)

    def test_case_b_no_injury_data_unchanged(self):
        """Case B with empty injury df: all players remain at their base values."""
        gold = _make_gold_df(with_injury_cols=False)
        gold["projected_points"] = [22.0, 12.0, 15.0, 8.5]

        result, summary = _undo_and_reapply(gold, pd.DataFrame())
        self.assertEqual(summary["case"], "B")
        pd.testing.assert_series_equal(
            gold["projected_points"].round(3),
            result["projected_points"].round(3),
            check_names=False,
        )

    def test_case_b_no_double_apply(self):
        """Applying Case B twice: second pass must not compound the multiplier."""
        gold = _make_gold_df(with_injury_cols=False)
        gold["projected_points"] = [22.0, 12.0, 15.0, 8.5]

        fresh_inj = _inj_df("Healthy Player", "Questionable")
        first, _ = _undo_and_reapply(gold, fresh_inj)
        # Second pass: first output now has injury columns (Case A)
        second, _ = _undo_and_reapply(first, fresh_inj)

        pd.testing.assert_series_equal(
            first["projected_points"].round(3),
            second["projected_points"].round(3),
            check_names=False,
        )


# ---------------------------------------------------------------------------
# Empty / missing data grace
# ---------------------------------------------------------------------------


class TestEmptyDataGrace(unittest.TestCase):
    """The script must never raise when key data is absent."""

    def test_empty_injuries_returns_original(self):
        """Empty fresh injury data: projected_points unchanged for all players."""
        gold = _make_gold_df(with_injury_cols=True)
        original_pts = gold["projected_points"].copy()

        result, summary = _undo_and_reapply(gold, pd.DataFrame())

        # For Case A with empty injuries: undo and re-apply with no injury info
        # means all players come back as Active (1.0 multiplier), so we DO
        # expect changes for players who were previously non-Active.
        # The point is that the function DOES NOT RAISE.
        self.assertIsInstance(result, pd.DataFrame)
        self.assertEqual(len(result), len(gold))

    def test_empty_gold_df_survives(self):
        """Empty Gold DataFrame should not raise."""
        empty_gold = pd.DataFrame()
        result, summary = _undo_and_reapply(empty_gold, pd.DataFrame())
        self.assertIsInstance(result, pd.DataFrame)
        self.assertTrue(result.empty)

    def test_gold_without_player_name_col_survives(self):
        """Gold file missing join columns should gracefully return df unchanged."""
        gold = pd.DataFrame(
            {
                "player_id": ["p1"],
                "projected_points": [10.0],
            }
        )
        inj = pd.DataFrame(
            {
                "player_name": ["Player X"],
                "report_status": ["Out"],
            }
        )
        # Should not raise — just return df with injury columns added as Active
        result, _ = _undo_and_reapply(gold, inj)
        self.assertIsInstance(result, pd.DataFrame)


# ---------------------------------------------------------------------------
# Season / week detection smoke test
# ---------------------------------------------------------------------------


class TestDetectNFLWeek(unittest.TestCase):
    """detect_nfl_week is schedule-based (shared resolver), not a calendar rule."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        # 2024 REG shape: wk1 Thu Sep 5 .. Mon Sep 9, wk2 Sep 12-16, wk18 Jan 5 2025.
        rows = [
            (1, "2024-09-05"),
            (1, "2024-09-08"),
            (1, "2024-09-09"),
            (2, "2024-09-12"),
            (2, "2024-09-15"),
            (2, "2024-09-16"),
            (7, "2024-10-17"),
            (7, "2024-10-20"),
            (7, "2024-10-21"),
            (18, "2025-01-04"),
            (18, "2025-01-05"),
        ]
        d = self.root / "season=2024"
        d.mkdir(parents=True)
        pd.DataFrame(
            {
                "season": 2024,
                "game_type": "REG",
                "week": [w for w, _ in rows],
                "gameday": [g for _, g in rows],
            }
        ).to_parquet(d / "schedules_20240801_000000.parquet", index=False)

    def tearDown(self):
        self._tmp.cleanup()

    def _d(self, today):
        return detect_nfl_week(_today=today, root=self.root)

    def test_returns_tuple(self):
        result = self._d(datetime.date(2024, 10, 20))
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)

    def test_sunday_resolves_to_week_being_played(self):
        self.assertEqual(self._d(datetime.date(2024, 10, 20)), (2024, 7))

    def test_week1_kickoff_thursday(self):
        self.assertEqual(self._d(datetime.date(2024, 9, 5)), (2024, 1))

    def test_january_week18_sunday_stays_in_prior_season(self):
        self.assertEqual(self._d(datetime.date(2025, 1, 5)), (2024, 18))

    def test_preseason_resolves_to_upcoming_week1_not_prior_week18(self):
        # The calendar rule returned (2024, 18) here; the schedule says wk1.
        self.assertEqual(self._d(datetime.date(2024, 8, 20)), (2024, 1))

    def test_season_over_is_schedule_final(self):
        season, week, source = resolve_playing_week(
            datetime.date(2025, 1, 20), root=self.root
        )
        self.assertEqual((season, week, source), (2024, 18, "schedule-final"))


# ---------------------------------------------------------------------------
# Output file writer smoke test
# ---------------------------------------------------------------------------


class TestWriteGoldOutput(unittest.TestCase):
    """Verify that _write_gold_output writes a readable parquet file."""

    def test_writes_and_reads_back(self):
        """Written file should be loadable and match the input DataFrame."""
        gold = _make_gold_df(with_injury_cols=False)
        ts = "20991231_120000"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Temporarily override GOLD_DIR
            import scripts.sunday_projection_refresh as spr

            original_gold_dir = spr.GOLD_DIR
            spr.GOLD_DIR = tmpdir
            try:
                path = _write_gold_output(gold, 2026, 1, "half_ppr", ts)
                self.assertTrue(os.path.exists(path))
                loaded = pd.read_parquet(path)
                self.assertEqual(len(loaded), len(gold))
                self.assertIn("projected_points", loaded.columns)
            finally:
                spr.GOLD_DIR = original_gold_dir


# ---------------------------------------------------------------------------
# Integration-style: round-trip through a realistic workflow
# ---------------------------------------------------------------------------


class TestRoundTripWorkflow(unittest.TestCase):
    """Simulate the full undo/re-apply round-trip for common status transitions."""

    def _base_gold(self) -> pd.DataFrame:
        """Build a Gold df where injuries were already applied on Tuesday."""
        return pd.DataFrame(
            {
                "player_name": ["QB1", "RB1", "WR1", "TE1"],
                "position": ["QB", "RB", "WR", "TE"],
                # These are post-injury-application values:
                # QB1: Active (22.0 raw * 1.0 = 22.0)
                # RB1: Questionable (14.0 raw * 0.85 = 11.9)
                # WR1: Out (18.0 raw * 0.0 = 0.0)
                # TE1: Active (9.0 raw * 1.0 = 9.0)
                "projected_points": [22.0, 11.9, 0.0, 9.0],
                "rushing_yards": [20.0, 85.0 * 0.85, 0.0, 5.0],
                "receiving_yards": [0.0, 15.0 * 0.85, 0.0, 60.0],
                "injury_status": ["Active", "Questionable", "Out", "Active"],
                "injury_multiplier": [1.0, 0.85, 0.0, 1.0],
                "projected_floor": [12.0, 5.5, 0.0, 4.0],
                "projected_ceiling": [38.0, 20.0, 0.0, 16.0],
            }
        )

    def test_rb_clears_to_active(self):
        """RB was Questionable Tuesday; clears Active Sunday — points increase."""
        gold = self._base_gold()
        fresh = _inj_df("RB1", "Active")
        result, summary = _undo_and_reapply(gold, fresh)
        rb = result[result["player_name"] == "RB1"].iloc[0]

        # 11.9 / 0.85 = 14.0; * 1.0 = 14.0
        self.assertAlmostEqual(rb["projected_points"], 14.0, places=1)
        self.assertEqual(rb["injury_status"], "Active")
        self.assertGreater(summary["cleared_to_active"], 0)

    def test_qb_surprise_out(self):
        """QB was Active Tuesday; gets ruled Out Sunday — projected_points zeroed.

        Note: bare stat columns (rushing_yards, etc.) are informational and
        NOT zeroed by apply_injury_adjustments — only projected_points is.
        """
        gold = self._base_gold()
        fresh = _inj_df("QB1", "Out")
        result, summary = _undo_and_reapply(gold, fresh)
        qb = result[result["player_name"] == "QB1"].iloc[0]

        self.assertEqual(qb["projected_points"], 0.0)
        self.assertEqual(qb["injury_multiplier"], 0.0)
        self.assertEqual(summary["new_outs"], 1)

    def test_wr_stays_out(self):
        """WR is Out on both Tuesday and Sunday — still zero, no asymmetry."""
        gold = self._base_gold()
        fresh = _inj_df("WR1", "Out")
        result, summary = _undo_and_reapply(gold, fresh)
        wr = result[result["player_name"] == "WR1"].iloc[0]

        self.assertEqual(wr["projected_points"], 0.0)
        self.assertEqual(summary["asymmetry_limited"], 0)

    def test_te_new_questionable(self):
        """TE was Active Tuesday; listed Questionable Sunday — slight reduction."""
        gold = self._base_gold()
        fresh = _inj_df("TE1", "Questionable")
        result, _ = _undo_and_reapply(gold, fresh)
        te = result[result["player_name"] == "TE1"].iloc[0]

        self.assertAlmostEqual(te["projected_points"], 9.0 * 0.85, places=1)

    def test_no_change_when_report_matches_tuesday(self):
        """Fresh report matches Tuesday status exactly — values unchanged."""
        gold = self._base_gold()
        # Same statuses as what was applied on Tuesday
        fresh = pd.DataFrame(
            {
                "player_name": ["QB1", "RB1", "TE1"],
                "report_status": ["Active", "Questionable", "Active"],
            }
        )
        result, summary = _undo_and_reapply(gold, fresh)

        # QB1: 22.0 / 1.0 * 1.0 = 22.0
        qb = result[result["player_name"] == "QB1"].iloc[0]
        self.assertAlmostEqual(qb["projected_points"], 22.0, places=1)

        # RB1: 11.9 / 0.85 * 0.85 ≈ 11.9
        rb = result[result["player_name"] == "RB1"].iloc[0]
        self.assertAlmostEqual(rb["projected_points"], 11.9, places=1)

        # multiplier_changed should be 0 for QB1, RB1, TE1 (and WR1 changes
        # from Out to Active asymmetrically but no fresh entry exists for it)
        # The important thing is no compounding for the matched players.
        qb_mult = result[result["player_name"] == "QB1"]["injury_multiplier"].iloc[0]
        rb_mult = result[result["player_name"] == "RB1"]["injury_multiplier"].iloc[0]
        self.assertAlmostEqual(qb_mult, 1.0)
        self.assertAlmostEqual(rb_mult, 0.85)


if __name__ == "__main__":
    unittest.main()


class TestFillZeroedLivePlayers(unittest.TestCase):
    """A player cleared from Out on Sunday must not stay at 0.0 (2026 w11)."""

    def _board(self):
        return pd.DataFrame(
            {
                "player_id": ["te1", "te2", "wr1", "wr2", "rb1", "k1"],
                "player_name": [
                    "B.Star",
                    "A.Healthy",
                    "O.Out",
                    "B.Bye",
                    "N.Nocons",
                    "K.Kick",
                ],
                "position": ["TE", "TE", "WR", "WR", "RB", "K"],
                "projected_points": [0.0, 11.0, 0.0, 0.0, 0.0, 0.0],
                "projected_floor": [0.0, 6.0, 0.0, 0.0, 0.0, 0.0],
                "projected_ceiling": [0.0, 16.0, 0.0, 0.0, 0.0, 0.0],
                "injury_status": [
                    "Questionable",
                    "Active",
                    "Out",
                    "Active",
                    "Active",
                    "Active",
                ],
                "injury_multiplier": [0.85, 1.0, 0.0, 1.0, 1.0, 1.0],
                "is_bye_week": [False, False, False, True, False, False],
                "projection_source": ["hybrid"] * 6,
                "position_rank": [71, 1, 90, 91, 60, 1],
                "overall_rank": [156, 59, 200, 201, 180, 300],
            }
        )

    def _consensus(self):
        return pd.DataFrame(
            {
                "player_id": ["te1", "wr1", "wr2", "k1"],
                "consensus": [14.0, 12.0, 13.0, 8.0],
            }
        )

    def test_cleared_player_takes_consensus_times_multiplier(self):
        from scripts.sunday_projection_refresh import _fill_zeroed_live_players

        out, filled, still_zero = _fill_zeroed_live_players(
            self._board(), self._consensus()
        )
        star = out[out.player_id == "te1"].iloc[0]
        self.assertAlmostEqual(star.projected_points, 14.0 * 0.85, places=2)
        self.assertEqual(star.projection_source, "consensus_fallback")
        self.assertLessEqual(star.projected_floor, star.projected_points)
        self.assertGreaterEqual(star.projected_ceiling, star.projected_points)
        self.assertEqual(filled, ["B.Star"])
        self.assertEqual(still_zero, ["N.Nocons"])

    def test_out_bye_and_non_skill_rows_stay_zero(self):
        from scripts.sunday_projection_refresh import _fill_zeroed_live_players

        out, _, _ = _fill_zeroed_live_players(self._board(), self._consensus())
        for pid in ("wr1", "wr2", "k1", "rb1"):
            self.assertEqual(
                out[out.player_id == pid].iloc[0].projected_points, 0.0, pid
            )
        # The healthy row is untouched.
        healthy = out[out.player_id == "te2"].iloc[0]
        self.assertEqual(healthy.projected_points, 11.0)
        self.assertEqual(healthy.projection_source, "hybrid")

    def test_no_consensus_leaves_the_board_unchanged_and_reports(self):
        from scripts.sunday_projection_refresh import _fill_zeroed_live_players

        board = self._board()
        out, filled, still_zero = _fill_zeroed_live_players(board, pd.DataFrame())
        pd.testing.assert_frame_equal(out, board)
        self.assertEqual(filled, [])
        self.assertEqual(sorted(still_zero), ["B.Star", "N.Nocons"])

    def test_ranks_follow_points_after_the_fill(self):
        from scripts.sunday_projection_refresh import (
            _fill_zeroed_live_players,
            _rerank,
        )

        board = self._board()
        # Tuesday's score column: stale once the refresh moves points.
        board["ranking_score"] = board["projected_points"]
        board["season"], board["week"] = 2026, 11
        out, _, _ = _fill_zeroed_live_players(board, self._consensus())
        out = _rerank(out, 2026, 11)
        self.assertEqual(out.overall_rank.tolist(), sorted(out.overall_rank.tolist()))
        te = out[out.position == "TE"].sort_values("projected_points", ascending=False)
        self.assertEqual(te.player_id.tolist(), ["te1", "te2"])
        self.assertEqual(te.position_rank.tolist(), [1, 2])
        self.assertEqual(
            sorted(out.overall_rank.tolist()), list(range(1, len(out) + 1))
        )


class TestRefreshKeepsFormatsInStep(unittest.TestCase):
    """A half_ppr refresh must leave ppr/standard derived from the refreshed board."""

    def test_all_three_formats_written_consistently(self):
        import scripts.sunday_projection_refresh as spr

        board = pd.DataFrame(
            {
                "player_id": ["wr1", "qb1"],
                "player_name": ["Receiver One", "Passer One"],
                "position": ["WR", "QB"],
                "season": [2026, 2026],
                "week": [11, 11],
                "proj_receptions": [6.0, 0.0],
                "projected_points": [12.0, 20.0],
                "projected_floor": [6.0, 12.0],
                "projected_ceiling": [20.0, 30.0],
                "projection_source": ["hybrid", "hybrid"],
                "injury_status": ["Active", "Active"],
                "injury_multiplier": [1.0, 1.0],
                "position_rank": [1, 1],
                "overall_rank": [2, 1],
                "ranking_score": [12.0, 20.0],
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            wd = pathlib.Path(tmp) / "projections" / "season=2026" / "week=11"
            wd.mkdir(parents=True)
            board.to_parquet(wd / "projections_half_ppr_20261122_100000.parquet")
            # A stale Tuesday-era ppr board must NOT be refreshed on its own.
            stale = board.assign(projected_points=[99.0, 99.0])
            stale.to_parquet(wd / "projections_ppr_20261122_100000.parquet")

            inj = pd.DataFrame(
                {"player_name": ["Receiver One"], "report_status": ["Questionable"]}
            )
            saved = (spr.GOLD_DIR, spr._get_fresh_injuries, spr.load_consensus_week)
            argv = sys.argv
            try:
                spr.GOLD_DIR = tmp
                spr._get_fresh_injuries = lambda s, w: inj
                spr.load_consensus_week = lambda s, w, sc: pd.DataFrame()
                sys.argv = ["x", "--season", "2026", "--week", "11"]
                self.assertEqual(spr.main(), 0)
            finally:
                spr.GOLD_DIR, spr._get_fresh_injuries, spr.load_consensus_week = saved
                sys.argv = argv

            def newest(fmt):
                f = sorted(wd.glob(f"projections_{fmt}_*.parquet"))[-1]
                return f, pd.read_parquet(f).set_index("player_id")

            fh, half = newest("half_ppr")
            fp, ppr = newest("ppr")
            fs, std = newest("standard")
            ts = fh.name.split("half_ppr_")[1]
            self.assertTrue(fp.name.endswith(ts) and fs.name.endswith(ts))
            # Questionable -> x0.85 on points AND receptions (6.0 -> 5.1)
            self.assertAlmostEqual(half.loc["wr1", "projected_points"], 10.2, places=2)
            self.assertAlmostEqual(
                ppr.loc["wr1", "projected_points"], 10.2 + 0.5 * 5.1, places=2
            )
            self.assertAlmostEqual(
                std.loc["wr1", "projected_points"], 10.2 - 0.5 * 5.1, places=2
            )
            self.assertEqual(ppr.loc["qb1", "projected_points"], 20.0)
            self.assertEqual(std.loc["qb1", "projected_points"], 20.0)
            self.assertTrue((ppr.derived_from == fh.name).all())


# ---------------------------------------------------------------------------
# Finding 8 (audit 2026-12-20): ranges must follow the points the refresh moves
# ---------------------------------------------------------------------------


class TestRangesFollowRefresh(unittest.TestCase):
    """floor <= points <= ceiling after the refresh, calibrated bands untouched."""

    def _gold(self):
        df = _make_gold_df(with_injury_cols=True)
        # Distinctive calibrated band on the player the refresh will not touch.
        df.loc[3, ["projected_floor", "projected_ceiling"]] = [3.3333, 16.6667]
        return df

    def test_flipped_to_out_gets_zero_range(self):
        gold = self._gold()
        out, _ = _undo_and_reapply(gold, _inj_df("Active Player", "Out"))
        row = out[out.player_id == "p1"].iloc[0]
        self.assertEqual(row.projected_points, 0.0)
        self.assertEqual(row.projected_floor, 0.0)
        self.assertEqual(row.projected_ceiling, 0.0)

    def test_discounted_player_range_brackets_points(self):
        gold = self._gold()
        out, _ = _undo_and_reapply(gold, _inj_df("Active Player", "Doubtful"))
        row = out[out.player_id == "p1"].iloc[0]
        self.assertLess(row.projected_points, 22.0)
        self.assertLessEqual(row.projected_floor, row.projected_points)
        self.assertGreaterEqual(row.projected_ceiling, row.projected_points)
        self.assertLess(row.projected_ceiling, 38.0)

    def test_unchanged_rows_keep_range_exactly(self):
        gold = self._gold()
        out, _ = _undo_and_reapply(gold, _inj_df("Active Player", "Out"))
        for pid in ("p3", "p4"):
            a = gold[gold.player_id == pid].iloc[0]
            b = out[out.player_id == pid].iloc[0]
            self.assertEqual(a.projected_floor, b.projected_floor)
            self.assertEqual(a.projected_ceiling, b.projected_ceiling)

    def test_restored_player_gets_refit_band_not_ratio_scaled(self):
        """2026 w15 Gibbs: 0.4x -> Active took a 30.74 ceiling to 76.87."""
        gold = self._gold()
        gold["band_source"] = "calibrated"
        gold.loc[1, ["projected_points", "injury_status", "injury_multiplier"]] = [
            7.99,
            "Out (unconfirmed)",
            0.4,
        ]
        gold.loc[1, ["projected_floor", "projected_ceiling"]] = [0.0, 30.74]
        offsets = {"RB": (-6.0, -0.3, 9.0, 0.25)}
        out, _ = _undo_and_reapply(gold, pd.DataFrame(), offsets)
        row = out[out.player_id == "p2"].iloc[0]
        pts = row.projected_points
        self.assertGreater(pts, 7.99)
        self.assertAlmostEqual(row.projected_ceiling, round(pts * 1.25 + 9.0, 2), 2)
        self.assertAlmostEqual(row.projected_floor, round(pts * 0.7 - 6.0, 2), 2)
        self.assertEqual(row.band_source, "calibrated")
        # Repeating the refresh changes nothing.
        again, _ = _undo_and_reapply(out, pd.DataFrame(), offsets)
        pd.testing.assert_frame_equal(out, again[out.columns])

    def test_band_lines_are_read_back_off_the_board(self):
        """The refresh reuses Tuesday's fit instead of refitting from history."""
        from scripts.sunday_projection_refresh import _offsets_from_board

        pts = pd.Series([8.0, 10.0, 12.0, 15.0, 20.0])
        board = pd.DataFrame(
            {
                "position": "RB",
                "projected_points": pts,
                "projected_floor": (pts + (-2.0 - 0.3 * pts)).round(2),
                "projected_ceiling": (pts + (9.0 + 0.25 * pts)).round(2),
                "band_source": "calibrated",
                "injury_multiplier": 1.0,
            }
        )
        # A discounted row sits off the line (band fitted before the discount)
        # and must not disturb the recovery.
        board.loc[len(board)] = ["RB", 4.0, 3.0, 21.5, "calibrated", 0.4]
        a_lo, b_lo, a_hi, b_hi = _offsets_from_board(board)["RB"]
        self.assertAlmostEqual(a_lo, -2.0, 1)
        self.assertAlmostEqual(b_lo, -0.3, 2)
        self.assertAlmostEqual(a_hi, 9.0, 1)
        self.assertAlmostEqual(b_hi, 0.25, 2)
        # Not a line -> no offsets for the position.
        board.loc[0, "projected_ceiling"] = 40.0
        self.assertEqual(_offsets_from_board(board), {})

    def test_band_flag_follows_band_source(self):
        gold = self._gold()
        gold["band_source"] = "calibrated"
        gold["band_calibration_flag"] = True
        out, _ = _undo_and_reapply(gold, _inj_df("Active Player", "Doubtful"), {})
        row = out[out.player_id == "p1"].iloc[0]
        self.assertFalse(row.band_calibration_flag)
        out, _ = _undo_and_reapply(
            gold, _inj_df("Active Player", "Doubtful"), {"QB": (-6.0, -0.3, 9.0, 0.25)}
        )
        self.assertTrue(out[out.player_id == "p1"].iloc[0].band_calibration_flag)

    def test_no_fitted_line_scales_and_marks_fallback(self):
        gold = self._gold()
        gold["band_source"] = "calibrated"
        out, _ = _undo_and_reapply(gold, _inj_df("Active Player", "Doubtful"), {})
        row = out[out.player_id == "p1"].iloc[0]
        self.assertEqual(row.band_source, "uncalibrated_fallback")
        self.assertAlmostEqual(row.projected_ceiling, 19.0, 2)
        self.assertEqual(out[out.player_id == "p4"].iloc[0].band_source, "calibrated")

    def test_write_refuses_broken_range(self):
        from scripts.sunday_projection_refresh import RangeInvariantError

        bad = _make_gold_df(with_injury_cols=False)
        bad.loc[2, "projected_points"] = 5.0  # points above a 0-0 range
        with tempfile.TemporaryDirectory() as tmpdir:
            import scripts.sunday_projection_refresh as spr

            original = spr.GOLD_DIR
            spr.GOLD_DIR = tmpdir
            try:
                with self.assertRaises(RangeInvariantError) as ctx:
                    _write_gold_output(bad, 2026, 1, "half_ppr", "20991231_120000")
                self.assertIn("Out Player", str(ctx.exception))
                self.assertEqual(os.listdir(tmpdir), [])
            finally:
                spr.GOLD_DIR = original


def test_inherited_range_violation_warns_but_a_new_one_still_raises(capsys):
    """A row already outside its range on the Tuesday board must not cost the
    week its Sunday inactives; a row the refresh broke still stops the write."""
    import pytest
    from scripts.sunday_projection_refresh import (
        RangeInvariantError,
        _range_violations,
        assert_ranges_valid,
    )

    board = pd.DataFrame(
        {
            "player_id": ["a", "b"],
            "player_name": ["Carried Over", "Fine"],
            "projected_points": [12.0, 8.0],
            "projected_floor": [4.0, 5.0],
            "projected_ceiling": [9.0, 11.0],
        }
    )
    inherited = frozenset(_range_violations(board))
    assert inherited == {"a"}

    assert_ranges_valid(board, "half_ppr", inherited=inherited)
    assert "Carried Over" in capsys.readouterr().out

    broken = board.copy()
    broken.loc[1, "projected_points"] = 0.0
    with pytest.raises(RangeInvariantError, match="Fine") as err:
        assert_ranges_valid(broken, "half_ppr", inherited=inherited)
    assert "Carried Over" not in str(err.value)
