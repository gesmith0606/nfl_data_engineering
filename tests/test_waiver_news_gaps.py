"""The report must point at what the local news cannot explain (week 15 2026)."""

from src import waiver_news_gaps as ng
from src import waiver_sanity as ws

MINE = [
    {"sid": "1", "name": "Bucky Irving", "pos": "RB", "team": "TB"},
    {"sid": "2", "name": "Drake London", "pos": "WR", "team": "ATL"},
    {"sid": "3", "name": "Cade Otton", "pos": "TE", "team": "TB"},
]
FAS = [
    {"name": "Sean Tucker", "pos": "RB", "team": "TB", "adds": 1_318_000},
    {"name": "Raheim Sanders", "pos": "RB", "team": "CLE", "adds": 1_409_000},
    {"name": "Tommy Tremble", "pos": "TE", "team": "CAR", "adds": 390_000},
    {"name": "Nobody Special", "pos": "WR", "team": "NYJ", "adds": 4_000},
]


def _count(articles):
    return lambda name: articles.get(name, 0)


def test_a_spike_behind_my_own_player_leads_the_block_and_names_him():
    gaps = ng.find_gaps(FAS, MINE, {"1", "2"}, _count({}))
    assert gaps[0].kind == ng.ADDS_BEHIND_MINE
    assert gaps[0].name == "Sean Tucker" and gaps[0].mates == ("Bucky Irving",)
    text = "\n".join(ng.render(gaps, 5))
    assert "same team and position as YOUR Bucky Irving" in text


def test_a_spike_behind_my_player_is_listed_even_when_articles_exist():
    gaps = ng.find_gaps(FAS, MINE, set(), _count({"Sean Tucker": 3}))
    assert [g.name for g in gaps if g.kind == ng.ADDS_BEHIND_MINE] == ["Sean Tucker"]


def test_an_explained_spike_elsewhere_is_not_a_gap():
    gaps = ng.find_gaps(FAS, MINE, set(), _count({"Raheim Sanders": 2}))
    names = [g.name for g in gaps if g.kind == ng.ADDS_NO_NEWS]
    assert names == ["Tommy Tremble"]


def test_small_add_counts_are_ignored():
    assert all(
        g.name != "Nobody Special" for g in ng.find_gaps(FAS, MINE, set(), _count({}))
    )


def test_silent_starters_are_one_line_and_benched_players_are_left_out():
    gaps = ng.find_gaps([], MINE, {"1", "2"}, _count({"Drake London": 1}))
    assert len(gaps) == 1 and gaps[0].kind == ng.STARTERS_NO_NEWS
    assert gaps[0].mates == ("Bucky Irving",)


def test_no_gaps_prints_nothing():
    assert ng.render([], 5) == []


_ROW = f"        {'Kendre Miller':24} {'RB':3}{'NO':4} BENCH+  BID $7 [unclaimed]\n"
_BASE = (
    "=== LEAGUE — me — 2026 week 15 waivers ===\n"
    "OURS = weekly Gold projections_half_ppr_20261215_203250.parquet (2h old)\n"
    "-- Roster mechanics --\n"
    "  active 17/18 (1 open — a claim needs a drop when 0) | IR 3/5 | taxi 3/3\n"
    "  IR accepts: IR\n"
    "-- RB free agents --\n" + _ROW
)


def test_gate_warns_on_a_spike_behind_my_player_and_on_a_thin_feed():
    report = (
        _BASE
        + "NEWS = Gold sentiment, 3 flags for week 15\n"
        + "\n".join(ng.render(ng.find_gaps(FAS, MINE, {"1"}, _count({})), 5))
    )
    found = {f.check: f.detail for f in ws.check_report(report)}
    assert {"add-spike", "news-thin"} <= set(found)
    assert "Sean Tucker" in found["add-spike"] and "Bucky Irving" in found["add-spike"]


def test_gate_is_quiet_on_a_normal_feed_with_no_spike():
    report = _BASE + "NEWS = Gold sentiment, 24 flags for week 7\n"
    checks = {f.check for f in ws.check_report(report)}
    assert not ({"add-spike", "news-thin", "news-source"} & checks)
