"""Tests for src/waiver_claims.py, src/waiver_sites.py glue and the two claim CLIs.

Fixtures in tests/fixtures/waiver_claims/ were recorded from the live leagues on
2026-10-09 with the same in-page snippets the tools run (read-only; nothing was
submitted). No test touches the network.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src import config
from src import waiver_claims as wc
from src import waiver_sites as ws

FIX = Path(__file__).parent / "fixtures" / "waiver_claims"
REPO = Path(__file__).resolve().parent.parent
LEAGUES = ("mantis", "la_liga", "feetball")


def _fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _script(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _claims(tmp_path, text):
    path = tmp_path / "claims.yaml"
    path.write_text(text, encoding="utf-8")
    return path


ESPN = _fixture("espn_state.json")
YAHOO = _fixture("yahoo_state.json")


def _espn_index():
    return wc.index_players(wc.espn_players(ESPN["pool"], ESPN["rosters"], 1))


def _claim(add, drop=None, bid=0, priority=1, league="la_liga"):
    return wc.Claim(league, add, drop, bid, priority)


# ---------------------------------------------------------------------------
# Claims file
# ---------------------------------------------------------------------------


def test_load_claims_mapping_form_defaults_priority_per_league(tmp_path):
    path = _claims(
        tmp_path,
        "claims:\n"
        "  - {league: la_liga, add: Jaguars D/ST, drop: Commanders D/ST, bid: 1}\n"
        "  - {league: feetball, add: Bo Nix, drop: Cairo Santos, bid: 3}\n"
        "  - {league: la_liga, add: Jake Ferguson, bid: 4}\n",
    )
    claims = wc.load_claims(path, LEAGUES)
    assert [(c.league, c.priority) for c in claims] == [
        ("la_liga", 1),
        ("feetball", 1),
        ("la_liga", 2),
    ]
    assert claims[2].drop is None


def test_load_claims_list_form_and_explicit_priority(tmp_path):
    path = _claims(
        tmp_path, "- {league: mantis, add: Braelon Allen, bid: 55, priority: 3}\n"
    )
    assert wc.load_claims(path, LEAGUES) == [
        wc.Claim("mantis", "Braelon Allen", None, 55, 3)
    ]


@pytest.mark.parametrize(
    "text, msg",
    [
        ("- {league: la_liga, add: X}\n", "'bid' is required"),
        ("- {league: not_a_league, add: X, bid: 1}\n", "unknown league"),
        ("- {league: la_liga, add: X, bid: true}\n", "whole number"),
        ("- {league: la_liga, add: X, bid: 2.5}\n", "whole number"),
        ("- {league: la_liga, add: X, bid: 1, pri: 2}\n", "unknown keys"),
        ("- {league: la_liga, bid: 1}\n", "'add' is required"),
        ("[]\n", "non-empty list"),
    ],
)
def test_load_claims_rejects_bad_files(tmp_path, text, msg):
    with pytest.raises(wc.ClaimsFileError, match=msg):
        wc.load_claims(_claims(tmp_path, text), LEAGUES)


def test_keepers_file_marks_only_our_keepers():
    keep = wc.load_keepers(REPO / "data" / "draft" / "feetball_2026_keepers.txt")
    assert {"luther burden", "colston loveland"} <= keep
    assert "chase brown" not in keep  # a rival's keeper


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["Jaguars D/ST", "Jaguars", "Jaguars DEF", "jaguars d/st"]
)
def test_player_key_matches_defenses_across_sites(name):
    assert wc.player_key(name) == "jaguars"


TWINS = wc.index_players(
    [
        wc.Player("Mike Williams", "1", wc.ROSTERED, "Team A"),
        wc.Player("Mike Williams", "2", wc.WAIVERS),
    ]
)


def test_resolve_never_guesses_between_same_name_players():
    # The rostered twin may be the one George meant: claiming the waiver twin
    # instead cannot be undone, so the claim needs a pinned id.
    _, problem = wc.resolve("Mike Williams", TWINS)
    assert "matches several players" in problem and "id 1" in problem


def test_resolve_with_pinned_id_and_unknown_id():
    player, problem = wc.resolve("Mike Williams", TWINS, "2")
    assert (player.pid, player.status, problem) == ("2", wc.WAIVERS, None)
    _, problem = wc.resolve("Mike Williams", TWINS, "9")
    assert "no 'Mike Williams' with id 9" in problem


def test_resolve_requires_a_site_id():
    index = wc.index_players([wc.Player("Ghost", "", wc.WAIVERS)])
    assert "no site id" in wc.resolve("Ghost", index)[1]


def test_load_claims_reads_pinned_ids(tmp_path):
    path = _claims(
        tmp_path,
        "- {league: la_liga, add: Mike Williams, add_id: 2,\n"
        "   drop: X, drop_id: '7', bid: 1}\n",
    )
    [c] = wc.load_claims(path, LEAGUES)
    assert (c.add_id, c.drop_id) == ("2", "7")


@pytest.mark.parametrize(
    "name, query",
    [
        ("Jaguars D/ST", "Jaguars"),
        ("Jets DEF", "Jets"),
        ("Luther Burden III", "Luther Burden III"),
    ],
)
def test_search_name_strips_defense_suffixes(name, query):
    assert wc.search_name(name) == query


# ---------------------------------------------------------------------------
# ESPN
# ---------------------------------------------------------------------------


def test_espn_claim_records_dedupe_and_join_outcomes():
    records = wc.espn_claim_records(ESPN["transactions"], 1, ESPN["names"])
    # 10 rows (period 5 + the period-6 repeat, other teams' outcomes) -> our 2 claims
    assert [(r.add, r.drop, r.status) for r in records] == [
        ("Jaguars D/ST", "Bears D/ST", "FAILED_INVALIDPLAYERSOURCE"),
        ("Commanders D/ST", "Bears D/ST", "EXECUTED"),
    ]


def test_espn_claim_is_pending_until_a_process_or_cancel_record_points_back():
    claims = [t for t in ESPN["transactions"] if t["executionType"] == "EXECUTE"]
    cancel = dict(
        claims[0],
        id="c1",
        executionType="CANCEL",
        status="CANCELED",
        relatedTransactionId="bef17292",
    )
    records = wc.espn_claim_records(claims + [cancel], 1, ESPN["names"])
    assert [r.status for r in records] == ["CANCELED", "PENDING"]


def test_espn_name_falls_back_to_team_abbr_for_defenses():
    assert wc.espn_name(-16030, {}) == "JAX D/ST"
    assert wc.espn_name(123, {}) == "espn:123"


def test_espn_claim_body_waiver_and_free_agent():
    body = wc.espn_claim_body(1, 5, "4242355", "-16003", 4)
    assert body["type"] == "WAIVER" and body["executionType"] == "EXECUTE"
    assert (
        body["bidAmount"] == 4 and body["scoringPeriodId"] == 5 and body["teamId"] == 1
    )
    assert [
        (i["type"], i["playerId"], i["fromTeamId"], i["toTeamId"])
        for i in body["items"]
    ] == [
        ("ADD", 4242355, 0, 1),
        ("DROP", -16003, 1, 0),
    ]
    assert "memberId" not in body  # added inside the browser only
    fa = wc.espn_claim_body(1, 5, "3917315", None, 9, free_agent=True)
    assert (fa["type"], fa["bidAmount"], len(fa["items"])) == ("FREEAGENT", 0, 1)


def test_check_league_espn_accepts_a_valid_waiver_claim():
    [c] = wc.check_league(
        [_claim("Jake Ferguson", "Keenan Allen", bid=4)], _espn_index(), 80
    )
    assert (
        c.ok and c.kind == "WAIVER" and (c.add.pid, c.drop.pid) == ("4242355", "15818")
    )


@pytest.mark.parametrize(
    "claim, problem",
    [
        (
            _claim("Saquon Barkley", "Keenan Allen"),
            "not available (rostered: Love, Hurts)",
        ),
        (_claim("Braelon Allen", "Keenan Allen"), "not available (mine)"),
        (_claim("Nobody Atall", "Keenan Allen"), "not found"),
        (
            _claim("Jake Ferguson", "Chase Brown"),
            "not on our roster (rostered: Love, Hurts)",
        ),
        (
            _claim("Jake Ferguson", "Keenan Allen", bid=81),
            "exceeds the FAAB left ($80)",
        ),
        (_claim("Jake Ferguson", "Keenan Allen", bid=-1), "below the league minimum"),
    ],
)
def test_check_league_espn_blocks(claim, problem):
    [c] = wc.check_league([claim], _espn_index(), 80)
    assert not c.ok and any(problem in p for p in c.problems), c.problems


def test_check_league_free_agent_needs_explicit_opt_in():
    claim = [_claim("Kyler Murray", "Keenan Allen", bid=3)]
    [c] = wc.check_league(claim, _espn_index(), 80)
    assert not c.ok and "--allow-free-agent" in c.problems[0]
    [c] = wc.check_league(claim, _espn_index(), 80, allow_free_agent=True)
    assert c.ok and c.kind == "FREE AGENT"
    assert "IMMEDIATELY" in c.warnings[0] and "$3 bid is ignored" in c.warnings[0]


def test_check_league_blocks_a_claim_already_pending_on_the_site():
    pending = [wc.ClaimRecord("la_liga", "Jake Ferguson", "Keenan Allen", 4, "PENDING")]
    claim = [_claim("Jake Ferguson", "Mike Evans", bid=5)]
    [c] = wc.check_league(claim, _espn_index(), 80, pending=pending)
    assert any("already pending" in p for p in c.problems)
    done = [dataclasses.replace(pending[0], status="FAILED_INVALIDPLAYERSOURCE")]
    assert wc.check_league(claim, _espn_index(), 80, pending=done)[0].ok


def test_check_league_warns_shared_drop_and_unknown_budget():
    claims = [
        _claim("Jake Ferguson", "Mike Evans", priority=1),
        _claim("Makai Lemon", "Mike Evans", priority=2),
    ]
    first, second = wc.check_league(claims, _espn_index(), None)
    assert first.ok and second.ok
    assert any("share the drop Mike Evans" in w for w in first.warnings)
    assert any("FAAB left unknown" in w for w in first.warnings)


def test_check_league_batch_rules():
    claims = [
        _claim("Jake Ferguson", "Keenan Allen", bid=50, priority=1),
        _claim("Jake Ferguson", "Mike Evans", bid=10, priority=2),
        _claim("Makai Lemon", "Mike Evans", bid=30, priority=2),
    ]
    checked = wc.check_league(claims, _espn_index(), 80)
    assert checked[0].ok
    assert any("claimed twice" in p for p in checked[1].problems)
    assert any("priority 2 is used twice" in p for p in checked[2].problems)
    assert any("bids total $90 > FAAB left $80" in w for w in checked[2].warnings)


def test_check_league_alternative_claims_may_share_a_drop():
    claims = [
        _claim("Jaguars D/ST", "Commanders D/ST", priority=1),
        _claim("Eagles D/ST", "Commanders D/ST", priority=2),
    ]
    index = wc.index_players(
        wc.espn_players(
            ESPN["pool"] + [[-16030, "Jaguars D/ST", "WAIVERS"]], ESPN["rosters"], 1
        )
    )
    checked = wc.check_league(claims, index, 80, allow_free_agent=True)
    assert all(c.ok for c in checked)
    assert "share the drop Commanders D/ST" in " ".join(checked[0].warnings)


# ---------------------------------------------------------------------------
# Yahoo
# ---------------------------------------------------------------------------


def _yahoo_index():
    return wc.index_players(wc.yahoo_players(YAHOO["search"]))


def test_yahoo_players_read_roster_status():
    status = {p.name: (p.status, p.owner) for p in wc.yahoo_players(YAHOO["search"])}
    assert status["Bo Nix"] == (wc.WAIVERS, "")
    assert status["Jordan Love"] == (wc.FREE_AGENT, "")
    assert status["Cairo Santos"] == (wc.MINE, "")
    assert status["Saquon Barkley"] == (wc.ROSTERED, "Josh Jacobs Gently Jabs")


def test_yahoo_keeper_is_never_a_drop():
    keep = wc.load_keepers(REPO / "data" / "draft" / "feetball_2026_keepers.txt")
    [c] = wc.check_league(
        [_claim("Bo Nix", "Luther Burden III", 3, league="feetball")],
        _yahoo_index(),
        82,
        keep,
    )
    assert any("KEEPER" in p for p in c.problems)


def test_yahoo_form_accepts_waiver_claim_form():
    [c] = wc.check_league(
        [_claim("Bo Nix", "Cairo Santos", 3, league="feetball")], _yahoo_index(), 82
    )
    assert c.ok
    assert (
        wc.yahoo_form_problems(
            _fixture("yahoo_form_waiver.json"), c.add, c.drop, "/f1/658684/10"
        )
        == []
    )


def test_yahoo_form_refuses_immediate_add_for_a_waiver_player():
    [c] = wc.check_league(
        [_claim("Bo Nix", "Cairo Santos", 3, league="feetball")], _yahoo_index(), 82
    )
    problems = wc.yahoo_form_problems(
        _fixture("yahoo_form_free_agent.json"), c.add, c.drop, "/f1/658684/10"
    )
    assert problems and "would not file a waiver claim" in problems[0]


def test_yahoo_form_needs_the_drop_among_its_options_and_a_drop_when_full():
    form = _fixture("yahoo_form_waiver.json")
    add = wc.Player("Bo Nix", "40875", wc.WAIVERS)
    assert (
        "not a drop option"
        in wc.yahoo_form_problems(
            form, add, wc.Player("X", "999", wc.MINE), "/f1/658684/10"
        )[0]
    )
    assert (
        "a drop is required"
        in wc.yahoo_form_problems(form, add, None, "/f1/658684/10")[0]
    )
    assert (
        "unavailable"
        in wc.yahoo_form_problems(
            {"found": False, "error": "x"}, add, None, "/f1/658684/10"
        )[0]
    )
    wrong_name = wc.Player("Somebody Else", "28227", wc.MINE)
    assert (
        "is 'Cairo Santos'"
        in wc.yahoo_form_problems(form, add, wrong_name, "/f1/658684/10")[0]
    )
    other_team = wc.yahoo_form_problems(form, add, None, "/f1/658684/3")
    assert any("not /f1/658684/3" in p for p in other_team)


def test_yahoo_claim_records_trade_and_best_effort_claim():
    items = YAHOO["pending"] + [
        {
            "path": "/f1/658684/10/x",
            "text": "Waiver claim: Add Bo Nix Drop Cairo Santos $3 Edit",
        }
    ]
    trade, claim = wc.yahoo_claim_records(items)
    assert trade.status == "TRADE" and "Crazy Eddie" in trade.note
    assert (claim.status, claim.add, claim.drop, claim.bid) == (
        "PENDING",
        "Bo Nix",
        "Cairo Santos",
        3,
    )
    assert wc.is_pending_for(claim, "Bo Nix")
    raw = wc.ClaimRecord(
        "feetball", "", "", None, "PENDING", note="Pending claim for Bo Nix (W)"
    )
    assert wc.is_pending_for(raw, "Bo Nix") and not wc.is_pending_for(
        raw, "Jordan Love"
    )


# ---------------------------------------------------------------------------
# Sleeper
# ---------------------------------------------------------------------------

REGISTRY = {
    "11630": {
        "full_name": "Roman Wilson",
        "position": "WR",
        "team": "PIT",
        "active": True,
    },
    "4039": {
        "full_name": "Cooper Kupp",
        "position": "WR",
        "team": "SEA",
        "active": True,
    },
    "4993": {
        "full_name": "Mike Gesicki",
        "position": "TE",
        "team": "CIN",
        "active": True,
    },
    "9999": {
        "full_name": "Braelon Allen",
        "position": "RB",
        "team": "NYJ",
        "active": True,
    },
    "1": {"full_name": "Old Namesake", "position": "RB", "team": None, "active": False},
    "2": {"full_name": "Kicker Guy", "position": "OL", "team": "NYJ", "active": True},
}
ROSTERS = [
    {"roster_id": 6, "players": ["4039"]},
    {"roster_id": 7, "players": ["11630"]},
]


def test_sleeper_players_statuses():
    players = {
        p.name: p for p in wc.sleeper_players(REGISTRY, ROSTERS, {7: "Jiddler"}, 6)
    }
    assert players["Cooper Kupp"].status == wc.MINE
    assert (players["Roman Wilson"].status, players["Roman Wilson"].owner) == (
        wc.ROSTERED,
        "Jiddler",
    )
    assert players["Braelon Allen"].status == wc.AVAILABLE
    assert "Old Namesake" not in players and "Kicker Guy" not in players
    [c] = wc.check_league(
        [_claim("Braelon Allen", "Cooper Kupp", 55, league="mantis")],
        wc.index_players(players.values()),
        398,
    )
    assert c.ok and c.kind == "WAIVER/FA"


def test_sleeper_claim_records_from_recorded_leg():
    txns = {5: _fixture("sleeper_transactions_leg5.json")}
    [r] = wc.sleeper_claim_records(txns, 7, REGISTRY)
    assert (r.add, r.drop, r.bid, r.status) == (
        "Roman Wilson",
        "Cooper Kupp",
        150,
        "COMPLETE",
    )
    failed, won = wc.sleeper_claim_records(txns, 9, REGISTRY)
    assert {failed.status, won.status} == {"FAILED", "COMPLETE"}
    assert wc.sleeper_claim_records(txns, 6, REGISTRY) == []


# ---------------------------------------------------------------------------
# Rendering + site glue
# ---------------------------------------------------------------------------


def test_render_checked_lists_problems_and_warnings():
    checked = wc.check_league(
        [
            _claim("Saquon Barkley", "Keenan Allen", priority=1),
            _claim("Kyler Murray", "Mike Evans", priority=2),
        ],
        _espn_index(),
        80,
        allow_free_agent=True,
    )
    text = wc.render_checked(checked)
    assert "BLOCKED" in text and "OK" in text
    assert "x la_liga #1:" in text and "! la_liga #2:" in text


class _FakePage:
    def __init__(self, value):
        self.value, self.calls = value, []

    def evaluate(self, expression, await_promise=False, timeout=15.0):
        self.calls.append(expression)
        return self.value


def test_run_js_substitutes_args_and_parses_json():
    page = _FakePage(json.dumps({"ok": True}))
    assert ws.run_js(page, "(async (A) => A)(__ARGS__)", {"lid": "1"}) == {"ok": True}
    assert page.calls == ['(async (A) => A)({"lid": "1"})']


def test_snippets_take_exactly_one_argument_and_form_reader_stops_before_posting():
    for js in (
        ws.ESPN_STATE_JS,
        ws.ESPN_SUBMIT_JS,
        ws.YAHOO_STATE_JS,
        ws.YAHOO_FORM_JS,
    ):
        assert js.count("__ARGS__") == 1
    form = ws.YAHOO_FORM_JS
    assert form.index("if (!A.submit) return") < form.index("method: 'POST'")
    assert "crumb" not in ws.YAHOO_STATE_JS and "memberId" not in ws.ESPN_STATE_JS


# ---------------------------------------------------------------------------
# CLIs (site I/O monkeypatched)
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_sites(monkeypatch, tmp_path):
    calls = {"espn_submit": [], "yahoo_submit": [], "read": []}
    monkeypatch.setattr(ws, "site_page", lambda platform, *a, **k: _FakePage(platform))
    monkeypatch.setattr(ws, "espn_state", lambda *a, **k: ESPN)
    monkeypatch.setattr(ws, "yahoo_state", lambda *a, **k: YAHOO)

    def yahoo_form(page, lid, team, apid, dpid, bid, submit=False, expect_claim=True):
        if submit:
            calls["yahoo_submit"].append((team, apid, dpid, bid, expect_claim))
            return {
                **_fixture("yahoo_form_waiver.json"),
                "posted": {
                    "status": 200,
                    "path": "/f1/658684/10",
                    "messages": [],
                    "form_again": False,
                },
            }
        return _fixture("yahoo_form_waiver.json")

    def espn_submit(page, season, lid, body, expect="WAIVERS"):
        calls["espn_submit"].append(body)
        return {"status": 200, "transaction": {"id": "new", "status": "PENDING"}}

    def read_claims(league, preset, season, browser=None, registry=None):
        calls["read"].append(league)
        records = [
            wc.ClaimRecord(league, "Jake Ferguson", "Keenan Allen", 4, "PENDING")
        ]
        if league == "feetball":
            records = [
                wc.ClaimRecord(
                    league,
                    "",
                    "",
                    None,
                    "PENDING",
                    note="Add Bo Nix Drop Cairo Santos $3",
                )
            ]
        return "summary", records

    monkeypatch.setattr(ws, "yahoo_form", yahoo_form)
    monkeypatch.setattr(ws, "espn_submit", espn_submit)
    monkeypatch.setattr(ws, "read_claims", read_claims)
    sub = _script("submit_claims")
    monkeypatch.setattr(sub, "READ_BACK_WAIT_S", (0,))
    monkeypatch.setattr(sub, "LEDGER", tmp_path / "ledger" / "claims_ledger.jsonl")
    return sub, calls


VALID = (
    "claims:\n"
    "  - {league: la_liga, add: Jake Ferguson, drop: Keenan Allen, bid: 4}\n"
    "  - {league: feetball, add: Bo Nix, drop: Cairo Santos, bid: 3}\n"
)


def test_submit_claims_dry_run_submits_nothing(fake_sites, tmp_path, capsys):
    sub, calls = fake_sites
    assert sub.main(["--claims", str(_claims(tmp_path, VALID))]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "--submit" in out
    assert calls["espn_submit"] == [] and calls["yahoo_submit"] == []


def test_submit_claims_blocked_file_submits_nothing_even_with_flag(
    fake_sites, tmp_path, capsys
):
    sub, calls = fake_sites
    text = (
        VALID
        + "  - {league: feetball, add: Jordan Love, drop: Luther Burden III, bid: 0}\n"
    )
    assert sub.main(["--claims", str(_claims(tmp_path, text)), "--submit"]) == 1
    out = capsys.readouterr().out
    assert "KEEPER" in out and "BLOCKED" in out
    assert calls["espn_submit"] == [] and calls["yahoo_submit"] == []


def test_submit_claims_submit_files_and_reads_back(fake_sites, tmp_path, capsys):
    sub, calls = fake_sites
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 0
    [body] = calls["espn_submit"]
    assert (body["type"], body["bidAmount"], body["scoringPeriodId"]) == (
        "WAIVER",
        4,
        5,
    )
    assert calls["yahoo_submit"] == [(10, "40875", "28227", 3, True)]
    out = capsys.readouterr().out
    assert out.count("CONFIRMED") == 2 and "NOT FOUND" not in out
    assert set(calls["read"]) == {"la_liga", "feetball"}


def test_submit_claims_stops_without_retry_on_unclear_outcome(
    fake_sites, monkeypatch, tmp_path, capsys
):
    sub, calls = fake_sites

    def boom(*a, **k):
        raise TimeoutError("websocket timed out")

    monkeypatch.setattr(ws, "espn_submit", boom)
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 2
    out = capsys.readouterr().out
    assert "outcome UNKNOWN" in out and "not retrying" in out
    assert calls["yahoo_submit"] == []  # nothing after the unclear claim


def test_submit_claims_never_submits_mantis(fake_sites, monkeypatch, tmp_path, capsys):
    sub, calls = fake_sites
    monkeypatch.setattr(
        ws,
        "sleeper_state",
        lambda *a, **k: {
            "rosters": ROSTERS,
            "owners": {7: "Jiddler"},
            "my_roster_id": 6,
            "faab_left": 398,
        },
    )
    import src.sleeper_player_map as spm

    monkeypatch.setattr(spm, "load_sleeper_players", lambda **k: REGISTRY)
    text = "- {league: mantis, add: Braelon Allen, drop: Cooper Kupp, bid: 55}\n"
    assert sub.main(["--claims", str(_claims(tmp_path, text)), "--submit"]) == 0
    out = capsys.readouterr().out
    assert (
        "enter in the Sleeper app" in out
        and "claim Braelon Allen for $55, drop Cooper Kupp" in out
    )
    assert "No ESPN/Yahoo claims to submit" in out
    assert calls["espn_submit"] == [] and calls["yahoo_submit"] == []


def test_check_pending_claims_prints_each_league(fake_sites, monkeypatch, capsys):
    chk = _script("check_pending_claims")
    assert chk.main(["--league", "all"]) == 0
    out = capsys.readouterr().out
    assert "== mantis" in out and "== la_liga" in out and "== feetball" in out

    def unreachable(*a, **k):
        raise LookupError("Chrome DevTools not reachable")

    monkeypatch.setattr(ws, "read_claims", unreachable)
    assert chk.main(["--league", "la_liga"]) == 1
    assert "UNAVAILABLE: Chrome DevTools not reachable" in capsys.readouterr().out


def test_browser_launches_lazily_and_explains_a_held_profile(monkeypatch, tmp_path):
    from src import fantasy_browser as fb

    class _Chromium:
        def launch_persistent_context(self, *a, **k):
            raise RuntimeError("ProcessSingleton: profile in use")

    class _PW:
        chromium = _Chromium()
        stopped = False

        def stop(self):
            _PW.stopped = True

    class _Sync:
        def start(self):
            return _PW()

    import playwright.sync_api as pw_api

    monkeypatch.setattr(pw_api, "sync_playwright", lambda: _Sync())
    with fb.FantasyBrowser(tmp_path / "profile") as browser:
        assert browser.context is None  # nothing launched until a page is needed
        with pytest.raises(LookupError, match="still holding it open"):
            browser.page("espn", "1493260", 1)
    assert _PW.stopped


def test_scripts_take_profile_and_headed_flags(tmp_path):
    import argparse

    from src import fantasy_browser as fb

    ap = argparse.ArgumentParser()
    fb.add_browser_args(ap)
    args = ap.parse_args(["--profile", str(tmp_path), "--headed"])
    browser = fb.open_browser(args)
    assert browser.profile == tmp_path and browser.headless is False


# ---------------------------------------------------------------------------
# Review fixes: re-runs, unclear outcomes, keepers, read-back exit code
# ---------------------------------------------------------------------------


def test_keepers_file_missing_blocks_the_league(
    fake_sites, monkeypatch, tmp_path, capsys
):
    sub, calls = fake_sites
    from src import config

    preset = dict(config.LEAGUE_PRESETS["feetball"], keepers_file="data/draft/nope.txt")
    monkeypatch.setitem(config.LEAGUE_PRESETS, "feetball", preset)
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 1
    out = capsys.readouterr().out
    assert "keepers file data/draft/nope.txt is missing" in out
    assert calls["espn_submit"] == [] and calls["yahoo_submit"] == []


def test_unreadable_league_blocks_submit(fake_sites, monkeypatch, tmp_path, capsys):
    sub, calls = fake_sites

    def down(*a, **k):
        raise LookupError("no Chrome DevTools endpoint")

    monkeypatch.setattr(ws, "yahoo_state", down)
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 1
    assert (
        "feetball: could not check - no Chrome DevTools endpoint"
        in capsys.readouterr().out
    )
    assert calls["espn_submit"] == []


def test_rerun_after_success_is_blocked_by_the_pending_claim(
    fake_sites, monkeypatch, tmp_path, capsys
):
    sub, calls = fake_sites
    pending = {
        "id": "new1",
        "type": "WAIVER",
        "status": "PENDING",
        "executionType": "EXECUTE",
        "teamId": 1,
        "bidAmount": 4,
        "relatedTransactionId": None,
        "proposedDate": 1,
        "scoringPeriodId": 5,
        "items": [{"type": "ADD", "playerId": 4242355}],
    }
    monkeypatch.setattr(
        ws,
        "espn_state",
        lambda *a, **k: {**ESPN, "transactions": ESPN["transactions"] + [pending]},
    )
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 1
    assert "already pending" in capsys.readouterr().out
    assert calls["espn_submit"] == [] and calls["yahoo_submit"] == []


def test_espn_5xx_stops_the_run_and_lists_what_was_not_attempted(
    fake_sites, monkeypatch, tmp_path, capsys
):
    sub, calls = fake_sites
    monkeypatch.setattr(ws, "espn_submit", lambda *a, **k: {"status": 503})
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 2
    out = capsys.readouterr().out
    assert "outcome UNKNOWN" in out and "NOT ATTEMPTED: feetball #1 Bo Nix" in out
    assert calls["yahoo_submit"] == []


def test_espn_refusal_is_failed_and_the_run_continues(
    fake_sites, monkeypatch, tmp_path, capsys
):
    sub, calls = fake_sites
    monkeypatch.setattr(
        ws,
        "espn_submit",
        lambda *a, **k: {
            "status": 0,
            "errors": [
                ["not submitted", "the logged-in ESPN account does not own team 1"]
            ],
        },
    )
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 2
    out = capsys.readouterr().out
    assert "FAILED la_liga #1 Jake Ferguson: HTTP 0 not submitted" in out
    assert len(calls["yahoo_submit"]) == 1


@pytest.mark.parametrize(
    "posted, verdict",
    [
        (
            {
                "status": 200,
                "path": "/f1/658684/10",
                "messages": [],
                "form_again": True,
            },
            "UNKNOWN",
        ),
        ({"status": 500, "path": "/x", "messages": []}, "UNKNOWN"),
        ({"status": 403, "path": "/x", "messages": ["denied"]}, "FAILED"),
        (None, "FAILED"),
    ],
)
def test_yahoo_submit_outcomes(fake_sites, monkeypatch, posted, verdict):
    sub, _ = fake_sites
    monkeypatch.setattr(
        ws,
        "yahoo_form",
        lambda *a, **k: {"found": True, "posted": posted, "error": "stopped"},
    )
    c = wc.CheckedClaim(
        _claim("Bo Nix", "Cairo Santos", 3, league="feetball"),
        wc.Player("Bo Nix", "40875", wc.WAIVERS),
        wc.Player("Cairo Santos", "28227", wc.MINE),
    )
    assert sub.submit_one("feetball", c, {"page": None}, 2026)[0] == verdict


def test_yahoo_reserved_form_names_the_stage_it_wanted(fake_sites, monkeypatch):
    # 2026-11-10: stage-2 POST came back as the form, no claim. The verdict
    # stays UNKNOWN (never auto-confirm) but now says what Yahoo asked for.
    sub, _ = fake_sites
    posted = {
        "status": 200,
        "path": "/f1/658684/10/addplayer",
        "messages": [],
        "form_again": True,
        "sent_stage": "2",
        "stage": "3",
        "buttons": ["Submit Claim"],
        "heading": "Confirm Transaction",
    }
    monkeypatch.setattr(
        ws, "yahoo_form", lambda *a, **k: {"found": True, "posted": posted}
    )
    c = wc.CheckedClaim(
        _claim("Tyler Shough", "Sam Darnold", 2, league="feetball"),
        wc.Player("Tyler Shough", "41825", wc.WAIVERS),
        wc.Player("Sam Darnold", "30973", wc.MINE),
    )
    verdict, msg = sub.submit_one("feetball", c, {"page": None}, 2026)
    assert verdict == "UNKNOWN"
    assert "got stage 3" in msg and "Submit Claim" in msg


def test_read_back_not_found_exits_2(fake_sites, monkeypatch, tmp_path, capsys):
    sub, _ = fake_sites
    monkeypatch.setattr(ws, "read_claims", lambda *a, **k: ("summary", []))
    assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 2
    assert capsys.readouterr().out.count("NOT FOUND") == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_snippets_are_valid_javascript(tmp_path):
    args = {
        "season": 2026,
        "lid": "1",
        "team": 1,
        "names": ["A"],
        "body": {},
        "apid": "1",
        "dpid": "",
        "faab": 0,
        "submit": False,
        "expect_claim": True,
    }
    for i, js in enumerate(
        (ws.ESPN_STATE_JS, ws.ESPN_SUBMIT_JS, ws.YAHOO_STATE_JS, ws.YAHOO_FORM_JS)
    ):
        path = tmp_path / f"s{i}.js"
        path.write_text(js.replace("__ARGS__", json.dumps(args)), encoding="utf-8")
        res = subprocess.run(
            ["node", "--check", str(path)], capture_output=True, text=True
        )
        assert res.returncode == 0, res.stderr


def test_yahoo_form_snippet_rechecks_team_and_claim_before_posting():
    js = ws.YAHOO_FORM_JS
    post = js.index("method: 'POST'")
    assert js.index("out.action !== `/f1/${A.lid}/${A.team}/addplayer`") < post
    assert js.index("A.expect_claim && !(out.faab") < post
    submit = ws.ESPN_SUBMIT_JS
    assert submit.index("does not own team") < submit.index("method: 'POST'")


# ---------------------------------------------------------------------------
# Silent-failure review follow-ups
# ---------------------------------------------------------------------------


def test_ledger_blocks_a_refile_even_when_the_site_shows_nothing(
    fake_sites, tmp_path, monkeypatch, capsys
):
    sub, calls = fake_sites
    claims = _claims(tmp_path, VALID)
    assert sub.main(["--claims", str(claims), "--submit"]) == 0
    filed = len(calls["espn_submit"]) + len(calls["yahoo_submit"])
    # the site now hides our pending claims (e.g. Yahoo box missing)
    monkeypatch.setattr(ws, "read_claims", lambda *a, **k: ("summary", []))
    assert sub.main(["--claims", str(claims), "--submit"]) == 1
    assert len(calls["espn_submit"]) + len(calls["yahoo_submit"]) == filed
    assert "per claims_ledger.jsonl" in capsys.readouterr().out


def test_ledger_ignores_failed_and_old_rows(fake_sites, tmp_path):
    from datetime import datetime, timedelta

    sub, _ = fake_sites
    sub.LEDGER.parent.mkdir(parents=True)
    old = (datetime.now() - timedelta(days=10)).isoformat(timespec="seconds")
    now = datetime.now().isoformat(timespec="seconds")
    rows = [
        {"ts": old, "league": "la_liga", "add_id": "1", "verdict": "OK"},
        {"ts": now, "league": "la_liga", "add_id": "2", "verdict": "FAILED"},
        {"ts": now, "league": "la_liga", "add_id": "3", "verdict": "ATTEMPT"},
    ]
    sub.LEDGER.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert sub.ledger_blocks("la_liga", "1") == ""
    assert sub.ledger_blocks("la_liga", "2") == ""
    assert "ATTEMPT" in sub.ledger_blocks("la_liga", "3")
    assert sub.ledger_blocks("feetball", "3") == ""


def test_espn_2xx_without_a_pending_transaction_is_unknown(fake_sites, tmp_path):
    sub, calls = fake_sites
    ws_submit = ws.espn_submit
    ws.espn_submit = lambda *a, **k: {"status": 200}
    try:
        assert sub.main(["--claims", str(_claims(tmp_path, VALID)), "--submit"]) == 2
    finally:
        ws.espn_submit = ws_submit


def test_yahoo_note_match_is_word_bounded():
    rec = wc.ClaimRecord(
        "feetball", "", "", None, "PENDING", note="Add Mike Williamson $2"
    )
    assert not wc.is_pending_for(rec, "Mike Williams")
    rec = wc.ClaimRecord(
        "feetball", "", "", None, "PENDING", note="Add Mike Williams $2"
    )
    assert wc.is_pending_for(rec, "Mike Williams")


def test_sleeper_fetch_errors_raise_instead_of_reading_as_empty(monkeypatch):
    monkeypatch.setattr(ws.sleeper_http, "fetch_sleeper_json", lambda url: {})
    with pytest.raises(LookupError, match="Sleeper NFL state unavailable"):
        ws.sleeper_week()


def test_espn_submit_rechecks_waiver_status_before_posting():
    js = ws.ESPN_SUBMIT_JS
    assert js.index("now.status !== A.expect") < js.index("method: 'POST'")


def test_espn_submit_rechecks_the_drop_is_still_on_our_roster_before_posting():
    js = ws.ESPN_SUBMIT_JS
    assert "view=mRoster" in js  # the same pre-POST fetch now carries rosters
    assert js.index("no longer on our roster") < js.index("method: 'POST'")


def test_only_our_leagues_can_be_advised_on():
    """A preset kept as a roster-shape example is never mistaken for ours."""
    assert config.our_league("mantis")["my_user"] == "Gforceee"
    for key, preset in config.LEAGUE_PRESETS.items():
        if preset.get("owned") is False:
            with pytest.raises(ValueError, match="NOT one of our leagues"):
                config.our_league(key)
        else:
            assert config.our_league(key) is preset
    with pytest.raises(KeyError, match="Unknown league"):
        config.our_league("no_such_league")


def test_advice_scripts_refuse_a_league_that_is_not_ours():
    """The guard is wired into every tool that advises on a roster."""
    for script in ("waiver_wire", "set_lineups", "league_context"):
        src = (REPO / "scripts" / f"{script}.py").read_text(encoding="utf-8")
        assert "config.our_league(args.league)" in src, script


def _emit(tmp_path, **kw):
    """Run the report's claims writer with a small synthetic board."""
    ww = _waiver_wire()
    fas = [
        {
            "name": "Dalton Schultz",
            "verdict": "STARTS",
            "blend": 12.0,
            "bid": (4, "no rival is both thin here and able to spend"),
            "bye": False,
        },
        {
            "name": "Cooper Kupp",
            "verdict": "BENCH+",
            "blend": 9.0,
            "bid": (1, "we cut him"),
            "bye": False,
        },
        {
            "name": "On Bye",
            "verdict": "STARTS",
            "blend": 20.0,
            "bid": (9, "x"),
            "bye": True,
        },
        {"name": "No Help", "verdict": "no help", "blend": 1.0, "bid": (1, "x")},
    ]
    drops = [{"name": "Kenny Gainwell"}, {"name": "Jalon Daniels"}]
    path = tmp_path / "claims.yaml"
    note = ww.emit_claims(
        path, kw.get("league", "mantis"), 7, fas, drops, kw.get("open_active", 0), True
    )
    return path, note


def _waiver_wire():
    spec = importlib.util.spec_from_file_location(
        "ww_emit", REPO / "scripts" / "waiver_wire.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_emitted_claims_carry_the_reports_own_bids_and_load_back(tmp_path):
    """A hand-typed bid is the one number that never came from the pipeline."""
    path, note = _emit(tmp_path)
    assert "wrote 2 claims" in note
    claims = wc.load_claims(path, config.LEAGUE_PRESETS)
    assert [(c.add, c.bid, c.drop) for c in claims] == [
        ("Dalton Schultz", 4, "Kenny Gainwell"),
        ("Cooper Kupp", 1, "Jalon Daniels"),
    ]
    body = path.read_text(encoding="utf-8")
    assert "no rival is both thin here" in body  # the model's reason travels with it
    assert "On Bye" not in body and "No Help" not in body


def test_an_open_slot_means_the_first_claim_needs_no_drop(tmp_path):
    path, _ = _emit(tmp_path, open_active=1)
    claims = wc.load_claims(path, config.LEAGUE_PRESETS)
    assert claims[0].drop is None
    assert claims[1].drop == "Kenny Gainwell"


def test_emit_never_overwrites_an_existing_claims_file(tmp_path):
    path = tmp_path / "claims.yaml"
    path.write_text("claims: []\n", encoding="utf-8")
    ww = _waiver_wire()
    note = ww.emit_claims(path, "mantis", 7, [], [], 0, True)
    assert "left untouched" in note
    assert path.read_text(encoding="utf-8") == "claims: []\n"


def test_bid_reason_does_not_claim_a_rival_check_that_never_ran():
    """Only Sleeper exposes every rival's roster AND budget.

    On ESPN and Yahoo an empty rival list means we never looked, not that
    nobody can outbid us — and the emitted claim carried that reason into
    George's hands as justification.
    """
    ww = _waiver_wire()
    sleeper_bid, sleeper_why = ww.suggest_bid(None, [], 8, 100, 7, rivals_modelled=True)
    site_bid, site_why = ww.suggest_bid(None, [], 8, 100, 7, rivals_modelled=False)
    assert sleeper_bid == site_bid == 1  # room_median // 5, the backtested floor
    assert sleeper_why == "no rival is both thin here and able to spend"
    assert "no rival model on this platform" in site_why
    assert "able to spend" not in site_why


def test_espn_faab_comes_from_the_payload_already_fetched():
    """`bid` is gated on `moves and my_faab`, and my_faab was Sleeper-only."""
    ww = _waiver_wire()
    payload = {
        "settings": {"acquisitionSettings": {"acquisitionBudget": 100}},
        "teams": [
            {"id": 1, "transactionCounter": {"acquisitionBudgetSpent": 42}},
            {"id": 2, "transactionCounter": {"acquisitionBudgetSpent": 90}},
        ],
    }
    assert ww._espn_faab_left(payload, 1) == 58
    assert ww._espn_faab_left(payload, 2) == 10
    assert ww._espn_faab_left(payload, 99) == 100  # unknown team: nothing spent
    # Unknown budget must stay 0 so suggest_bid is left switched off rather
    # than pricing against a number we invented.
    assert ww._espn_faab_left({"settings": {}, "teams": []}, 1) == 0


def test_every_site_read_shares_one_browser():
    """Playwright's sync API cannot nest, so a second browser masks the truth.

    `--yahoo-browser` could never work: yahoo_live_pools opened a browser, then
    the demand history opened another and died with "Sync API inside the
    asyncio loop" — which looked like a code bug and hid the real cause (a
    lapsed Yahoo login). Only the shared accessor may construct one.
    """
    src = (REPO / "scripts" / "waiver_wire.py").read_text(encoding="utf-8")
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith(("#", "#:"))]
    builds = [ln for ln in code if "FantasyBrowser()" in ln]
    assert builds == ["        _BROWSER = FantasyBrowser()"], builds
    assert src.count("ws.site_page(shared_browser()") == 3, "espn + yahoo x2"

    ww = _waiver_wire()
    assert ww._BROWSER is None, "created lazily — a local run must not open one"


def test_yahoo_reads_return_transactions_and_faab_together(monkeypatch):
    """Wiring one without the other leaves every bid blank (as ESPN briefly was).

    The browser is stubbed out. An earlier version of this test called the
    real function and launched Playwright against Yahoo from inside the unit
    suite, which hung the full run for over half an hour — a test that needs
    the network is not a unit test, and one that needs a LOGIN can only ever
    pass by accident.
    """
    ww = _waiver_wire()

    def boom(*_a, **_k):
        raise RuntimeError("Yahoo HTTP 403 (logged in?)")

    monkeypatch.setattr(ww, "shared_browser", boom)
    text, faab = ww.yahoo_transactions_text("658684", 10)
    # The degraded path: both halves come back empty TOGETHER rather than one
    # silently missing, which is what left every ESPN bid blank.
    assert text == "" and faab == 0


def _espn_team(tid, name, spent, roster):
    """roster: list of (defaultPositionId, injuryStatus[, proTeamId])."""
    return {
        "id": tid,
        "name": name,
        "transactionCounter": {"acquisitionBudgetSpent": spent},
        "roster": {
            "entries": [
                {
                    "injuryStatus": entry[1],
                    "playerPoolEntry": {
                        "player": {
                            "defaultPositionId": entry[0],
                            "proTeamId": entry[2] if len(entry) > 2 else 6,
                        }
                    },
                }
                for entry in roster
            ]
        },
    }


ESPN_PAYLOAD = {
    "settings": {"acquisitionSettings": {"acquisitionBudget": 100}},
    "teams": [
        _espn_team(1, "Us", 42, [(4, "ACTIVE"), (4, "ACTIVE")]),
        # Cannot field a TE this week, rich, and a proven bidder.
        _espn_team(2, "Short+Rich", 10, [(4, "INJURY_RESERVE"), (2, "ACTIVE")]),
        # Cannot field a TE but broke.
        _espn_team(3, "Short+Broke", 98, [(4, "INJURY_RESERVE")]),
        # Cannot field a TE, rich, but has never bid.
        _espn_team(4, "Short+Silent", 0, [(4, "INJURY_RESERVE")]),
        # Rich bidder who can field one, so not in the market.
        _espn_team(5, "Covered", 5, [(4, "ACTIVE"), (4, "ACTIVE")]),
    ],
}
ESPN_BIDS = {"Short+Rich": [8, 12, 20], "Short+Broke": [30], "Covered": [15]}


def test_espn_rival_model_requires_short_and_funded_and_proven():
    """Only Sleeper had this; every ESPN bid fell to the room-median floor."""
    ww = _waiver_wire()
    rivals = ww.espn_rivals(ESPN_PAYLOAD, 1, {"TE": 1}, ESPN_BIDS, room_median=10)
    # Short+Rich qualifies on all three counts; its median of [8,12,20] is 12.
    assert rivals == {"TE": [12]}


def test_a_team_that_can_field_the_position_is_not_a_rival():
    """It used to be enough to lack a SURPLUS, which in a one-QB league is
    true of nearly everyone. Week 8 2026 that reported three La Liga rivals
    thin at QB whose quarterbacks all played, and priced a bye-week fill at a
    quarter of the budget."""
    ww = _waiver_wire()
    exactly_enough = {
        "settings": {"acquisitionSettings": {"acquisitionBudget": 100}},
        "teams": [
            _espn_team(1, "Us", 0, [(1, "ACTIVE")]),
            _espn_team(2, "OneQB", 0, [(1, "ACTIVE")]),
        ],
    }
    assert ww.espn_rivals(exactly_enough, 1, {"QB": 1}, {"OneQB": [9]}, 5) == {}


def test_espn_rival_model_excludes_us_and_counts_only_healthy_bodies():
    ww = _waiver_wire()
    out_payload = {
        "settings": {"acquisitionSettings": {"acquisitionBudget": 100}},
        "teams": [
            _espn_team(1, "Us", 0, [(2, "ACTIVE")]),
            # His only running back is on IR, so he has nobody to start.
            _espn_team(2, "Hurt", 0, [(2, "INJURY_RESERVE")]),
        ],
    }
    assert ww.espn_rivals(out_payload, 1, {"RB": 1}, {"Hurt": [9]}, 5) == {"RB": [9]}
    healthy = {
        "settings": out_payload["settings"],
        "teams": [
            _espn_team(1, "Us", 0, [(2, "ACTIVE")]),
            _espn_team(2, "Hurt", 0, [(2, "ACTIVE")]),
        ],
    }
    assert ww.espn_rivals(healthy, 1, {"RB": 1}, {"Hurt": [9]}, 5) == {}


def test_a_rival_whose_only_quarterback_is_on_bye_is_in_the_market():
    """The other half of the La Liga case: a bye is not a playable body."""
    ww = _waiver_wire()
    payload = {
        "settings": {"acquisitionSettings": {"acquisitionBudget": 100}},
        "teams": [
            _espn_team(1, "Us", 0, [(1, "ACTIVE", 6)]),
            _espn_team(2, "ByeQB", 0, [(1, "ACTIVE", 25)]),  # 25 = SF
        ],
    }
    playing = {"DAL", "BAL"}  # SF are on bye
    assert ww.espn_rivals(payload, 1, {"QB": 1}, {"ByeQB": [9]}, 5, playing) == {
        "QB": [9]
    }
    # ...and with San Francisco playing he is covered again.
    assert (
        ww.espn_rivals(payload, 1, {"QB": 1}, {"ByeQB": [9]}, 5, playing | {"SF"}) == {}
    )


def test_snap_trend_reads_the_bronze_column_names_that_actually_exist(tmp_path):
    """Bronze snaps key on `player` (a NAME) and carry `offense_pct`, not `snap_pct`.

    Getting either wrong yields an empty map and a column that silently never
    renders — the schema gotcha is documented in CLAUDE.md precisely because
    it has bitten before.
    """
    import pandas as pd

    ww = _waiver_wire()
    base = tmp_path / "players" / "snaps" / "season=2026"
    for wk, pct in ((5, 0.40), (6, 0.72)):
        d = base / f"week={wk}"
        d.mkdir(parents=True)
        pd.DataFrame([{"player": "Roschon Johnson", "offense_pct": pct}]).to_parquet(
            d / "snaps.parquet"
        )

    ww.BRONZE = tmp_path
    by_name = {("roschon johnson", "RB"): "7591"}
    out = ww.snap_trend(2026, 7, by_name)
    # Week 7 compares week 6 against week 5: 72% and a +32 move.
    assert out == {"7591": (72, 32)}

    # A missing season renders no column rather than raising.
    assert ww.snap_trend(1999, 7, by_name) == {}


def test_returning_is_read_from_the_practice_trail_not_only_the_news():
    """ENDING rested entirely on a keyword flag — the weakest provenance here.

    Week 7 proved the two sources complementary: Zach Charbonnet had the news
    flag but a flat ('FP',) trail, while Beaux Collins had ('LP','FP') and NO
    news flag at all — so Jahan Dotson's role ending was invisible until the
    trail was read.
    """
    ww = _waiver_wire()

    class Ctx:
        gsis_by_sleeper = {"s1": "g1", "s2": "g2", "s3": "g3"}

        class _R:
            def __init__(self, practice):
                self.practice = practice

        reports = {
            "g1": _R(("LP", "FP")),  # Collins: coming back
            "g2": _R(("FP",)),  # Charbonnet: never left
            "g3": _R(("LP", "DNP")),  # going the wrong way
        }

    ctx = Ctx()
    assert ww.returning_from_practice("s1", ctx) is True
    # A single full practice is not a return — he was never out.
    assert ww.returning_from_practice("s2", ctx) is False
    # Deteriorating must never read as returning.
    assert ww.returning_from_practice("s3", ctx) is False
    # No report line, no id, no context: fall back to the news path.
    assert ww.returning_from_practice("unknown", ctx) is False
    assert ww.returning_from_practice(None, ctx) is False
    assert ww.returning_from_practice("s1", None) is False


def test_an_explicit_faab_unblocks_pricing_without_a_login():
    """The bid is gated on history AND budget; Yahoo's login is bot-blocked.

    `--transactions-file` already supplies the demand history login-free, so
    one typed number was all that stood between a pasted Yahoo board and a
    priced one. Verified live on ESPN, where both halves are readable: at
    --faab 58 the cap is $14 (58//4) and the top bid clamps there; at 200 a
    contested bid rises to $24.
    """
    src = (REPO / "scripts" / "waiver_wire.py").read_text(encoding="utf-8")
    # The flag must win over whatever the platform branch managed to read.
    assert "if args.faab is not None:" in src
    assert "my_faab = max(0, int(args.faab))" in src
    # And it must be applied BEFORE the rows (and therefore the bids) are built.
    assert src.index("my_faab = max(0, int(args.faab))") < src.index(
        "if moves and my_faab"
    ), "an override applied after the bids would do nothing"

    ww = _waiver_wire()
    # The cap is a quarter of the budget, which is what the override moves.
    assert ww.suggest_bid(None, [40], 10, 58, 7)[0] == 14
    assert ww.suggest_bid(None, [40], 10, 200, 7)[0] == 48


# ---------------------------------------------------------------------------
# Yahoo: an empty roster spot serves two submit buttons (2026-12-01, 2026-12-15)
# ---------------------------------------------------------------------------

_TWO_BUTTONS = [
    ["submit_add_drop", "Add Chiefs now, don't drop anyone"],
    ["submit_drop_player", "Create claim to Add this player and drop another player"],
]


def _yahoo_button_choice(submits, dpid):
    """Run the snippet's own button-selection lines under node."""
    import json as _json
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("node not installed")
    js = ws.YAHOO_FORM_JS
    pick = js[js.index(" const noDrop") : js.index(" if (!sub) { out.error")]
    prog = (
        f"const submits = {_json.dumps(submits)}; const A = {_json.dumps({'dpid': dpid})};\n"
        f"{pick}\nconsole.log(JSON.stringify(sub || null));"
    )
    res = subprocess.run(["node", "-e", prog], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return _json.loads(res.stdout)


def test_yahoo_no_drop_claim_picks_the_dont_drop_button():
    assert _yahoo_button_choice(_TWO_BUTTONS, None)[0] == "submit_add_drop"


def test_yahoo_claim_with_a_drop_never_picks_the_dont_drop_button():
    assert _yahoo_button_choice(_TWO_BUTTONS, "470.p.100020")[0] == "submit_drop_player"


def test_yahoo_full_roster_still_finds_its_single_button():
    one = [
        [
            "submit_drop_player",
            "Create claim to Add this player and drop another player",
        ]
    ]
    assert _yahoo_button_choice(one, "470.p.100020")[0] == "submit_drop_player"
    assert _yahoo_button_choice(one, None) is None


def test_yahoo_claim_check_accepts_the_waiver_heading_for_the_no_drop_button():
    js = ws.YAHOO_FORM_JS
    assert "/claim/i.test(sub[1] + ' ' + out.heading)" in js
    assert js.index("out.heading = ") < js.index("A.expect_claim && !(out.faab")
    # the first heading on the live page is the nav ("Home"), not the form's
    assert ".find(t => /claim|waiver/i.test(t))" in js


def test_yahoo_heading_lookup_skips_the_nav_heading():
    """Live page 2026-12-15: h1 'Home', then h2 'Claim Player From Waivers'."""
    import json as _json
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("node not installed")
    js = ws.YAHOO_FORM_JS
    start = js.index(" out.heading = ")
    line = js[start : js.index(";", js.index(".slice(0, 80)", start)) + 1]
    prog = (
        "const txt = n => n; const out = {};\n"
        "const d = {querySelectorAll: () => "
        + _json.dumps(["Home", "Claim Player From Waivers", "Player to Add"])
        + "};\n" + line + "\nconsole.log(out.heading);"
    )
    res = subprocess.run(["node", "-e", prog], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "Claim Player From Waivers"


# ---------------------------------------------------------------------------
# Yahoo files a claim in two posts (found live 2026-12-15): stage 2, then the
# same form back at stage 3 with our bid echoed; posting that creates the claim
# ---------------------------------------------------------------------------

_YAHOO_HARNESS = r"""
const mkForm = (stage, bid, action) => ({
  getAttribute: () => action,
  querySelector: sel => sel === 'input[name=faab]' ? {value: String(bid)}
    : sel === 'input[name=stage]' ? {value: String(stage)} : null,
  querySelectorAll: sel => sel === 'input[name=dpid]' ? []
    : sel.startsWith('input[type=submit]') ? [
        {name: 'submit_add_drop', value: "Add Packers now, don't drop anyone"},
        {name: 'submit_drop_player',
         value: 'Create claim to Add this player and drop another player'}]
    : sel === 'input[type=hidden]' ? [{name: 'stage', value: String(stage)},
                                      {name: 'apid', value: '100009'}]
    : [],
});
const mkDoc = form => ({
  getElementById: () => form,
  querySelector: () => ({textContent: 'Home'}),
  querySelectorAll: sel => sel === 'h1, h2, h3'
    ? [{textContent: 'Home'}, {textContent: 'Claim Player From Waivers'}] : [],
});
const ACTION = '/f1/658684/10/addplayer';
const docs = {
  get: mkDoc(mkForm(2, 0, ACTION)),
  confirm: mkDoc(mkForm(3, SCENARIO.echo, SCENARIO.action || ACTION)),
  done: mkDoc(null),
};
const posts = [];
globalThis.DOMParser = class { parseFromString(key) { return docs[key]; } };
globalThis.fetch = async (url, opts) => {
  if (!opts || opts.method !== 'POST') return {status: 200, text: async () => 'get'};
  posts.push(opts.body);
  const key = SCENARIO.replies[posts.length - 1];
  return {status: 200, url: 'https://x' + ACTION, text: async () => key};
};
"""


def _run_yahoo_snippet(scenario, bid=4):
    import json as _json
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("node not installed")
    args = {
        "lid": "658684",
        "team": 10,
        "apid": "100009",
        "dpid": "",
        "faab": bid,
        "submit": True,
        "expect_claim": True,
    }
    prog = (
        f"const SCENARIO = {_json.dumps(scenario)};\n{_YAHOO_HARNESS}\n"
        "(async () => { const res = await "
        + ws.YAHOO_FORM_JS.replace("__ARGS__", _json.dumps(args))
        + "; console.log(JSON.stringify({res: JSON.parse(res), posts})); })();"
    )
    out = subprocess.run(["node", "-e", prog], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return _json.loads(out.stdout)


def test_yahoo_confirm_stage_is_posted_once_and_files_the_claim():
    got = _run_yahoo_snippet({"echo": 4, "replies": ["confirm", "done"]})
    assert len(got["posts"]) == 2
    assert "stage=2" in got["posts"][0] and "stage=3" in got["posts"][1]
    assert all("faab=4" in b and "submit_add_drop=" in b for b in got["posts"])
    posted = got["res"]["posted"]
    assert posted["posts"] == 2 and posted["form_again"] is False


def test_yahoo_single_post_success_sends_nothing_more():
    got = _run_yahoo_snippet({"echo": 4, "replies": ["done"]})
    assert len(got["posts"]) == 1 and got["res"]["posted"]["form_again"] is False


def test_yahoo_confirm_is_refused_when_the_echoed_bid_is_not_ours():
    got = _run_yahoo_snippet({"echo": 40, "replies": ["confirm", "done"]})
    assert len(got["posts"]) == 1, "a form showing another bid must not be confirmed"
    assert got["res"]["posted"]["form_again"] is True
    assert got["res"]["posted"]["stage"] == "3"


def test_yahoo_confirm_is_refused_when_the_form_posts_somewhere_else():
    got = _run_yahoo_snippet(
        {"echo": 4, "action": "/f1/658684/3/addplayer", "replies": ["confirm", "done"]}
    )
    assert len(got["posts"]) == 1


def test_yahoo_never_posts_a_third_time():
    got = _run_yahoo_snippet({"echo": 4, "replies": ["confirm", "confirm", "done"]})
    assert len(got["posts"]) == 2 and got["res"]["posted"]["form_again"] is True


def test_load_claims_keeps_the_model_bid_and_the_edit_as_fields(tmp_path):
    """A human edit used to live in a YAML comment, which no replay can read."""
    path = _claims(
        tmp_path,
        "claims:\n"
        "  - {league: feetball, add: Chiefs, bid: 12, model_bid: 4,"
        " edited_by: George, reason: pay up for the Chiefs}\n"
        "  - {league: feetball, add: Packers, bid: 4}\n",
    )
    edited, plain = wc.load_claims(path, LEAGUES)
    assert (edited.bid, edited.model_bid) == (12, 4)
    assert (edited.edited_by, edited.reason) == ("George", "pay up for the Chiefs")
    assert (plain.model_bid, plain.edited_by, plain.reason) == (None, None, None)
    with pytest.raises(wc.ClaimsFileError, match="whole number"):
        wc.load_claims(
            _claims(tmp_path, "- {league: feetball, add: X, bid: 1, model_bid: 1.5}\n"),
            LEAGUES,
        )
