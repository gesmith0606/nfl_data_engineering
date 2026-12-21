#!/usr/bin/env python3
"""Tests for player-week feature vector assembly.

Validates that assemble_player_features() joins 9 Silver sources correctly,
enforces temporal integrity via shift(1), includes matchup features,
derives Vegas implied team totals, detects leakage, and filters eligible players.
"""

import os
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

# Project src/ on path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config import PLAYER_LABEL_COLUMNS


# ---------------------------------------------------------------------------
# Fixtures — synthetic DataFrames mimicking Silver schemas
# ---------------------------------------------------------------------------


@pytest.fixture
def usage_df():
    """Silver players/usage with 20 rows: mix of QB/RB/WR/TE/K, varying snap_pct_roll3."""
    np.random.seed(42)
    players = [
        ("P001", "QB1", "KC", "BUF", "QB", 0.80),
        ("P002", "RB1", "KC", "BUF", "RB", 0.55),
        ("P003", "WR1", "BUF", "KC", "WR", 0.65),
        ("P004", "TE1", "BUF", "KC", "TE", 0.40),
        ("P005", "K1", "KC", "BUF", "K", 0.10),  # Excluded: not skill pos
        ("P006", "RB2", "KC", "BUF", "RB", 0.15),  # Excluded: snap < 0.20
        ("P007", "WR2", "BUF", "KC", "WR", 0.30),
        ("P008", "QB2", "BUF", "KC", "QB", 0.70),
        ("P009", "TE2", "KC", "BUF", "TE", 0.25),
        ("P010", "RB3", "BUF", "KC", "RB", 0.50),
    ]
    rows = []
    for week in [1, 2]:
        for pid, name, team, opp, pos, snap in players:
            rows.append(
                {
                    "player_id": pid,
                    "player_name": name,
                    "recent_team": team,
                    "opponent_team": opp,
                    "position": pos,
                    "season": 2024,
                    "week": week,
                    "snap_pct_roll3": snap,
                    "targets_roll3": np.random.uniform(2, 10),
                    "carries_roll3": np.random.uniform(0, 15),
                    "passing_yards_roll3": (
                        np.random.uniform(0, 300) if pos == "QB" else 0.0
                    ),
                    "rushing_yards_roll3": np.random.uniform(10, 80),
                    "receiving_yards_roll3": (
                        np.random.uniform(10, 80) if pos in ("WR", "TE", "RB") else 0.0
                    ),
                    # Raw stats (labels, not features)
                    "targets": np.random.randint(0, 12),
                    "carries": np.random.randint(0, 20),
                    "passing_yards": np.random.randint(0, 400) if pos == "QB" else 0,
                    "rushing_yards": np.random.randint(0, 120),
                    "receiving_yards": (
                        np.random.randint(0, 120) if pos in ("WR", "TE", "RB") else 0
                    ),
                    "receptions": np.random.randint(0, 10),
                    "passing_tds": np.random.randint(0, 4) if pos == "QB" else 0,
                    "rushing_tds": np.random.randint(0, 2),
                    "receiving_tds": np.random.randint(0, 2),
                    "interceptions": np.random.randint(0, 3) if pos == "QB" else 0,
                    "fantasy_points_ppr": np.random.uniform(0, 35),
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def advanced_df():
    """Silver players/advanced with matching player rows."""
    rows = []
    for week in [1, 2]:
        for pid in [
            "P001",
            "P002",
            "P003",
            "P004",
            "P005",
            "P006",
            "P007",
            "P008",
            "P009",
            "P010",
        ]:
            rows.append(
                {
                    "player_gsis_id": pid,
                    "season": 2024,
                    "week": week,
                    "ngs_avg_separation": np.random.uniform(1.0, 4.0),
                    "pfr_receiving_yards_per_route": np.random.uniform(0.5, 3.0),
                    "qbr_total_epa": np.random.uniform(-5.0, 10.0),
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def historical_df():
    """Silver players/historical — one row per player (static dimension)."""
    rows = []
    for pid in [
        "P001",
        "P002",
        "P003",
        "P004",
        "P005",
        "P006",
        "P007",
        "P008",
        "P009",
        "P010",
    ]:
        rows.append(
            {
                "gsis_id": pid,
                "draft_round": np.random.randint(1, 8),
                "draft_pick": np.random.randint(1, 260),
                "draft_value": np.random.uniform(0.1, 10.0),
                "speed_score": np.random.uniform(70, 110),
                "burst_score": np.random.uniform(90, 130),
            }
        )
    return pd.DataFrame(rows)


@pytest.fixture
def defense_df():
    """Silver defense/positional — 2 weeks per team/position."""
    rows = []
    teams = ["KC", "BUF"]
    positions = ["QB", "RB", "WR", "TE"]
    for team in teams:
        for pos in positions:
            for week in [1, 2]:
                rows.append(
                    {
                        "team": team,
                        "position": pos,
                        "season": 2024,
                        "week": week,
                        "avg_pts_allowed": np.random.uniform(10, 25),
                        "rank": np.random.randint(1, 33),
                    }
                )
    return pd.DataFrame(rows)


@pytest.fixture
def team_quality_df():
    """Silver teams/player_quality."""
    rows = []
    for team in ["KC", "BUF"]:
        for week in [1, 2]:
            rows.append(
                {
                    "team": team,
                    "season": 2024,
                    "week": week,
                    "qb_passing_epa": np.random.uniform(-0.2, 0.3),
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def game_context_df():
    """Silver teams/game_context."""
    rows = []
    for team in ["KC", "BUF"]:
        for week in [1, 2]:
            rows.append(
                {
                    "team": team,
                    "season": 2024,
                    "week": week,
                    "is_home": 1 if team == "KC" else 0,
                    "rest_days": 7,
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def market_data_df():
    """Silver teams/market_data."""
    rows = []
    for team in ["KC", "BUF"]:
        for week in [1, 2]:
            rows.append(
                {
                    "team": team,
                    "season": 2024,
                    "week": week,
                    "opening_spread": -3.0 if team == "KC" else 3.0,
                    "opening_total": 48.5,
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def pbp_metrics_df():
    """Silver teams/pbp_metrics."""
    rows = []
    for team in ["KC", "BUF"]:
        for week in [1, 2]:
            rows.append(
                {
                    "team": team,
                    "season": 2024,
                    "week": week,
                    "off_epa_per_play": np.random.uniform(-0.1, 0.2),
                    "def_epa_per_play": np.random.uniform(-0.2, 0.1),
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def tendencies_df():
    """Silver teams/tendencies."""
    rows = []
    for team in ["KC", "BUF"]:
        for week in [1, 2]:
            rows.append(
                {
                    "team": team,
                    "season": 2024,
                    "week": week,
                    "pace": np.random.uniform(25, 35),
                    "pass_rate_over_expected": np.random.uniform(-0.1, 0.1),
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def schedules_df():
    """Bronze schedules for implied total computation."""
    return pd.DataFrame(
        [
            {
                "season": 2024,
                "week": 1,
                "home_team": "KC",
                "away_team": "BUF",
                "spread_line": -3.0,
                "total_line": 48.0,
                "game_type": "REG",
            },
            {
                "season": 2024,
                "week": 2,
                "home_team": "BUF",
                "away_team": "KC",
                "spread_line": 1.5,
                "total_line": 50.0,
                "game_type": "REG",
            },
        ]
    )


def _build_mock_readers(
    usage_df,
    advanced_df,
    historical_df,
    defense_df,
    team_quality_df,
    game_context_df,
    market_data_df,
    pbp_metrics_df,
    tendencies_df,
    schedules_df,
):
    """Return mock functions for _read_latest_local and _read_bronze_schedules."""
    source_map = {
        "players/usage": usage_df,
        "players/advanced": advanced_df,
        "players/historical": historical_df,
        "defense/positional": defense_df,
        "teams/player_quality": team_quality_df,
        "teams/game_context": game_context_df,
        "teams/market_data": market_data_df,
        "teams/pbp_metrics": pbp_metrics_df,
        "teams/tendencies": tendencies_df,
    }

    def mock_read_latest(subdir, season):
        return source_map.get(subdir, pd.DataFrame()).copy()

    def mock_read_schedules(season):
        return schedules_df.copy()

    return mock_read_latest, mock_read_schedules


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestAssemblePlayerFeatures:
    """Test core feature assembly from 9 Silver sources."""

    def test_assemble_player_features(
        self,
        usage_df,
        advanced_df,
        historical_df,
        defense_df,
        team_quality_df,
        game_context_df,
        market_data_df,
        pbp_metrics_df,
        tendencies_df,
        schedules_df,
    ):
        """assemble_player_features returns DataFrame with columns from all sources."""
        from player_feature_engineering import assemble_player_features

        mock_read, mock_sched = _build_mock_readers(
            usage_df,
            advanced_df,
            historical_df,
            defense_df,
            team_quality_df,
            game_context_df,
            market_data_df,
            pbp_metrics_df,
            tendencies_df,
            schedules_df,
        )

        with patch(
            "player_feature_engineering._read_latest_local", side_effect=mock_read
        ), patch(
            "player_feature_engineering._read_bronze_schedules", side_effect=mock_sched
        ):
            result = assemble_player_features(2024)

        assert not result.empty, "Result should not be empty"
        # Columns from advanced source
        assert "ngs_avg_separation" in result.columns
        # Columns from team quality
        assert "qb_passing_epa" in result.columns
        # Historical columns
        assert "draft_round" in result.columns
        # Core identifier present
        assert "player_id" in result.columns

    def test_matchup_features_lagged(
        self,
        usage_df,
        advanced_df,
        historical_df,
        defense_df,
        team_quality_df,
        game_context_df,
        market_data_df,
        pbp_metrics_df,
        tendencies_df,
        schedules_df,
    ):
        """Matchup features opp_avg_pts_allowed and opp_rank use week N-1 values."""
        from player_feature_engineering import assemble_player_features

        mock_read, mock_sched = _build_mock_readers(
            usage_df,
            advanced_df,
            historical_df,
            defense_df,
            team_quality_df,
            game_context_df,
            market_data_df,
            pbp_metrics_df,
            tendencies_df,
            schedules_df,
        )

        with patch(
            "player_feature_engineering._read_latest_local", side_effect=mock_read
        ), patch(
            "player_feature_engineering._read_bronze_schedules", side_effect=mock_sched
        ):
            result = assemble_player_features(2024)

        assert "opp_avg_pts_allowed" in result.columns
        assert "opp_rank" in result.columns

        # Week 1 should have NaN matchup features (no prior week)
        week1 = result[result["week"] == 1]
        if not week1.empty:
            assert (
                week1["opp_avg_pts_allowed"].isna().all()
            ), "Week 1 should have NaN matchup features (no prior week data)"

        # Week 2 should have values from week 1
        week2 = result[result["week"] == 2]
        if not week2.empty:
            assert (
                week2["opp_avg_pts_allowed"].notna().any()
            ), "Week 2 should have non-NaN matchup features from week 1"

    def test_implied_team_totals(
        self,
        usage_df,
        advanced_df,
        historical_df,
        defense_df,
        team_quality_df,
        game_context_df,
        market_data_df,
        pbp_metrics_df,
        tendencies_df,
        schedules_df,
    ):
        """implied_team_total column exists and is clipped to [5.0, 45.0]."""
        from player_feature_engineering import assemble_player_features

        mock_read, mock_sched = _build_mock_readers(
            usage_df,
            advanced_df,
            historical_df,
            defense_df,
            team_quality_df,
            game_context_df,
            market_data_df,
            pbp_metrics_df,
            tendencies_df,
            schedules_df,
        )

        with patch(
            "player_feature_engineering._read_latest_local", side_effect=mock_read
        ), patch(
            "player_feature_engineering._read_bronze_schedules", side_effect=mock_sched
        ):
            result = assemble_player_features(2024)

        assert "implied_team_total" in result.columns
        valid = result["implied_team_total"].dropna()
        assert (valid >= 5.0).all(), "Implied total should be >= 5.0"
        assert (valid <= 45.0).all(), "Implied total should be <= 45.0"

        # Check formula for KC week 1: home team, spread_line=-3.0 (nflverse:
        # home DOG by 3), total=48.0 → implied_home = (48/2) + (-3/2) = 22.5
        kc_w1 = result[(result["recent_team"] == "KC") & (result["week"] == 1)]
        if not kc_w1.empty:
            expected = 22.5
            actual = kc_w1["implied_team_total"].iloc[0]
            assert abs(actual - expected) < 0.1, f"Expected ~{expected}, got {actual}"


class TestTemporalIntegrity:
    """Test validate_temporal_integrity()."""

    def test_temporal_integrity_passes(self):
        """Properly shifted rolling columns pass validation."""
        from player_feature_engineering import validate_temporal_integrity

        np.random.seed(123)
        n = 100
        # Raw stats are random
        raw = np.random.randn(n) * 50 + 200
        # Rolling is shifted (different distribution, moderate correlation)
        roll = np.random.randn(n) * 30 + 180
        df = pd.DataFrame(
            {
                "passing_yards": raw,
                "passing_yards_roll3": roll,
                "rushing_yards": np.random.randn(n) * 20,
                "rushing_yards_roll3": np.random.randn(n) * 15,
                "receiving_yards": np.random.randn(n) * 20,
                "receiving_yards_roll3": np.random.randn(n) * 15,
                "targets": np.random.randn(n) * 3,
                "targets_roll3": np.random.randn(n) * 2,
                "carries": np.random.randn(n) * 5,
                "carries_roll3": np.random.randn(n) * 4,
            }
        )
        violations = validate_temporal_integrity(df)
        assert len(violations) == 0, f"Expected no violations, got {violations}"

    def test_temporal_integrity_detects_violation(self):
        """Unshifted rolling columns (r=1.0) are flagged."""
        from player_feature_engineering import validate_temporal_integrity

        n = 100
        raw = np.random.randn(n) * 50 + 200
        df = pd.DataFrame(
            {
                "snap_pct": raw,
                "snap_pct_roll3": raw,  # Same values = r=1.0 = leakage
                "target_share": np.random.randn(n) * 20,
                "target_share_roll3": np.random.randn(n) * 15,
                "carry_share": np.random.randn(n) * 20,
                "carry_share_roll3": np.random.randn(n) * 15,
            }
        )
        violations = validate_temporal_integrity(df)
        assert len(violations) > 0, "Should detect violation when roll3 == raw"
        assert any("snap_pct" in v[0] for v in violations)


class TestLeakageDetection:
    """Test detect_leakage()."""

    def test_detect_leakage_flags_high_corr(self):
        """Feature perfectly correlated to target is flagged."""
        from player_feature_engineering import detect_leakage

        np.random.seed(42)
        n = 100
        target = np.random.randn(n) * 50 + 200
        df = pd.DataFrame(
            {
                "leaky_feature": target * 1.0,  # r = 1.0
                "safe_feature": np.random.randn(n),
                "passing_yards": target,
            }
        )
        warnings = detect_leakage(
            df,
            feature_cols=["leaky_feature", "safe_feature"],
            target_cols=["passing_yards"],
            threshold=0.90,
        )
        assert len(warnings) > 0, "Should flag leaky_feature"
        assert any("leaky_feature" in w[0] for w in warnings)

    def test_detect_leakage_passes_normal(self):
        """Feature with moderate correlation (r~0.5) is not flagged."""
        from player_feature_engineering import detect_leakage

        np.random.seed(42)
        n = 200
        target = np.random.randn(n) * 50 + 200
        noise = np.random.randn(n) * 50
        df = pd.DataFrame(
            {
                "moderate_feature": target * 0.5 + noise,
                "passing_yards": target,
            }
        )
        warnings = detect_leakage(
            df,
            feature_cols=["moderate_feature"],
            target_cols=["passing_yards"],
            threshold=0.90,
        )
        assert (
            len(warnings) == 0
        ), f"Should not flag moderate correlation, got {warnings}"


class TestEligibilityFilter:
    """Test player eligibility filter."""

    def test_eligibility_filter(self, usage_df):
        """Only QB/RB/WR/TE with snap_pct_roll3 >= 0.20 pass."""
        from player_feature_engineering import _filter_eligible_players

        result = _filter_eligible_players(usage_df)

        # K (P005) excluded — not skill position
        assert "K" not in result["position"].values, "Kicker should be excluded"

        # P006 (RB, snap=0.15) excluded — below threshold
        assert "P006" not in result["player_id"].values, "Low snap player excluded"

        # P001 (QB, 0.80), P002 (RB, 0.55), P003 (WR, 0.65) should pass
        for pid in ["P001", "P002", "P003"]:
            assert pid in result["player_id"].values, f"{pid} should pass filter"


class TestGetPlayerFeatureColumns:
    """Test get_player_feature_columns()."""

    def test_get_player_feature_columns(self):
        """Returns only numeric non-identifier non-label columns."""
        from player_feature_engineering import get_player_feature_columns

        df = pd.DataFrame(
            {
                "player_id": ["P001", "P002"],
                "season": [2024, 2024],
                "week": [1, 1],
                "position": ["QB", "RB"],
                "passing_yards": [300, 0],  # label
                "targets": [0, 5],  # label
                "snap_pct_roll3": [0.8, 0.5],  # feature
                "draft_round": [1, 3],  # feature
                "qb_passing_epa": [0.15, -0.1],  # same-week team metric (leak)
                "qb_passing_epa_roll3": [0.12, -0.05],  # lagged variant (valid)
                "ngs_catch_percentage": [70.0, 65.0],  # same-week NGS (leak)
                "wr_matchup_yac_per_catch": [5.0, 4.0],  # same-game graph (leak)
                "rec_tds": [45, 2],  # career outcome total (future-informed)
            }
        )
        features = get_player_feature_columns(df)

        # Should include numeric features
        assert "snap_pct_roll3" in features
        assert "draft_round" in features
        assert "qb_passing_epa_roll3" in features

        # Should exclude identifiers and labels
        assert "player_id" not in features
        assert "season" not in features
        assert "position" not in features
        assert "passing_yards" not in features
        assert "targets" not in features

        # v4.2 leakage audit: same-week and future-informed columns excluded
        assert "qb_passing_epa" not in features
        assert "ngs_catch_percentage" not in features
        assert "wr_matchup_yac_per_catch" not in features
        assert "rec_tds" not in features


# ---------------------------------------------------------------------------
# Integration tests using real local Silver data
# ---------------------------------------------------------------------------


class TestEfficiencyFeatures:
    """Test compute_efficiency_features()."""

    def test_efficiency_features_yards_per_carry(self):
        """yards_per_carry_roll3 = rushing_yards_roll3 / carries_roll3."""
        from player_feature_engineering import compute_efficiency_features

        df = pd.DataFrame(
            {
                "carries_roll3": [10.0, 20.0],
                "rushing_yards_roll3": [50.0, 100.0],
                "targets_roll3": [5.0, 8.0],
                "receiving_yards_roll3": [40.0, 60.0],
                "receptions_roll3": [3.0, 6.0],
                "rushing_tds_roll3": [1.0, 2.0],
                "receiving_tds_roll3": [0.0, 1.0],
                "carries_roll6": [12.0, 18.0],
                "rushing_yards_roll6": [60.0, 90.0],
                "targets_roll6": [6.0, 7.0],
                "receiving_yards_roll6": [45.0, 55.0],
                "receptions_roll6": [4.0, 5.0],
                "rushing_tds_roll6": [1.0, 1.0],
                "receiving_tds_roll6": [1.0, 0.0],
            }
        )
        result = compute_efficiency_features(df)
        assert abs(result["yards_per_carry_roll3"].iloc[0] - 5.0) < 1e-6
        assert abs(result["yards_per_carry_roll3"].iloc[1] - 5.0) < 1e-6

    def test_efficiency_features_zero_denominator(self):
        """Zero carries => yards_per_carry_roll3 is NaN (not inf)."""
        from player_feature_engineering import compute_efficiency_features

        df = pd.DataFrame(
            {
                "carries_roll3": [0.0],
                "rushing_yards_roll3": [50.0],
                "targets_roll3": [0.0],
                "receiving_yards_roll3": [0.0],
                "receptions_roll3": [0.0],
                "rushing_tds_roll3": [0.0],
                "receiving_tds_roll3": [0.0],
                "carries_roll6": [0.0],
                "rushing_yards_roll6": [0.0],
                "targets_roll6": [0.0],
                "receiving_yards_roll6": [0.0],
                "receptions_roll6": [0.0],
                "rushing_tds_roll6": [0.0],
                "receiving_tds_roll6": [0.0],
            }
        )
        result = compute_efficiency_features(df)
        assert pd.isna(result["yards_per_carry_roll3"].iloc[0])
        assert (
            not np.isinf(result["yards_per_carry_roll3"].iloc[0])
            if not pd.isna(result["yards_per_carry_roll3"].iloc[0])
            else True
        )

    def test_efficiency_features_all_ratios(self):
        """All 12 ratio columns are created (6 ratios x 2 windows)."""
        from player_feature_engineering import compute_efficiency_features

        df = pd.DataFrame(
            {
                "carries_roll3": [10.0],
                "rushing_yards_roll3": [50.0],
                "targets_roll3": [5.0],
                "receiving_yards_roll3": [40.0],
                "receptions_roll3": [3.0],
                "rushing_tds_roll3": [1.0],
                "receiving_tds_roll3": [1.0],
                "carries_roll6": [12.0],
                "rushing_yards_roll6": [60.0],
                "targets_roll6": [6.0],
                "receiving_yards_roll6": [45.0],
                "receptions_roll6": [4.0],
                "rushing_tds_roll6": [1.0],
                "receiving_tds_roll6": [1.0],
            }
        )
        result = compute_efficiency_features(df)
        expected_cols = [
            "yards_per_carry_roll3",
            "yards_per_carry_roll6",
            "yards_per_target_roll3",
            "yards_per_target_roll6",
            "yards_per_reception_roll3",
            "yards_per_reception_roll6",
            "catch_rate_roll3",
            "catch_rate_roll6",
            "rush_td_rate_roll3",
            "rush_td_rate_roll6",
            "rec_td_rate_roll3",
            "rec_td_rate_roll6",
        ]
        for col in expected_cols:
            assert col in result.columns, f"Missing column: {col}"
        assert len(expected_cols) == 12


class TestTdRegressionFeatures:
    """Test compute_td_regression_features()."""

    def test_td_regression_position_avg(self):
        """rz_target_share_roll3=0.20, position=RB => expected_td_pos_avg = 0.20 * 0.08 = 0.016."""
        from player_feature_engineering import compute_td_regression_features

        df = pd.DataFrame(
            {
                "rz_target_share_roll3": [0.20],
                "position": ["RB"],
            }
        )
        result = compute_td_regression_features(df)
        assert "expected_td_pos_avg" in result.columns
        assert abs(result["expected_td_pos_avg"].iloc[0] - 0.016) < 1e-6

    def test_td_regression_player_specific(self):
        """rz_target_share_roll3=0.20, rec_td_rate_roll6=0.10 => expected_td_player = 0.02."""
        from player_feature_engineering import compute_td_regression_features

        df = pd.DataFrame(
            {
                "rz_target_share_roll3": [0.20],
                "rec_td_rate_roll6": [0.10],
                "position": ["WR"],
            }
        )
        result = compute_td_regression_features(df)
        assert "expected_td_player" in result.columns
        assert abs(result["expected_td_player"].iloc[0] - 0.02) < 1e-6

    def test_td_regression_computes_rolling_when_missing(self):
        """If rz_target_share present but rz_target_share_roll3 absent, function computes rolling."""
        from player_feature_engineering import compute_td_regression_features

        df = pd.DataFrame(
            {
                "player_id": ["P1"] * 6,
                "season": [2024] * 6,
                "week": [1, 2, 3, 4, 5, 6],
                "rz_target_share": [0.10, 0.20, 0.30, 0.15, 0.25, 0.20],
                "position": ["WR"] * 6,
            }
        )
        result = compute_td_regression_features(df)
        assert "rz_target_share_roll3" in result.columns
        # Week 1: shift(1) means NaN (no prior data)
        assert pd.isna(result["rz_target_share_roll3"].iloc[0])
        # Week 4: shift(1) then rolling(3, min_periods=1) over weeks 1,2,3
        # shift(1) at week 4 gives [0.10, 0.20, 0.30] -> mean = 0.20
        assert abs(result["rz_target_share_roll3"].iloc[3] - 0.20) < 1e-6


class TestMomentumFeatures:
    """Test compute_momentum_features()."""

    def test_momentum_snap_pct_delta(self):
        """snap_pct_roll3=0.80, snap_pct_roll6=0.60 => snap_pct_delta=0.20."""
        from player_feature_engineering import compute_momentum_features

        df = pd.DataFrame(
            {
                "snap_pct_roll3": [0.80],
                "snap_pct_roll6": [0.60],
                "target_share_roll3": [0.25],
                "target_share_roll6": [0.20],
                "carry_share_roll3": [0.40],
                "carry_share_roll6": [0.50],
            }
        )
        result = compute_momentum_features(df)
        assert abs(result["snap_pct_delta"].iloc[0] - 0.20) < 1e-6

    def test_momentum_carry_share_delta(self):
        """carry_share_roll3=0.40, carry_share_roll6=0.50 => carry_share_delta=-0.10."""
        from player_feature_engineering import compute_momentum_features

        df = pd.DataFrame(
            {
                "snap_pct_roll3": [0.70],
                "snap_pct_roll6": [0.70],
                "target_share_roll3": [0.15],
                "target_share_roll6": [0.15],
                "carry_share_roll3": [0.40],
                "carry_share_roll6": [0.50],
            }
        )
        result = compute_momentum_features(df)
        assert abs(result["carry_share_delta"].iloc[0] - (-0.10)) < 1e-6

    def test_momentum_missing_columns_skipped(self):
        """If carry_share_roll3 not in columns, carry_share_delta is not created."""
        from player_feature_engineering import compute_momentum_features

        df = pd.DataFrame(
            {
                "snap_pct_roll3": [0.80],
                "snap_pct_roll6": [0.60],
            }
        )
        result = compute_momentum_features(df)
        assert "snap_pct_delta" in result.columns
        assert "carry_share_delta" not in result.columns
        assert "target_share_delta" not in result.columns


class TestNewFeaturesAutoDiscovered:
    """Test that new features are auto-discovered by get_player_feature_columns."""

    def test_new_features_auto_discovered(self):
        """After compute_* functions, get_player_feature_columns returns new feature columns."""
        from player_feature_engineering import (
            compute_efficiency_features,
            compute_momentum_features,
            compute_td_regression_features,
            get_player_feature_columns,
        )

        df = pd.DataFrame(
            {
                "player_id": ["P1"],
                "season": [2024],
                "week": [1],
                "position": ["RB"],
                "carries_roll3": [10.0],
                "rushing_yards_roll3": [50.0],
                "targets_roll3": [5.0],
                "receiving_yards_roll3": [40.0],
                "receptions_roll3": [3.0],
                "rushing_tds_roll3": [1.0],
                "receiving_tds_roll3": [1.0],
                "carries_roll6": [12.0],
                "rushing_yards_roll6": [60.0],
                "targets_roll6": [6.0],
                "receiving_yards_roll6": [45.0],
                "receptions_roll6": [4.0],
                "rushing_tds_roll6": [1.0],
                "receiving_tds_roll6": [1.0],
                "rz_target_share_roll3": [0.20],
                "snap_pct_roll3": [0.80],
                "snap_pct_roll6": [0.60],
                "target_share_roll3": [0.25],
                "target_share_roll6": [0.20],
                "carry_share_roll3": [0.40],
                "carry_share_roll6": [0.50],
            }
        )
        df = compute_efficiency_features(df)
        df = compute_td_regression_features(df)
        df = compute_momentum_features(df)
        feat_cols = get_player_feature_columns(df)
        assert "yards_per_carry_roll3" in feat_cols
        assert "expected_td_pos_avg" in feat_cols
        assert "snap_pct_delta" in feat_cols


@pytest.mark.skipif(
    not os.path.exists(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "data",
            "silver",
            "players",
            "usage",
            "season=2024",
        )
    ),
    reason="Real Silver data not available locally",
)
class TestRealDataAssembly:
    """Integration tests using actual local Silver data."""

    def test_real_data_assembly(self):
        """Assemble features for 2024 and validate structure."""
        from player_feature_engineering import (
            assemble_player_features,
            get_player_feature_columns,
        )

        df = assemble_player_features(2024)
        assert len(df) > 0, "No rows assembled"
        assert "player_id" in df.columns
        assert "position" in df.columns
        assert "season" in df.columns
        assert "week" in df.columns
        # All positions are skill positions
        assert set(df["position"].unique()).issubset({"QB", "RB", "WR", "TE"})
        # Feature count in expected range
        feat_cols = get_player_feature_columns(df)
        assert len(feat_cols) >= 50, f"Only {len(feat_cols)} features -- expected 50+"

    def test_real_data_no_leakage(self):
        """Leakage detection finds zero violations on real data."""
        from player_feature_engineering import (
            assemble_player_features,
            detect_leakage,
            get_player_feature_columns,
        )

        df = assemble_player_features(2024)
        feat_cols = get_player_feature_columns(df)
        warnings = detect_leakage(df, feat_cols, PLAYER_LABEL_COLUMNS)
        assert len(warnings) == 0, f"Leakage detected: {warnings}"

    def test_real_data_temporal_integrity(self):
        """Temporal integrity validation finds zero violations on real data."""
        from player_feature_engineering import (
            assemble_player_features,
            validate_temporal_integrity,
        )

        df = assemble_player_features(2024)
        violations = validate_temporal_integrity(df)
        assert len(violations) == 0, f"Temporal violations: {violations}"

    def test_real_data_has_matchup_features(self):
        """Real data includes opponent defense rank and EPA proxy."""
        from player_feature_engineering import assemble_player_features

        df = assemble_player_features(2024)
        assert (
            "opp_avg_pts_allowed" in df.columns or "opp_rank" in df.columns
        ), "Missing matchup features"

    def test_real_data_has_implied_totals(self):
        """Real data includes Vegas implied team totals."""
        from player_feature_engineering import assemble_player_features

        df = assemble_player_features(2024)
        assert "implied_team_total" in df.columns, "Missing implied_team_total"
        # Values should be clipped
        valid = df["implied_team_total"].dropna()
        if len(valid) > 0:
            assert valid.min() >= 5.0, f"implied_team_total below 5.0: {valid.min()}"
            assert valid.max() <= 45.0, f"implied_team_total above 45.0: {valid.max()}"


class TestInteractionFeatures:
    """Tests for compute_interaction_features()."""

    def test_creates_expected_interaction_columns(self):
        """Interaction features are created for available stat-context pairs."""
        from player_feature_engineering import compute_interaction_features

        df = pd.DataFrame(
            {
                "rushing_yards_roll3": [50.0, 60.0, 70.0],
                "receiving_yards_roll3": [30.0, 40.0, 50.0],
                "implied_team_total": [24.0, 26.0, 22.0],
                "opp_avg_pts_allowed": [15.0, 20.0, 18.0],
                "snap_pct_roll3": [0.6, 0.8, 0.7],
            }
        )

        result = compute_interaction_features(df)

        # rushing_yards interactions
        assert "rushing_yards_x_implied_total" in result.columns
        assert "rushing_yards_x_opp_rank" in result.columns
        assert "rushing_yards_x_snap_pct" in result.columns
        # receiving_yards interactions
        assert "receiving_yards_x_implied_total" in result.columns

    def test_interaction_values_are_products(self):
        """Interaction values equal stat * context column."""
        from player_feature_engineering import compute_interaction_features

        df = pd.DataFrame(
            {
                "rushing_yards_roll3": [50.0, 100.0],
                "implied_team_total": [24.0, 30.0],
                "opp_avg_pts_allowed": [15.0, 20.0],
                "snap_pct_roll3": [0.6, 0.8],
            }
        )

        result = compute_interaction_features(df)

        np.testing.assert_array_almost_equal(
            result["rushing_yards_x_implied_total"].values,
            [50.0 * 24.0, 100.0 * 30.0],
        )
        np.testing.assert_array_almost_equal(
            result["rushing_yards_x_snap_pct"].values,
            [50.0 * 0.6, 100.0 * 0.8],
        )

    def test_missing_context_column_skipped(self):
        """Missing context columns are skipped without error."""
        from player_feature_engineering import compute_interaction_features

        df = pd.DataFrame(
            {
                "rushing_yards_roll3": [50.0, 60.0],
                # No implied_team_total, opp_avg_pts_allowed, or snap_pct_roll3
            }
        )

        result = compute_interaction_features(df)
        # No interaction columns should be created
        interaction_cols = [c for c in result.columns if "_x_" in c]
        assert len(interaction_cols) == 0

    def test_missing_stat_column_skipped(self):
        """Missing stat columns are skipped without error."""
        from player_feature_engineering import compute_interaction_features

        df = pd.DataFrame(
            {
                "implied_team_total": [24.0, 26.0],
                "snap_pct_roll3": [0.6, 0.8],
                # No rolling stat columns
            }
        )

        result = compute_interaction_features(df)
        interaction_cols = [c for c in result.columns if "_x_" in c]
        assert len(interaction_cols) == 0

    def test_nan_propagation(self):
        """NaN in either column produces NaN in the interaction."""
        from player_feature_engineering import compute_interaction_features

        df = pd.DataFrame(
            {
                "rushing_yards_roll3": [50.0, np.nan, 70.0],
                "implied_team_total": [24.0, 26.0, np.nan],
                "opp_avg_pts_allowed": [15.0, 20.0, 18.0],
                "snap_pct_roll3": [0.6, 0.8, 0.7],
            }
        )

        result = compute_interaction_features(df)

        # Row 1: NaN stat -> NaN interaction
        assert np.isnan(result["rushing_yards_x_implied_total"].iloc[1])
        # Row 2: NaN context -> NaN interaction
        assert np.isnan(result["rushing_yards_x_implied_total"].iloc[2])
        # Row 0: both present -> valid
        assert result["rushing_yards_x_implied_total"].iloc[0] == 50.0 * 24.0

    def test_does_not_modify_original(self):
        """compute_interaction_features returns a copy, not modifying the input."""
        from player_feature_engineering import compute_interaction_features

        df = pd.DataFrame(
            {
                "rushing_yards_roll3": [50.0],
                "implied_team_total": [24.0],
                "opp_avg_pts_allowed": [15.0],
                "snap_pct_roll3": [0.6],
            }
        )
        original_cols = list(df.columns)

        compute_interaction_features(df)
        assert list(df.columns) == original_cols


class TestJoinRedZoneFeaturesGraphWins:
    """Regression tests for the graph_red_zone merge/cleanup bug.

    compute_td_regression_features() computes an early, unsorted
    shift(1).rolling(3) fallback for rz_target_share_roll3 when the raw
    rz_target_share column is present but the rolled column isn't. Later,
    _join_red_zone_features() left-joins the correct graph-derived version
    of the same column. Because the column already exists on df, the old
    code suffixed the incoming (correct) column to "__rz" and then dropped
    every "__rz" column during cleanup -- discarding the correct value and
    leaving the wrong fallback in place permanently. The fix makes the
    graph-derived value win, falling back to the pre-existing value only
    where the graph join has no match.
    """

    def test_graph_value_overrides_unsorted_fallback(self):
        from player_feature_engineering import _join_red_zone_features

        df = pd.DataFrame(
            {
                "player_id": ["P1", "P2", "P3"],
                "season": [2024, 2024, 2024],
                "week": [3, 3, 5],
                # P1: wrong value from the unsorted shift/rolling fallback.
                # P2: fallback never populated this player (no prior data).
                # P3: fallback value present, but no graph row exists for it.
                "rz_target_share_roll3": [0.05, np.nan, 0.11],
            }
        )
        rz_df = pd.DataFrame(
            {
                "player_id": ["P1", "P2"],
                "season": [2024, 2024],
                "week": [3, 3],
                "rz_target_share_roll3": [0.42, 0.30],
            }
        )

        with patch(
            "player_feature_engineering.glob.glob", return_value=["fake_rz.parquet"]
        ), patch(
            "player_feature_engineering.pd.read_parquet", return_value=rz_df
        ):
            result = _join_red_zone_features(df, 2024)

        by_id = result.set_index("player_id")["rz_target_share_roll3"]
        # Graph value must win over the wrong pre-existing fallback value.
        assert by_id["P1"] == pytest.approx(0.42)
        # Graph value populates where the fallback had nothing.
        assert by_id["P2"] == pytest.approx(0.30)
        # No graph match -- the pre-existing fallback value must survive,
        # not get nulled out by the left join.
        assert by_id["P3"] == pytest.approx(0.11)

    def test_downstream_expected_td_uses_graph_value(self):
        """The joined graph value must be what feeds expected_td_* features,
        not the discarded unsorted fallback."""
        from player_feature_engineering import (
            _join_red_zone_features,
            compute_td_regression_features,
        )

        # Simulate the real pipeline order: fallback computed first (step 10),
        # then the graph join happens later (step 16).
        raw = pd.DataFrame(
            {
                "player_id": ["P1"] * 4,
                "season": [2024] * 4,
                "week": [1, 2, 3, 4],
                "rz_target_share": [0.10, 0.20, 0.30, 0.15],
                "position": ["WR"] * 4,
            }
        )
        df = compute_td_regression_features(raw)
        assert "rz_target_share_roll3" in df.columns

        rz_df = pd.DataFrame(
            {
                "player_id": ["P1"],
                "season": [2024],
                "week": [4],
                "rz_target_share_roll3": [0.90],
            }
        )
        with patch(
            "player_feature_engineering.glob.glob", return_value=["fake_rz.parquet"]
        ), patch(
            "player_feature_engineering.pd.read_parquet", return_value=rz_df
        ):
            df = _join_red_zone_features(df, 2024)

        # Week 4 must reflect the graph value (0.90), not the fallback's
        # shift(1).rolling(3) mean of weeks 1-3 (0.20).
        week4 = df[df["week"] == 4].iloc[0]
        assert week4["rz_target_share_roll3"] == pytest.approx(0.90)

        # And expected_td_pos_avg (POSITION_AVG_RZ_TD_RATE["WR"] = 0.12) must
        # be derived from that same graph value, not the discarded fallback.
        df = compute_td_regression_features(df)
        week4 = df[df["week"] == 4].iloc[0]
        assert week4["expected_td_pos_avg"] == pytest.approx(0.90 * 0.12, rel=1e-6)


class TestJoinDeterministicDedup:
    """Regression tests for unsorted drop_duplicates(keep='last') sites.

    Multiple _join_* helpers dedup a Silver join table down to one row per
    (player_id, season, week) with drop_duplicates(keep='last') and no
    prior sort, making the surviving row depend on incidental parquet row
    order. The fix sorts by the dedup key plus the best available tiebreaker
    before deduping.
    """

    def test_def_trailing_dedup_is_order_independent(self):
        """_join_def_trailing_features: same result regardless of input row order."""
        from player_feature_engineering import _join_def_trailing_features

        df = pd.DataFrame(
            {
                "player_id": ["P1"],
                "season": [2024],
                "week": [5],
            }
        )
        trail_a = pd.DataFrame(
            {
                "player_id": ["P1", "P1"],
                "season": [2024, 2024],
                "week": [5, 5],
                "wr_def_trail_yds_per_tgt": [7.5, 9.0],
            }
        )
        trail_b = trail_a.iloc[::-1].reset_index(drop=True)  # reversed row order

        def run(trail_df):
            with patch(
                "player_feature_engineering.glob.glob",
                return_value=["fake_trail.parquet"],
            ), patch(
                "player_feature_engineering.pd.read_parquet", return_value=trail_df
            ):
                return _join_def_trailing_features(df.copy(), 2024)

        result_a = run(trail_a)
        result_b = run(trail_b)
        # Same logical input in a different row order must yield the same
        # surviving value -- the whole point of sorting before dedup.
        assert (
            result_a["wr_def_trail_yds_per_tgt"].iloc[0]
            == result_b["wr_def_trail_yds_per_tgt"].iloc[0]
        )

    def test_route_participation_prefers_higher_snap_volume(self):
        """_join_route_participation: when a player-week has two rows (e.g. a
        mid-season team change), the row with more dropbacks_on_field --
        the player's real stint that week -- must survive the dedup, not
        whichever row happened to be written last."""
        from player_feature_engineering import _join_route_participation

        df = pd.DataFrame({"player_id": ["P1"], "season": [2024], "week": [8]})
        rp_df = pd.DataFrame(
            {
                "player_id": ["P1", "P1"],
                "season": [2024, 2024],
                "week": [8, 8],
                "recent_team": ["KC", "BUF"],
                "route_rate": [0.85, 0.05],
                # Deliberately put the high-volume (correct) row FIRST so
                # the old unsorted keep="last" would pick the wrong one.
                "dropbacks_on_field": [30, 2],
            }
        )
        with patch(
            "player_feature_engineering.glob.glob",
            return_value=["fake_rp.parquet"],
        ), patch(
            "player_feature_engineering.pd.read_parquet", return_value=rp_df
        ):
            result = _join_route_participation(df, 2024)

        assert result["dropbacks_on_field"].iloc[0] == 30
        assert result["route_rate"].iloc[0] == pytest.approx(0.85)

    def test_wr_advanced_matchup_prefers_higher_target_concentration(self):
        """_join_wr_matchup_features: when a player-week has multiple defteam
        rows, the row with the higher wr_matchup_target_concentration (the
        player's real, primary matchup that week) must survive."""
        from player_feature_engineering import _join_wr_matchup_features

        df = pd.DataFrame({"player_id": ["P1"], "season": [2024], "week": [8]})
        wr_adv_df = pd.DataFrame(
            {
                "player_id": ["P1", "P1"],
                "season": [2024, 2024],
                "week": [8, 8],
                # Deliberately put the correct (high-concentration) row FIRST
                # so the old unsorted keep="last" would pick the wrong one.
                "wr_matchup_target_concentration": [0.75, 0.10],
                "wr_matchup_air_yards_per_target": [9.0, 5.0],
            }
        )

        def fake_glob(pattern):
            if "graph_wr_advanced" in pattern:
                return ["fake_wr_adv.parquet"]
            return []

        with patch(
            "player_feature_engineering.glob.glob", side_effect=fake_glob
        ), patch(
            "player_feature_engineering.pd.read_parquet", return_value=wr_adv_df
        ):
            result = _join_wr_matchup_features(df, 2024)

        assert result["wr_matchup_target_concentration"].iloc[0] == pytest.approx(0.75)
        assert result["wr_matchup_air_yards_per_target"].iloc[0] == pytest.approx(9.0)


class TestJoinFtnFeaturesRoleMatch:
    """Regression test for the FTN dual-role averaging bug.

    _join_ftn_features() used to dedup the FTN Silver table with
    .groupby(avail).mean(), which for a dual-role player-week (one row as
    receiver, one row as passer) blended the two disjoint feature sets
    together. The fix matches each player-week to the FTN role consistent
    with their primary roster position instead of averaging roles.
    """

    def test_qb_gets_qb_role_value_not_averaged_with_receiver_role(self):
        from player_feature_engineering import _join_ftn_features

        df = pd.DataFrame(
            {
                "player_id": ["QB1"],
                "season": [2024],
                "week": [1],
                "position": ["QB"],
            }
        )
        # Dual-role FTN rows for the same player-week (e.g. a scramble/
        # trick-play catch produced a "receiver" row alongside the normal
        # "qb" row). ftn_blitz_rate_roll4 is a QB-only feature: 0.40 is the
        # real trailing value from the qb-role row; 0.10 is a leftover/
        # contaminated value on the receiver-role row that must NOT be
        # blended in for a QB player.
        ftn_df = pd.DataFrame(
            {
                "player_id": ["QB1", "QB1"],
                "season": [2024, 2024],
                "week": [1, 1],
                "position_type": ["receiver", "qb"],
                "ftn_blitz_rate_roll4": [0.10, 0.40],
            }
        )
        with patch(
            "player_feature_engineering.glob.glob",
            return_value=["fake_ftn.parquet"],
        ), patch(
            "player_feature_engineering.pd.read_parquet", return_value=ftn_df
        ):
            result = _join_ftn_features(df, 2024)

        # Must equal the qb-role value (0.40), not
        # mean(0.10, 0.40) == 0.25 -- the old meaningless composite.
        assert result["ftn_blitz_rate_roll4"].iloc[0] == pytest.approx(0.40)

    def test_wr_gets_receiver_role_value_not_averaged_with_qb_role(self):
        from player_feature_engineering import _join_ftn_features

        df = pd.DataFrame(
            {
                "player_id": ["WR1"],
                "season": [2024],
                "week": [1],
                "position": ["WR"],
            }
        )
        ftn_df = pd.DataFrame(
            {
                "player_id": ["WR1", "WR1"],
                "season": [2024, 2024],
                "week": [1, 1],
                "position_type": ["receiver", "qb"],
                "ftn_catchable_rate_roll4": [0.90, 0.20],
            }
        )
        with patch(
            "player_feature_engineering.glob.glob",
            return_value=["fake_ftn.parquet"],
        ), patch(
            "player_feature_engineering.pd.read_parquet", return_value=ftn_df
        ):
            result = _join_ftn_features(df, 2024)

        # Must equal the receiver-role value (0.90), not
        # mean(0.90, 0.20) == 0.55 -- the old meaningless composite.
        assert result["ftn_catchable_rate_roll4"].iloc[0] == pytest.approx(0.90)


class TestRedZoneDefenseColumn:
    """opp_def_rz_td_rate_allowed_roll3: served per opponent team-week to every
    player-week, sourced only from the defense team-week table, opt-in only."""

    COL = "opp_def_rz_td_rate_allowed_roll3"

    def _df(self):
        return pd.DataFrame(
            {
                "player_id": ["P1", "P_NO_RZ", "P3"],
                "season": [2024, 2024, 2024],
                "week": [3, 3, 3],
                "opponent_team": ["Y", "Y", "Q"],
            }
        )

    def _rz_cache(self):
        # Legacy cache: only P1 had a red-zone touch in week 3.
        return pd.DataFrame(
            {
                "player_id": ["P1"],
                "season": [2024],
                "week": [3],
                "rz_target_share_roll3": [0.4],
            }
        )

    def _def_cache(self):
        return pd.DataFrame(
            {
                "team": ["Y", "Y", "Y"],
                "season": [2024, 2024, 2024],
                "week": [1, 2, 3],
                "def_rz_trips": [2, 2, 1],
                "def_rz_tds": [1, 2, 0],
                "def_rz_td_rate_allowed": [0.5, 1.0, 0.0],
            }
        )

    def _run(self, files, frames, caplog=None):
        from player_feature_engineering import _join_red_zone_features

        def fake_glob(pattern):
            name = os.path.basename(pattern)
            return [f for f in files if f.startswith(name.split("*")[0])]

        with (
            patch("player_feature_engineering.glob.glob", side_effect=fake_glob),
            patch(
                "player_feature_engineering.pd.read_parquet",
                side_effect=lambda f, *a, **k: frames[f],
            ),
        ):
            return _join_red_zone_features(self._df(), 2024)

    def test_every_player_week_gets_lagged_opponent_value(self):
        files = ["graph_red_zone_1.parquet", "graph_rz_defense_1.parquet"]
        frames = dict(zip(files, [self._rz_cache(), self._def_cache()]))
        out = self._run(files, frames).set_index("player_id")
        # Weeks 1-2 only (week 3's 0.0 must not enter week 3's value).
        assert out.loc["P1", self.COL] == pytest.approx(0.75)
        assert out.loc["P_NO_RZ", self.COL] == pytest.approx(0.75)
        assert np.isnan(out.loc["P3", self.COL])  # no history for Q
        # Legacy column untouched by the new path.
        assert out.loc["P1", "rz_target_share_roll3"] == pytest.approx(0.4)
        assert np.isnan(out.loc["P_NO_RZ", "rz_target_share_roll3"])

    def test_player_row_value_in_rz_cache_is_ignored(self):
        rz = self._rz_cache().assign(**{self.COL: [0.123]})
        files = ["graph_red_zone_1.parquet", "graph_rz_defense_1.parquet"]
        frames = dict(zip(files, [rz, self._def_cache()]))
        out = self._run(files, frames).set_index("player_id")
        assert out.loc["P1", self.COL] == pytest.approx(0.75)

    def test_cache_without_defense_table_warns_and_stays_nan(self, caplog):
        files = ["graph_red_zone_1.parquet"]
        frames = {files[0]: self._rz_cache()}
        with caplog.at_level("WARNING", logger="player_feature_engineering"):
            out = self._run(files, frames)
        assert out[self.COL].isna().all()
        msgs = " ".join(r.getMessage() for r in caplog.records)
        assert self.COL in msgs
        assert "graph_red_zone_1.parquet" in msgs

    def test_default_selector_excludes_it_opt_in_includes_it(self):
        from player_feature_engineering import get_player_feature_columns

        df = pd.DataFrame(
            {
                "player_id": ["P1"],
                "season": [2024],
                "week": [3],
                "rz_target_share_roll3": [0.4],
                self.COL: [0.5],
            }
        )
        assert self.COL not in get_player_feature_columns(df)
        assert "rz_target_share_roll3" in get_player_feature_columns(df)
        assert self.COL in get_player_feature_columns(df, include_opt_in=[self.COL])

    def test_opt_in_all_nan_column_is_not_selected(self, caplog):
        from player_feature_engineering import get_player_feature_columns

        df = pd.DataFrame({"player_id": ["P1"], self.COL: [np.nan]})
        with caplog.at_level("WARNING", logger="player_feature_engineering"):
            cols = get_player_feature_columns(df, include_opt_in=[self.COL])
        assert self.COL not in cols
        assert self.COL in " ".join(r.getMessage() for r in caplog.records)
