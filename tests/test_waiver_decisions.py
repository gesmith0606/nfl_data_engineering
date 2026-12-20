"""Offline tests for src/waiver_decisions.py (P0 waiver decision replay)."""

from __future__ import annotations

import datetime as dt

import pytest

from src import waiver_decisions as wd

# 2026-09-08 04:00 UTC: Tuesday 00:00 EDT before week 1 (waiver_replay.week1_start_ms).
W1 = 1788840000000
HOUR = 3_600_000


def _ms(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).timestamp() * 1000)


# ------------------------------------------------------------------ cutoffs


def test_decision_cutoff_is_wednesday_0400_utc():
    # week 15 starts Tue 2026-12-15 04:00 UTC; cutoff 24h later.
    assert wd.decision_cutoff(15, W1) == _ms("2026-12-16T04:00:00+00:00")


def test_post_deadline_record_is_a_reconstruction():
    cutoff = wd.decision_cutoff(7, W1)  # 2026-10-21 04:00 UTC
    assert wd.classify_record("2026-10-20T22:00:00+00:00", cutoff) == "archived"
    # the week-7 records were written in December by the audit
    assert wd.classify_record("2026-12-16T02:11:11+00:00", cutoff) == "reconstruction"


def test_summarize_records_counts_revisions_and_bids_of_last_archived():
    cutoff = {15: wd.decision_cutoff(15, W1)}
    recs = [
        {
            "league": "la_liga",
            "week": 15,
            "file": "report_a.json",
            "generated_at": "2026-12-16T02:04:00+00:00",
            "candidates": [{"list": "targets", "bid": None}] * 3,
        },
        {
            "league": "la_liga",
            "week": 15,
            "file": "report_b.json",
            "generated_at": "2026-12-16T02:24:00+00:00",
            "candidates": [{"list": "targets", "bid": 2}] * 3,
        },
        {
            "league": "la_liga",
            "week": 15,
            "file": "report_c.json",
            "generated_at": "2026-12-20T15:00:00+00:00",
            "candidates": [{"list": "targets", "bid": 9}],
        },
    ]
    out = wd.summarize_records(recs, cutoff)[("la_liga", 15)]
    assert out["archived"] == 2
    assert out["reconstruction"] == 1
    assert out["revisions"] == 1
    assert out["last_archived_file"] == "report_b.json"
    assert out["bids_computed"] == 3


# ------------------------------------------------------------- missing history


def test_missing_history_is_unknown_not_zero_demand():
    assert wd.rival_demand("x", 5, None)["status"].startswith("UNKNOWN")
    assert wd.rival_demand("x", 5, None)["rival_claims"] is None
    empty = wd.rival_demand("x", 5, [])
    assert empty["rival_claims"] == 0
    assert empty["status"] == "known"
    hist = [{"key": "x", "week": 5, "bid": 7}, {"key": "x", "week": 6, "bid": 1}]
    got = wd.rival_demand("x", 5, hist)
    assert got["rival_claims"] == 1 and got["rival_bids"] == [7]


def test_coverage_grade_names_what_is_missing():
    row = {
        "archived_records": 0,
        "board_before_deadline": "none",
        "pool_known": "none",
        "platform_outcomes": "UNKNOWN (needs browser)",
    }
    assert wd.coverage_grade(row) == "none"
    row.update(platform_outcomes="complete", pool_known="sleeper tx undo")
    assert wd.coverage_grade(row) == "outcomes"
    row.update(board_before_deadline="b.parquet")
    assert wd.coverage_grade(row) == "partial"
    row.update(archived_records=1)
    assert wd.coverage_grade(row) == "full"


# ------------------------------------------------------------------- news


def test_article_after_cutoff_is_excluded():
    cutoff = _ms("2026-11-25T04:00:00+00:00")
    docs = [
        {  # before the cutoff and seen before it: evidence
            "published_ms": cutoff - 30 * HOUR,
            "observed_ms": cutoff - 20 * HOUR,
        },
        {  # published after the cutoff: excluded
            "published_ms": cutoff + HOUR,
            "observed_ms": cutoff + 2 * HOUR,
        },
        {  # dated before but only fetched after (backfill): excluded
            "published_ms": cutoff - 5 * HOUR,
            "observed_ms": cutoff + 10 * HOUR,
        },
        {  # too old for the lookback
            "published_ms": cutoff - 30 * 24 * HOUR,
            "observed_ms": cutoff - 29 * 24 * HOUR,
        },
    ]
    got = wd.news_summary(docs, cutoff)
    assert got["n"] == 1
    assert got["newest_ms"] == cutoff - 30 * HOUR


# ------------------------------------------------------------------ ledger


LEDGER = [
    {
        "ts": "2026-11-24T12:48:38",
        "league": "feetball",
        "add": "Justice Hill",
        "drop": "Malik Washington",
        "bid": 31,
        "verdict": "POSTING",
        "msg": "via tab",
    },
    {
        "ts": "2026-11-24T12:48:39",
        "league": "feetball",
        "add": "Justice Hill",
        "drop": "Malik Washington",
        "bid": 31,
        "verdict": "POSTING",
        "msg": "via tab",
    },
    {
        "ts": "2026-11-24T12:49:56",
        "league": "feetball",
        "add": "Justice Hill",
        "drop": "Malik Washington",
        "bid": 31,
        "verdict": "PENDING",
        "msg": "Waiver 1",
    },
    {
        "ts": "2026-11-24T15:53:16",
        "league": "feetball",
        "add": "Justice Hill",
        "drop": "Malik Washington",
        "bid": 18,
        "verdict": "PENDING",
        "msg": "bid edited 31 -> 18",
    },
    {
        "ts": "2026-11-24T09:49:49",
        "league": "la_liga",
        "add": "Giants D/ST",
        "drop": "Panthers D/ST",
        "bid": 2,
        "verdict": "ATTEMPT",
        "msg": "",
    },
    {
        "ts": "2026-11-24T09:49:50",
        "league": "la_liga",
        "add": "Giants D/ST",
        "drop": "Panthers D/ST",
        "bid": 2,
        "verdict": "OK",
        "msg": "HTTP 200 PENDING",
    },
]


def test_retried_submission_is_one_decision_with_attempts_counted():
    groups = wd.dedup_ledger(LEDGER, lambda ts: 12)
    assert len(groups) == 2
    hill = next(g for g in groups if g["key"] == "justice hill")
    assert hill["attempts"] == 2  # two POSTINGs = two submissions
    assert hill["rows"] == 4
    assert hill["final_verdict"] == "PENDING"
    assert hill["bid"] == 18  # last bid on file
    assert hill["bids_tried"] == [31, 18]
    giants = next(g for g in groups if g["key"] == "giants")
    assert giants["attempts"] == 1


@pytest.mark.parametrize(
    "verdict,msg,want",
    [
        ("CONFIRMED", "on roster", "won"),
        (
            "FAILED",
            "wk13 fallback not needed: Darnold claim won",
            "invalidated fallback",
        ),
        (
            "FAILED",
            "not on roster after waivers "
            "(roster full once Otton landed, no-drop claim)",
            "invalidated fallback",
        ),
        (
            "FAILED",
            "HTTP 409 espn: ['Too many players with default position WR']",
            "failed submission",
        ),
        ("FAILED", "CANCELLED on Yahoo at George's request", "cancelled"),
        ("PENDING", "Waiver 1", "UNKNOWN"),
    ],
)
def test_ledger_result(verdict, msg, want):
    assert wd.ledger_result(verdict, msg).startswith(want)


def test_ledger_week_uses_local_time():
    # 2026-12-15 20:47 ET = 2026-12-16 01:47 UTC -> week 15
    assert wd.ledger_week("2026-12-15T20:47:19", W1) == 15


# ------------------------------------------------------------- claims YAML


CLAIMS_YAML = """\
# Week 15 claims, agreed with George in chat 2026-12-15.
claims:
  - {league: la_liga, add: Packers D/ST, drop: Panthers D/ST, bid: 3}  # GB vs MIA
  # Feetball: FILED 2026-12-15 through Yahoo's own form.
  #   The roster had 1 empty spot, so both are NO-DROP.
  #   Chiefs bid raised to $12 at George's request ("pay up").
  #   Packers is a true fallback.
  # - {league: feetball, add: Chiefs DEF, bid: 12, priority: 1}   # PENDING, Waiver 1
  # - {league: feetball, add: Packers DEF, bid: 4, priority: 2}   # PENDING, Waiver 2
  # NOT FILED: shares the drop.
  # - {league: la_liga, add: Darren Waller, drop: J.K. Dobbins, bid: 1, priority: 4}
"""


def test_parse_claims_text_keeps_structured_and_comment_claims_apart():
    rows = wd.parse_claims_text(CLAIMS_YAML)
    assert [(r["league"], r["add"], r["commented"], r["status"]) for r in rows] == [
        ("la_liga", "Packers D/ST", False, "active"),
        ("feetball", "Chiefs DEF", True, "filed_by_hand"),
        ("feetball", "Packers DEF", True, "filed_by_hand"),
        ("la_liga", "Darren Waller", True, "not_filed"),
    ]
    assert rows[0]["inline"] == "GB vs MIA"


def test_freeform_comment_claims_are_parsed():
    text = (
        "# Mantis filed by hand.\n"
        "#   mantis: + Kendre Miller $55 (no drop) | "
        "+ DeMario Douglas $12 drop Jameis Winston\n"
        "#   feetball: + Jets D/ST $1 drop Colts D/ST   (IND 6.9 / opp 24.0)\n"
        "claims:\n"
        "  - {league: la_liga, add: Omar Cooper Jr., drop: Emmett Johnson, "
        "bid: 10, priority: 1}\n"
    )
    rows = wd.parse_claims_text(text, leagues=("mantis", "feetball", "la_liga"))
    got = [(r["league"], r["add"], r["drop"], r["bid"], r["priority"]) for r in rows]
    assert ("mantis", "Kendre Miller", None, 55, 1) in got
    assert ("mantis", "DeMario Douglas", "Jameis Winston", 12, 2) in got
    assert ("feetball", "Jets D/ST", "Colts D/ST", 1, 1) in got
    assert ("la_liga", "Omar Cooper Jr.", "Emmett Johnson", 10, 1) in got


def test_overridden_bid_keeps_model_and_agreed_bid_and_the_reason():
    claims = wd.parse_claims_text(CLAIMS_YAML)
    for c in claims:
        c["week"] = 15
        c["edit_notes"] = wd.edit_notes(CLAIMS_YAML, c["add"], c.get("drop"))
    chiefs = next(c for c in claims if c["add"] == "Chiefs DEF")
    assert any("raised to $12" in n for n in chiefs["edit_notes"])
    packers = next(c for c in claims if c["add"] == "Packers DEF")
    assert not any("raised" in n for n in packers["edit_notes"])  # not attributable

    record = {
        "file": "report_x.json",
        "generated_at": "2026-12-16T02:01:06+00:00",
        "source": "archived",
        "candidates": [
            {
                "list": "targets",
                "rank": 3,
                "name": "Chiefs",
                "pos": "DEF",
                "score": 5.0,
                "gain4": 0.0,
                "verdict": "STARTS",
                "bid": 4,
                "bid_reason": "room median",
            }
        ],
    }
    rows = wd.link_decisions(
        "feetball",
        15,
        yaml_claims=[c for c in claims if c["league"] == "feetball"],
        ledger_groups=[],
        platform=None,
        record=record,
    )
    row = next(r for r in rows if r["add_key"] == "chiefs")
    assert row["model_bid"] == 4
    assert row["agreed_bid"] == 12
    assert "raised to $12" in row["edit_notes"]
    assert row["rec_source"] == "archived"
    assert row["record_file"] == "report_x.json"


def test_player_key_folds_defense_spellings():
    assert wd.player_key("Chiefs DEF") == wd.player_key("Chiefs") == "chiefs"
    assert wd.player_key("Packers D/ST") == "packers"
    assert wd.player_key("Marvin Harrison Jr.") == "marvin harrison"


# ------------------------------------------------------------- platform: Sleeper


def _tx(status, pid, rid, bid, ts, drop=None, notes=None):
    return {
        "type": "waiver",
        "status": status,
        "adds": {pid: rid},
        "drops": {drop: rid} if drop else None,
        "roster_ids": [rid],
        "settings": {"waiver_bid": bid},
        "metadata": {"notes": notes} if notes else None,
        "status_updated": ts,
    }


def test_sleeper_results_lost_won_and_invalidated_fallback():
    run = W1 + 11 * 7 * 24 * HOUR + 25 * HOUR  # week 12, Wednesday
    txs = [
        _tx("complete", "A", 6, 30, run, drop="D"),
        _tx("failed", "B", 6, 5, run + 1, drop="D", notes="player already dropped"),
        _tx(
            "failed",
            "C",
            6,
            10,
            run + 2,
            notes="This player was claimed by another owner.",
        ),
        _tx("complete", "C", 3, 25, run + 3),
        _tx("failed", "A", 4, 12, run + 4, notes="claimed by another owner"),
    ]
    got = {r["add"]: r for r in wd.sleeper_claim_results(txs, 6, W1)}
    assert got["A"]["result"] == "won"
    assert got["A"]["rival_bids"] == [12]
    assert got["B"]["result"] == "invalidated fallback"
    assert got["C"]["result"] == "lost to higher bid"
    assert got["C"]["winner_bid"] == 25
    assert all(r["week"] == 12 for r in got.values())


# ------------------------------------------------------------- platform: ESPN


def test_espn_results_from_process_rows():
    t = W1 + 11 * 7 * 24 * HOUR + 30 * HOUR
    tx = [
        {
            "id": "c1",
            "type": "WAIVER",
            "executionType": "EXECUTE",
            "status": "PENDING",
            "teamId": 1,
            "bidAmount": 4,
            "proposedDate": t,
            "scoringPeriodId": 12,
            "items": [
                {"type": "ADD", "playerId": 10},
                {"type": "DROP", "playerId": 99},
            ],
        },
        {
            "id": "p1",
            "type": "WAIVER",
            "executionType": "PROCESS",
            "status": "EXECUTED",
            "teamId": 1,
            "bidAmount": 4,
            "relatedTransactionId": "c1",
            "processDate": t + HOUR,
            "items": [
                {"type": "ADD", "playerId": 10},
                {"type": "DROP", "playerId": 99},
            ],
        },
        {
            "id": "c2",
            "type": "WAIVER",
            "executionType": "EXECUTE",
            "status": "PENDING",
            "teamId": 1,
            "bidAmount": 1,
            "proposedDate": t,
            "scoringPeriodId": 12,
            "items": [
                {"type": "ADD", "playerId": 11},
                {"type": "DROP", "playerId": 99},
            ],
        },
        {
            "id": "p2",
            "type": "WAIVER",
            "executionType": "PROCESS",
            "status": "FAILED_INVALIDPLAYERSOURCE",
            "teamId": 1,
            "bidAmount": 1,
            "relatedTransactionId": "c2",
            "processDate": t + HOUR,
            "items": [
                {"type": "ADD", "playerId": 11},
                {"type": "DROP", "playerId": 99},
            ],
        },
        {
            "id": "c3",
            "type": "WAIVER",
            "executionType": "EXECUTE",
            "status": "PENDING",
            "teamId": 1,
            "bidAmount": 2,
            "proposedDate": t,
            "scoringPeriodId": 12,
            "items": [{"type": "ADD", "playerId": 12}],
        },
        {
            "id": "p3",
            "type": "WAIVER",
            "executionType": "PROCESS",
            "status": "FAILED_INVALIDPLAYERSOURCE",
            "teamId": 1,
            "bidAmount": 2,
            "relatedTransactionId": "c3",
            "processDate": t + HOUR,
            "items": [{"type": "ADD", "playerId": 12}],
        },
        {
            "id": "p4",
            "type": "WAIVER",
            "executionType": "PROCESS",
            "status": "EXECUTED",
            "teamId": 5,
            "bidAmount": 9,
            "relatedTransactionId": "c9",
            "processDate": t + HOUR,
            "items": [{"type": "ADD", "playerId": 12}],
        },
    ]
    got = {r["add"]: r for r in wd.espn_claim_results(tx, 1, W1)}
    assert got["10"]["result"] == "won"
    assert got["11"]["result"] == "invalidated fallback"
    assert got["12"]["result"] == "lost to higher bid"
    assert got["12"]["winner_bid"] == 9
    assert got["10"]["week"] == 12


def test_espn_moves_undo_to_a_past_roster():
    tx = [
        {
            "id": "f1",
            "type": "FREEAGENT",
            "executionType": "EXECUTE",
            "status": "EXECUTED",
            "teamId": 1,
            "proposedDate": 2000,
            "items": [
                {"type": "ADD", "playerId": 7, "toTeamId": 1, "fromTeamId": 0},
                {"type": "DROP", "playerId": 8, "fromTeamId": 1, "toTeamId": 0},
            ],
        },
    ]
    moves = wd.espn_moves_as_sleeper(tx)
    now = {1: ["7", "9"]}
    assert wd.roster_at(now, moves, 1000, 1) == {"8", "9"}
    assert wd.roster_at(now, moves, 3000, 1) == {"7", "9"}


# ------------------------------------------------------------ hindsight / misses


def test_hindsight_gain_uses_legal_lineup():
    roster = [
        {"key": "q", "position": "QB"},
        {"key": "r1", "position": "RB"},
        {"key": "w1", "position": "WR"},
    ]
    pts = {("q", 1): 20, ("r1", 1): 10, ("w1", 1): 8, ("w2", 1): 15, ("r2", 1): 12}
    slots = ["QB", "RB", "WR", "FLEX"]
    look = lambda k, w: pts.get((k, w), 0.0)  # noqa: E731
    # WR2 fills the empty FLEX: +15
    assert (
        wd.hindsight_gain(roster, {"key": "w2", "position": "WR"}, look, [1], slots)
        == 15
    )
    # an extra QB has no slot
    assert (
        wd.hindsight_gain(roster, {"key": "q2", "position": "QB"}, look, [1], slots)
        == 0
    )


@pytest.mark.parametrize(
    "facts,stage",
    [
        ({"available": None}, "availability"),
        ({"available": True, "claim_result": "lost to higher bid"}, "pricing"),
        ({"available": True, "claim_result": "failed submission"}, "submission"),
        ({"available": True, "proj_rank": 30, "proj_known": True, "n_news": 0}, "news"),
        (
            {"available": True, "proj_rank": 30, "proj_known": True, "n_news": 2},
            "projection",
        ),
        (
            {
                "available": True,
                "proj_rank": 2,
                "proj_known": True,
                "n_news": 0,
                "in_record": None,
            },
            "UNKNOWN (no archived record)",
        ),
        (
            {"available": True, "proj_rank": 2, "proj_known": True, "in_record": False},
            "shortlist",
        ),
        (
            {
                "available": True,
                "proj_rank": 2,
                "proj_known": True,
                "in_record": True,
                "rec_verdict": "no help",
                "rec_rank": 9,
            },
            "ranking",
        ),
        (
            {
                "available": True,
                "proj_rank": 2,
                "proj_known": True,
                "in_record": True,
                "rec_verdict": "STARTS",
                "rec_rank": 1,
            },
            "drop choice",
        ),
        (
            {
                "available": True,
                "proj_rank": 2,
                "proj_known": True,
                "in_record": True,
                "rec_verdict": "BENCH+",
                "rec_rank": 24,
            },
            "ranking",
        ),
        (
            {"available": True, "proj_known": False, "n_news": 1},
            "UNKNOWN (no point-in-time projection)",
        ),
    ],
)
def test_first_failure_order(facts, stage):
    assert wd.first_failure(facts)[0] == stage


def test_bid_grade():
    lost = "lost to higher bid"
    assert wd.bid_grade(5, lost, 9, None) == "would lose (winner $9)"
    assert wd.bid_grade(12, lost, 9, None) == "would win"
    # no rival bid: the league minimum cleared it
    assert wd.bid_grade(12, "won", None, None, floor=1) == "overpay $11"
    assert wd.bid_grade(1, "won", None, None, floor=1) == "at clearing"
    assert wd.bid_grade(None, "won", None, None, floor=1) == ""
    # one more than the best rival is the clearing price
    assert wd.bid_grade(286, "won", None, 67) == "overpay $218"
    assert wd.bid_grade(68, "won", None, 67) == "at clearing"


def test_bid_below_the_best_rival_would_have_lost():
    assert wd.bid_grade(1, "won", None, 67) == "would lose (rival bid $67)"


def test_a_tied_bid_is_never_called_a_win_or_a_loss():
    # Mantis wk8/9: Minshew lost at $75 to another $75 bid on waiver priority
    assert wd.bid_grade(75, "lost on tie", 75, None) == ("would tie (priority decides)")
    assert wd.bid_grade(75, "won", None, 75) == (
        "tie with rival $75 (priority decides)"
    )
    me = 6
    txs = [
        {
            "type": "waiver",
            "roster_ids": [me],
            "status": "failed",
            "adds": {"6011": me},
            "drops": None,
            "settings": {"waiver_bid": 75},
            "metadata": {"notes": "This player was claimed by another owner."},
            "status_updated": W1 + 7 * wd.DAY_MS,
            "created": W1 + 6 * wd.DAY_MS,
        },
        {
            "type": "waiver",
            "roster_ids": [8],
            "status": "complete",
            "adds": {"6011": 8},
            "drops": None,
            "settings": {"waiver_bid": 75},
            "status_updated": W1 + 7 * wd.DAY_MS,
        },
    ]
    (res,) = wd.sleeper_claim_results(txs, me, W1)
    assert res["result"] == "lost on tie" and res["winner_bid"] == 75
    assert res["filed_ts"] == W1 + 6 * wd.DAY_MS
    stage, detail = wd.first_failure(
        {"available": True, "claim_result": "lost on tie", "our_bid": 75}
    )
    assert stage == "pricing" and "uncertain" in detail


def test_yaml_claim_missing_from_a_complete_site_log_is_not_unknown():
    claims = [
        {
            "league": "mantis",
            "add": "Kyle McCord",
            "drop": "Dalton Schultz",
            "bid": 21,
            "priority": 2,
            "commented": False,
            "status": "active",
            "edit_notes": [],
        }
    ]
    rows = wd.link_decisions("mantis", 12, claims, [], [], None)
    assert rows[0]["result"] == "no site record"
    # with no site log at all it stays UNKNOWN
    rows = wd.link_decisions("mantis", 12, claims, [], None, None)
    assert rows[0]["result"] == "UNKNOWN"


def test_a_refiled_claim_keeps_the_last_outcome():
    plat = [
        {
            "add": "W",
            "drop": "O",
            "bid": 6,
            "ts": 1,
            "result": "cancelled",
            "note": "CANCELED",
        },
        {
            "add": "W",
            "drop": "K",
            "bid": 6,
            "ts": 2,
            "result": "won",
            "note": "EXECUTED",
        },
    ]
    rows = wd.link_decisions("la_liga", 12, [], [], plat, None)
    assert rows[0]["result"] == "won"
    assert "other claim cancelled" in rows[0]["result_detail"]


def test_two_live_claims_on_one_player_report_the_higher_bid():
    plat = [
        {
            "add": "B",
            "bid": 160,
            "ts": 1,
            "result": "lost to higher bid",
            "winner_bid": 450,
        },
        {
            "add": "B",
            "bid": 1,
            "ts": 2,
            "result": "lost to higher bid",
            "winner_bid": 450,
        },
    ]
    rows = wd.link_decisions("mantis", 4, [], [], plat, None)
    assert rows[0]["platform_bid"] == 160


def test_edit_note_in_another_leagues_block_is_not_attributed():
    text = (
        "# Feetball: no-drop claims.\n"
        "#   Otton was entered by George at $0, bid edited to $5.\n"
        "# - {league: feetball, add: Cade Otton, bid: 5, priority: 1}\n"
        "# Mantis: Drop = Mason Taylor, George's call.\n"
        "claims:\n"
        "  - {league: mantis, add: Cade Otton, drop: Mason Taylor, bid: 2}\n"
    )
    mantis = wd.edit_notes(text, "Cade Otton", "Mason Taylor", "mantis")
    assert mantis == ["Mantis: Drop = Mason Taylor, George's call."]
    feetball = wd.edit_notes(text, "Cade Otton", None, "feetball")
    assert any("bid edited to $5" in n for n in feetball)


# ------------------------------------------------ review fixes (2026-12-20)


def test_espn_standalone_drop_is_undone_and_lineup_moves_are_not():
    tx = [
        {  # a standalone drop: an executed ROSTER row with a DROP item
            "id": "r1",
            "type": "ROSTER",
            "executionType": "EXECUTE",
            "status": "EXECUTED",
            "teamId": 1,
            "proposedDate": 2000,
            "items": [{"type": "DROP", "playerId": 5, "fromTeamId": 1, "toTeamId": 0}],
        },
        {  # a lineup move: no ownership change
            "id": "r2",
            "type": "ROSTER",
            "executionType": "EXECUTE",
            "status": "EXECUTED",
            "teamId": 1,
            "proposedDate": 2500,
            "items": [
                {"type": "LINEUP", "playerId": 9, "fromTeamId": 0, "toTeamId": 0}
            ],
        },
        {  # a declined trade moves nobody
            "id": "t1",
            "type": "TRADE_DECLINE",
            "executionType": "EXECUTE",
            "status": "EXECUTED",
            "teamId": 1,
            "proposedDate": 2600,
        },
    ]
    moves = wd.espn_moves_as_sleeper(tx)
    assert len(moves) == 1
    now = {1: ["9"]}
    # before the drop he was ours, so he was never a free agent then
    assert wd.roster_at(now, moves, 1000, 1) == {"5", "9"}
    assert wd.roster_at(now, moves, 3000, 1) == {"9"}


def _rec(gen: str, bid: int, source: str = "archived") -> dict:
    return {
        "file": f"report_{gen}.json",
        "generated_at": gen,
        "source": source,
        "candidates": [
            {
                "list": "targets",
                "rank": 2,
                "name": "Sean Tucker",
                "verdict": "STARTS",
                "bid": bid,
            }
        ],
    }


def test_claim_links_to_the_last_report_before_it_was_filed():
    filed = _ms("2026-12-15T15:27:00+00:00")
    plat = [
        {
            "add": "Sean Tucker",
            "drop": None,
            "bid": 0,
            "week": 15,
            "ts": filed,
            "filed_ts": filed,
            "result": "lost to higher bid",
            "note": "",
            "rival_bids": [50],
            "winner_bid": 50,
        }
    ]
    later = _rec("2026-12-16T02:24:04+00:00", 1)
    rows = wd.link_decisions("la_liga", 15, [], [], plat, later, records=[later])
    (row,) = rows
    # the only report came after the claim: what we were told is unknown
    assert row["rec_source"] == "none (no report before the claim was filed)"
    assert row["model_bid"] is None and row["record_file"] == ""
    earlier = _rec("2026-12-15T12:00:00+00:00", 3)
    rows = wd.link_decisions(
        "la_liga", 15, [], [], plat, later, records=[earlier, later]
    )
    assert rows[0]["record_file"] == earlier["file"] and rows[0]["model_bid"] == 3


def test_reconstructed_model_bid_is_shown_but_not_graded():
    row = {
        "result": "won",
        "platform_bid": 12,
        "rival_bids": "",
        "winner_bid": None,
        "model_bid": 1,
        "model_bid_source": "record (reconstruction)",
    }
    g = wd.grade_decision(row, rivals_observed=True, floor=1)
    assert g["model_bid_grade"] == "" and g["submitted_bid_grade"] == "overpay $11"
    g = wd.grade_decision({**row, "model_bid_source": "record (archived)"}, True, 1)
    assert g["model_bid_grade"] == "at clearing"


def test_no_price_without_an_observed_waiver_contest():
    # Feetball: a ledger win, no site log -> no overpay can be claimed
    fb = {
        "result": "won",
        "platform_bid": None,
        "ledger_bid": 5,
        "rival_bids": "",
        "model_bid": None,
        "model_bid_source": "",
    }
    assert wd.grade_decision(fb, rivals_observed=False) == {
        "model_bid_grade": "",
        "submitted_bid_grade": "",
    }
    # a free-agent add has no clearing price at all
    fa = {
        "result": "won (free agent)",
        "platform_bid": 0,
        "rival_bids": "",
        "model_bid": 1,
        "model_bid_source": "record (archived)",
    }
    assert wd.grade_decision(fa, rivals_observed=True, floor=1) == {
        "model_bid_grade": "",
        "submitted_bid_grade": "",
    }


def test_recommendation_on_an_unobservable_site_is_not_a_pass():
    rec = _rec("2026-12-02T03:00:00+00:00", 2)
    (row,) = wd.link_decisions("feetball", 13, [], [], None, rec)
    assert row["result"] == "not observed"
    (row,) = wd.link_decisions("mantis", 13, [], [], [], rec)
    assert row["result"] == "passed"
    stage, _ = wd.first_failure(
        {
            "available": True,
            "proj_known": True,
            "proj_rank": 1,
            "n_news": 1,
            "in_record": True,
            "rec_rank": 2,
            "rec_verdict": "STARTS",
            "filings_observed": False,
        }
    )
    assert stage == "UNKNOWN (filing not observed)"


def test_structured_claim_fields_reach_the_decision_row():
    from src.waiver_claims import Claim

    parsed = wd.parse_claims_text(
        "claims:\n  - {league: la_liga, add: Pat Bryant, bid: 12, priority: 1}"
        "  # bumped\n"
    )
    claim = Claim(
        league="la_liga",
        add="Pat Bryant",
        drop=None,
        bid=12,
        priority=1,
        model_bid=4,
        edited_by="George",
        reason="room pays up for WRs",
    )
    (c,) = wd.merge_structured_claims(parsed, [claim])
    assert c["model_bid"] == 4 and c["inline"] == "bumped"
    c["edit_notes"] = []
    (row,) = wd.link_decisions("la_liga", 11, [c], [], [], None)
    assert row["model_bid"] == 4 and row["model_bid_source"] == "claims YAML"
    assert row["agreed_bid"] == 12 and row["edited_by"] == "George"
    assert row["edit_reason"] == "room pays up for WRs"
    # a file that did not validate keeps the line parser's rows
    assert wd.merge_structured_claims(parsed, None)[0]["add"] == "Pat Bryant"


def test_ledger_uses_recorded_week_and_keeps_same_name_players_apart():
    rows = [
        {
            "ts": "2026-12-15T20:00:00",
            "league": "la_liga",
            "add": "Josh Allen",
            "add_id": "1",
            "bid": 2,
            "verdict": "POSTING",
            "season": 2026,
            "week": 15,
            "priority": 1,
            "model_bid": 1,
        },
        {
            "ts": "2026-12-15T20:05:00",
            "league": "la_liga",
            "add": "Josh Allen",
            "add_id": "2",
            "bid": 3,
            "verdict": "POSTING",
            "season": 2026,
            "week": 15,
        },
        # recorded week beats the timestamp (a Wednesday filing for week 16)
        {
            "ts": "2026-12-16T10:00:00",
            "league": "la_liga",
            "add": "Tez Johnson",
            "add_id": "3",
            "bid": 1,
            "verdict": "POSTING",
            "week": 16,
        },
        # a legacy row without an id joins the one id-bearing group of its name
        {
            "ts": "2026-12-16T11:00:00",
            "league": "la_liga",
            "add": "Tez Johnson",
            "bid": 1,
            "verdict": "CONFIRMED",
            "week": 16,
        },
    ]
    groups = wd.dedup_ledger(rows, lambda ts: wd.ledger_week(ts, W1))
    allen = [g for g in groups if g["key"] == wd.player_key("Josh Allen")]
    assert sorted(g["add_id"] for g in allen) == ["1", "2"]
    assert next(g for g in allen if g["add_id"] == "1")["model_bid"] == 1
    (tez,) = [g for g in groups if g["add_id"] == "3"]
    assert tez["week"] == 16 and tez["rows"] == 2 and tez["result"] == "won"


# ------------------------------------------------ second review (2026-12-20)


def _ledger_allens():
    rows = [
        {
            "ts": "2026-12-15T20:00:00",
            "league": "la_liga",
            "add": "Josh Allen",
            "add_id": "1",
            "bid": 2,
            "verdict": "POSTING",
            "week": 15,
            "priority": 2,
            "model_bid": 1,
        },
        {
            "ts": "2026-12-15T20:05:00",
            "league": "la_liga",
            "add": "Josh Allen",
            "add_id": "2",
            "bid": 3,
            "verdict": "POSTING",
            "week": 15,
        },
    ]
    return wd.dedup_ledger(rows, lambda ts: wd.ledger_week(ts, W1))


def test_same_name_players_stay_two_decisions():
    rows = wd.link_decisions("la_liga", 15, [], _ledger_allens(), None, None)
    assert sorted((r["add_id"], r["ledger_bid"]) for r in rows) == [("1", 2), ("2", 3)]
    one = next(r for r in rows if r["add_id"] == "1")
    two = next(r for r in rows if r["add_id"] == "2")
    # the ledger's priority and model bid stay with their own player
    assert one["priority"] == 2 and one["model_bid"] == 1
    assert two["priority"] is None and two["model_bid"] is None


def test_ledger_only_claim_keeps_its_priority_and_model_bid():
    groups = wd.dedup_ledger(
        [
            {
                "ts": "2026-12-15T20:00:00",
                "league": "feetball",
                "add": "Chiefs DEF",
                "add_id": "9",
                "bid": 12,
                "verdict": "POSTING",
                "week": 15,
                "priority": 2,
                "model_bid": 4,
            }
        ],
        lambda ts: 15,
    )
    (row,) = wd.link_decisions("feetball", 15, [], groups, None, None)
    assert row["priority"] == 2
    assert row["model_bid"] == 4 and row["model_bid_source"] == "ledger"


def test_an_unpriced_record_does_not_hide_the_claims_files_model_bid():
    rec = _rec("2026-12-15T12:00:00+00:00", None)
    claim = {
        "league": "la_liga",
        "add": "Sean Tucker",
        "bid": 2,
        "priority": 1,
        "status": "active",
        "model_bid": 3,
        "edit_notes": [],
    }
    (row,) = wd.link_decisions("la_liga", 15, [claim], [], [], rec)
    assert row["rec_source"] == "archived" and row["rec_rank"] == 2
    assert row["model_bid"] == 3 and row["model_bid_source"] == "claims YAML"


def test_edit_reason_survives_a_league_heading_mid_comment():
    # data/draft/claims_week15.yaml: "La Liga:" runs straight into "Feetball:"
    text = (
        "claims:\n"
        "  # La Liga: both FILED 2026-12-15 through the Chrome tab.\n"
        "  # Feetball: FILED 2026-12-15 through Yahoo's own form. NO-DROP\n"
        "  #   (Jets DEF kept). Chiefs bid raised to $12 at George's request.\n"
        "  # - {league: feetball, add: Chiefs DEF, bid: 12, priority: 1}\n"
    )
    notes = wd.edit_notes(text, "Chiefs DEF", None, "feetball")
    assert any("raised to $12" in n for n in notes)
    assert wd.edit_notes(text, "Chiefs DEF", None, "la_liga") == []


def _espn_claim(cid, status, bid, add=7, drop=8, team=1, when=None):
    when = when or W1 + 8 * 24 * HOUR
    claim = {
        "id": cid,
        "type": "WAIVER",
        "executionType": "EXECUTE",
        "status": "EXECUTED",
        "teamId": team,
        "proposedDate": when - HOUR,
        "bidAmount": bid,
        "items": [
            {"type": "ADD", "playerId": add, "toTeamId": team},
            {"type": "DROP", "playerId": drop, "fromTeamId": team},
        ],
    }
    proc = {
        "id": cid + "p",
        "type": "WAIVER",
        "executionType": "PROCESS",
        "status": status,
        "teamId": team,
        "relatedTransactionId": cid,
        "processDate": when,
        "bidAmount": bid,
        "items": claim["items"],
    }
    return [claim, proc]


def test_an_invalidated_claim_is_not_a_price_loss():
    tx = (
        _espn_claim("a", "EXECUTED", 5, add=6, drop=8)  # our primary used drop 8
        + _espn_claim("b", "FAILED_PLAYERALREADYDROPPED", 10, add=7, drop=8)
        + _espn_claim("r", "EXECUTED", 1, add=7, drop=9, team=4)  # rival, $1
    )
    res = {r["add"]: r for r in wd.espn_claim_results(tx, 1, W1)}
    assert res["7"]["result"] == "invalidated fallback"
    # a rival winning at a lower bid is never "lost to higher bid"
    tx = _espn_claim("b", "FAILED_INVALIDPLAYERSOURCE", 10, add=7) + _espn_claim(
        "r", "EXECUTED", 1, add=7, drop=9, team=4
    )
    (only,) = wd.espn_claim_results(tx, 1, W1)
    assert only["result"] == "failed (rival won with a lower bid)"
    assert (
        wd.first_failure({"available": True, "claim_result": only["result"]})[0]
        == "submission"
    )


def test_unstamped_article_is_not_evidence():
    cut = wd.decision_cutoff(10, W1)
    docs = [
        {"published_ms": cut - 2 * HOUR, "observed_ms": None},
        {"published_ms": cut - 3 * HOUR, "observed_ms": cut - HOUR},
    ]
    got = wd.news_summary(docs, cut)
    assert got["n"] == 1 and got["n_unverified"] == 1


def test_free_player_missing_from_the_report_pool_is_explained_not_dropped():
    stage, detail = wd.first_failure(
        {
            "available": True,
            "proj_known": True,
            "proj_rank": None,
            "n_news": 0,
            "in_report_pool": False,
        }
    )
    assert stage == "news" and "absent from the report's scoring pool" in detail
