"""Open-spot accounting for ESPN/Yahoo rosters read from a file (week 15 2026)."""

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "waiver_wire", REPO / "scripts" / "waiver_wire.py"
)
ww = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ww)


def _open(lines):
    return int(re.search(r"\((\d+) open", "\n".join(lines)).group(1))


def test_ir_players_do_not_hold_a_roster_spot(tmp_path):
    f = tmp_path / "roster.txt"
    names = [f"Player {i}" for i in range(19)]
    f.write_text(
        "# read live\n# IR slot: Player 0, Player 1, Player 2\n"
        + "\n".join(names)
        + "\n"
    )
    lines = ww.file_roster_mechanics(f, 17, "yahoo")
    assert "active 16/17" in lines[0]
    assert _open(lines) == 1


def test_defenses_count_even_though_the_registry_cannot_resolve_them(tmp_path):
    f = tmp_path / "roster.txt"
    f.write_text(
        "\n".join([f"Player {i}" for i in range(14)] + ["Jets D/ST", "Panthers D/ST"])
        + "\n"
    )
    lines = ww.file_roster_mechanics(f, 16, "espn")
    assert _open(lines) == 0
    assert "no '# IR slot:' line" in lines[0]


def test_ir_line_says_unknown_rules_for_the_platform(tmp_path):
    f = tmp_path / "roster.txt"
    f.write_text("A\n")
    assert "unknown on espn" in ww.file_roster_mechanics(f, 16, "espn")[1]
