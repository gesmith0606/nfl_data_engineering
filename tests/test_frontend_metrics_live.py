"""Tests for the live2026 block built from the season scorecard CSV."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import pytest

from generate_frontend_metrics import build_live_section, format_weeks

HEADER = "week,position,n_matched,mae_ours,mae_sleeper,mae_t3,gap,rho_ours,rho_sleeper,band_coverage\n"
ROWS = [
    "1,QB,10,6.0,5.0,7.0,1.0,0.1,0.2,0.5",
    "2,QB,10,6.0,5.0,7.0,1.0,0.1,0.2,0.5",
    "4,QB,10,6.0,5.0,7.0,1.0,0.1,0.2,0.5",  # week 3 has no board
    "ALL,QB,30,6.0,5.0,7.0,1.0,0.1,0.2,0.5",
    "ALL,RB,40,5.0,5.5,6.0,-0.5,0.4,0.3,0.6",
    "ALL,WR,50,5.0,5.0,6.0,0.0,0.3,0.3,0.4",
    "ALL,TE,20,4.0,3.5,5.0,0.5,0.2,0.1,0.3",
    "ALL,ALL,140,5.1,4.9,6.1,0.2,0.3,0.25,0.45",
]


@pytest.fixture
def csv_path(tmp_path):
    p = tmp_path / "scorecard.csv"
    p.write_text(HEADER + "\n".join(ROWS) + "\n")
    return p


def test_frontend_metrics_format_weeks_collapses_runs():
    assert format_weeks([1, 2, 3, 4, 5, 6, 7, 9]) == "1–7, 9"
    assert format_weeks([9, 1]) == "1, 9"
    assert format_weeks([3]) == "3"


def test_frontend_metrics_live_values_and_weeks(csv_path):
    live = build_live_section(csv_path, ats={"value": 1}, updated="2026-11-16")
    assert live["weeks_covered"] == [1, 2, 4]
    assert live["weeks"] == "1–2, 4"
    assert [p["position"] for p in live["positions"]] == ["QB", "RB", "WR", "TE"]
    assert live["overall"]["n"] == 140
    # flat keys for existing consumers mirror the overall row
    assert live["ourMae"] == 5.1 and live["gap"] == 0.2 and live["trailing3Mae"] == 6.1
    rb = live["positions"][1]
    assert rb["gap"] == -0.5 and rb["rhoSleeper"] == 0.3 and rb["bandCoverage"] == 0.6
    assert live["updated"] == "2026-11-16"
    assert live["ats"] == {"value": 1}
    assert live["generated_from"]["path"] == str(csv_path)


def test_frontend_metrics_missing_pooled_row_raises(tmp_path):
    p = tmp_path / "s.csv"
    p.write_text(HEADER + ROWS[0] + "\n")
    with pytest.raises(ValueError):
        build_live_section(p)


def _weeks_file(csv_path, body):
    (csv_path.parent / "scorecard_weeks.csv").write_text("week,status,reason\n" + body)


def test_frontend_metrics_coverage_names_missing_weeks_with_reasons(csv_path):
    _weeks_file(
        csv_path,
        "1,graded,\n2,graded,\n3,no_board,no board file\n4,graded,\n"
        "5,awaiting_results,no results yet\n",
    )
    cov = build_live_section(csv_path)["coverage"]
    assert cov["latestGradedWeek"] == 4
    assert cov["gradedWeeks"] == [1, 2, 4]
    assert cov["throughWeek"] == 5
    assert cov["playerWeeks"] == 140
    assert cov["notGraded"] == [
        {"week": 3, "status": "no_board", "reason": "no board file"},
        {"week": 5, "status": "awaiting_results", "reason": "no results yet"},
    ]
    assert cov["statusSource"].endswith("scorecard_weeks.csv")


def test_frontend_metrics_coverage_all_weeks_graded(tmp_path):
    p = tmp_path / "scorecard.csv"
    p.write_text(HEADER + "\n".join(ROWS[:2] + ROWS[3:]) + "\n")  # weeks 1, 2 only
    _weeks_file(p, "1,graded,\n2,graded,\n")
    cov = build_live_section(p)["coverage"]
    assert cov["gradedWeeks"] == [1, 2] and cov["notGraded"] == []
    assert cov["latestGradedWeek"] == 2 and cov["throughWeek"] == 2


def test_frontend_metrics_coverage_without_status_file_is_unknown(csv_path):
    cov = build_live_section(csv_path)["coverage"]
    assert cov["notGraded"] == [{"week": 3, "status": "unknown", "reason": "unknown"}]
    assert cov["throughWeek"] == 4 and cov["statusSource"] is None


@pytest.mark.parametrize("body", ["", None])
def test_frontend_metrics_coverage_empty_status_file_falls_back(csv_path, body):
    if body is None:
        (csv_path.parent / "scorecard_weeks.csv").write_text("")  # 0-byte file
    else:
        _weeks_file(csv_path, body)  # header only
    cov = build_live_section(csv_path)["coverage"]
    assert cov["notGraded"] == [{"week": 3, "status": "unknown", "reason": "unknown"}]
    assert cov["throughWeek"] == 4


def test_frontend_metrics_empty_scorecard_raises(tmp_path):
    p = tmp_path / "scorecard.csv"
    p.write_text("")
    with pytest.raises(Exception):
        build_live_section(p)


def test_custom_scorecard_name_is_not_read_as_its_own_status_file(tmp_path):
    p = tmp_path / "results.csv"
    p.write_text(HEADER + "\n".join(ROWS) + "\n")
    cov = build_live_section(p)["coverage"]  # used to raise: no week/status columns
    assert cov["statusSource"] is None
    assert cov["notGraded"] == [{"week": 3, "status": "unknown", "reason": "unknown"}]
    (tmp_path / "results_weeks.csv").write_text("week,status,reason\n3,no_board,none\n")
    assert build_live_section(p)["coverage"]["statusSource"].endswith(
        "results_weeks.csv"
    )
