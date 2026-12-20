"""Reconstruct past waiver decisions: what was known, what was chosen, what happened.

P0 of ``.planning/TEAM_MANAGEMENT_INTELLIGENCE.md``. Pure functions over plain
dicts (no network, no file writes); ``scripts/waiver_decision_replay.py`` does
the reads and writes the tables.

Time conventions (all epoch milliseconds, UTC):

* ``week1_start`` is Tuesday 00:00 EDT before week 1 (04:00 UTC), as in
  :func:`src.waiver_replay.week1_start_ms`.
* The **decision cutoff** of week ``W`` is ``week1_start + (W-1) weeks + 24h``:
  Wednesday 04:00 UTC (Wed 00:00 EDT / Tue 23:00 EST), no later than the
  earliest waiver run of the three leagues (Mantis processes Wed 00:05 ET).
  It is :func:`src.waiver_scorecard.week_cutoff` (Tuesday evening, +22h) plus
  two hours: the week-15 records that the claims were filed from were written
  02:01-02:24 UTC, minutes after the +22h mark but before any waiver run.
* A report record written before the cutoff is **archived** (the advice as it
  stood); one written after is a **reconstruction** (rebuilt later, with later
  data) and is never treated as what we knew.
* Ledger timestamps are naive local times; they are read as America/New_York,
  where every filing session in the ledger took place.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import yaml

from src import waiver_scorecard as sc
from src.roster_optimizer import optimal_lineup
from src.sleeper_player_map import normalize_name

logger = logging.getLogger(__name__)

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
#: Cutoff = start of the waiver week + this (one definition, in waiver_scorecard).
DECISION_OFFSET_MS = sc.DECISION_CUTOFF_HOURS * HOUR_MS
#: News older than this before the cutoff is not "this week's" evidence.
NEWS_LOOKBACK_MS = 7 * DAY_MS
#: A git-snapshot pool counts for a week if read this long before the cutoff.
SNAPSHOT_MAX_AGE_MS = 2 * DAY_MS
#: The projection "carried" a player if he ranked this high at his position
#: among the free agents (the scorecard's listing depth).
PROJ_TOP_K = 6
#: Record verdicts that recommend the add (src/waiver_rank.py).
RECOMMEND_VERDICTS = ("STARTS", "BENCH+")
#: A record "recommended" a name it ranked this high in its targets list with
#: a recommending verdict; an unclaimed one is a ``passed`` decision.
RECOMMEND_TOP = 5
LEDGER_TZ = "America/New_York"

_DEF_TOKENS = {"dst", "def", "defense", "d"}


# ------------------------------------------------------------------ time


#: Wednesday 04:00 UTC of a week's waiver run (``waiver_scorecard``).
decision_cutoff = sc.decision_cutoff


def iso_to_ms(text: str) -> int:
    """ISO timestamp to epoch ms; a naive stamp is read as UTC."""
    t = dt.datetime.fromisoformat(str(text))
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return int(t.timestamp() * 1000)


def ms_to_iso(ms: Optional[int]) -> str:
    """Epoch ms to ``YYYY-MM-DDTHH:MMZ`` (blank for None)."""
    if ms is None:
        return ""
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%MZ"
    )


def ledger_ms(ts: str) -> int:
    """A naive ledger timestamp (local New York time) as epoch ms."""
    from zoneinfo import ZoneInfo

    t = dt.datetime.fromisoformat(str(ts))
    if t.tzinfo is None:
        t = t.replace(tzinfo=ZoneInfo(LEDGER_TZ))
    return int(t.timestamp() * 1000)


def ledger_week(ts: str, week1_start: int) -> int:
    """The waiver week a ledger row belongs to."""
    return sc.nfl_week(ledger_ms(ts), week1_start)


# ------------------------------------------------------------------ records


def classify_record(generated_at: str, cutoff_ms: int) -> str:
    """``archived`` when written before the cutoff, else ``reconstruction``."""
    return "archived" if iso_to_ms(generated_at) < cutoff_ms else "reconstruction"


def summarize_records(
    records: Sequence[Mapping[str, Any]], cutoffs: Mapping[int, int]
) -> Dict[Tuple[str, int], Dict[str, Any]]:
    """Per league-week: archived vs reconstructed records and the last archived one.

    Args:
        records: ``{league, week, file, generated_at, candidates}`` dicts.
        cutoffs: ``week -> decision cutoff ms``.

    Returns:
        ``(league, week) -> {archived, reconstruction, revisions,
        last_archived_file, last_archived_at, bids_computed, targets,
        last_any_file}``. ``revisions`` counts archived records after the
        first; ``bids_computed`` is the number of candidates carrying a bid in
        the last archived record (None when there is none).
    """
    out: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for r in sorted(records, key=lambda r: (r["league"], r["week"], r["generated_at"])):
        key = (str(r["league"]), int(r["week"]))
        cut = cutoffs.get(int(r["week"]))
        kind = classify_record(r["generated_at"], cut) if cut is not None else "unknown"
        d = out.setdefault(
            key,
            {
                "archived": 0,
                "reconstruction": 0,
                "revisions": 0,
                "last_archived_file": None,
                "last_archived_at": None,
                "bids_computed": None,
                "targets": None,
                "last_any_file": None,
            },
        )
        d["last_any_file"] = r["file"]
        if kind != "archived":
            d["reconstruction"] += 1
            continue
        d["archived"] += 1
        d["revisions"] = d["archived"] - 1
        cands = r.get("candidates") or []
        d["last_archived_file"] = r["file"]
        d["last_archived_at"] = r["generated_at"]
        d["bids_computed"] = sum(1 for c in cands if c.get("bid") is not None)
        d["targets"] = sum(1 for c in cands if c.get("list") == "targets")
        d["candidates"] = len(cands)
    return out


# ------------------------------------------------------------------ names


def player_key(name: Optional[str]) -> str:
    """Join key for a player or a team defense across sites.

    ``Chiefs``, ``Chiefs DEF`` and ``Chiefs D/ST`` all become ``chiefs``.
    """
    if not name:
        return ""
    norm = normalize_name(str(name))
    tokens = norm.split()
    if len(tokens) > 1 and tokens[-1] in _DEF_TOKENS:
        return " ".join(tokens[:-1])
    return norm


def _surname(name: Optional[str]) -> str:
    key = player_key(name)
    return key.split()[-1] if key else ""


# ------------------------------------------------------------- demand / coverage


def rival_demand(
    key: str, week: int, history: Optional[Sequence[Mapping[str, Any]]]
) -> Dict[str, Any]:
    """Rival claims on ``key`` in ``week`` — or UNKNOWN when there is no history.

    A missing history is never zero demand: ``history=None`` returns
    ``rival_claims=None`` and an UNKNOWN status; an empty list is a known zero.
    """
    if history is None:
        return {
            "rival_claims": None,
            "rival_bids": None,
            "status": "UNKNOWN (no transaction history)",
        }
    bids = sorted(
        (
            int(h.get("bid") or 0)
            for h in history
            if h["key"] == key and h["week"] == week
        ),
        reverse=True,
    )
    return {"rival_claims": len(bids), "rival_bids": bids, "status": "known"}


def coverage_grade(row: Mapping[str, Any]) -> str:
    """One-word replayability for a coverage row.

    ``full``: an archived record, a pre-deadline board and a known pool.
    ``partial``: pool and board, no archived record. ``outcomes``: platform
    results or a known pool only. ``none``: nothing to replay from.
    """
    pool = str(row.get("pool_known") or "none") != "none"
    board = str(row.get("board_before_deadline") or "none") != "none"
    outcomes = not str(row.get("platform_outcomes") or "UNKNOWN").startswith("UNKNOWN")
    if row.get("archived_records") and pool and board:
        return "full"
    if pool and board:
        return "partial"
    if pool or outcomes:
        return "outcomes"
    return "none"


# ------------------------------------------------------------------ news


def news_summary(
    docs: Iterable[Mapping[str, Any]],
    cutoff_ms: int,
    lookback_ms: int = NEWS_LOOKBACK_MS,
) -> Dict[str, Any]:
    """Articles that were observable before the cutoff, in the lookback window.

    A document counts only if it was published within ``lookback_ms`` before
    the cutoff AND fetched (``observed_ms``, the capture file's stamp) before
    it. One with no capture time cannot prove it was seen in time: it is
    counted apart as ``n_unverified``, never as evidence.
    """
    inside = [
        d
        for d in docs
        if d.get("published_ms") is not None
        and cutoff_ms - lookback_ms <= d["published_ms"] < cutoff_ms
    ]
    ok = [
        d
        for d in inside
        if d.get("observed_ms") is not None and d["observed_ms"] < cutoff_ms
    ]
    return {
        "n": len(ok),
        "newest_ms": max((d["published_ms"] for d in ok), default=None),
        "n_unverified": sum(1 for d in inside if d.get("observed_ms") is None),
    }


# ------------------------------------------------------------------ ledger


def ledger_result(verdict: str, msg: str) -> str:
    """What a ledger row says happened to a claim."""
    v, m = str(verdict or "").upper(), str(msg or "").lower()
    if v == "CONFIRMED":
        return "won"
    if v == "FAILED":
        if "fallback" in m or "roster full once" in m or "not needed" in m:
            return "invalidated fallback"
        if "cancel" in m:
            return "cancelled"
        return f"failed submission ({str(msg)[:80]})"
    return f"UNKNOWN (ledger last says {v or '?'})"


def dedup_ledger(
    rows: Sequence[Mapping[str, Any]], week_of: Callable[[str], int]
) -> List[Dict[str, Any]]:
    """Collapse retries: one group per league, waiver week and player.

    The week is the row's recorded ``week`` when present, else inferred from
    its timestamp (``week_of``; legacy rows). The player is the recorded
    ``add_id`` when present, so two same-name players stay apart; a legacy row
    without an id joins the one id-bearing group of that name, if there is
    exactly one. ``attempts`` counts submission events (ATTEMPT / POSTING
    rows); a group with none (a hand entry read back as PENDING) counts one.
    The final verdict, bid, drop, ``priority`` and ``model_bid`` are the last
    on file.
    """
    tagged = []
    for i, r in sorted(enumerate(rows), key=lambda x: (str(x[1]["ts"]), x[0])):
        week = r.get("week")
        week = int(week) if week is not None else week_of(str(r["ts"]))
        pid = str(r["add_id"]) if r.get("add_id") else None
        tagged.append((str(r["league"]), week, player_key(r.get("add")), pid, r))
    ids: Dict[Tuple[str, int, str], Set[str]] = {}
    for lg, wk, k, pid, _r in tagged:
        if pid:
            ids.setdefault((lg, wk, k), set()).add(pid)
    groups: Dict[Tuple[str, int, str, Optional[str]], Dict[str, Any]] = {}
    for lg, wk, k, pid, r in tagged:
        known = ids.get((lg, wk, k)) or set()
        if pid is None and len(known) == 1:
            pid = next(iter(known))
        gkey = (lg, wk, k, pid if len(known) > 1 else None)
        g = groups.setdefault(
            gkey,
            {
                "league": lg,
                "week": wk,
                "key": k,
                "add": r.get("add"),
                "add_id": None,
                "rows": 0,
                "submissions": 0,
                "bids_tried": [],
                "drops_tried": [],
                "first_ts": str(r["ts"]),
                "priority": None,
                "model_bid": None,
            },
        )
        g["rows"] += 1
        verdict = str(r.get("verdict") or "").upper()
        if verdict in ("ATTEMPT", "POSTING"):
            g["submissions"] += 1
        if r.get("add_id"):
            g["add_id"] = str(r["add_id"])
        for f in ("priority", "model_bid"):
            if r.get(f) is not None:
                g[f] = r[f]
        if r.get("bid") is not None and (
            not g["bids_tried"] or g["bids_tried"][-1] != r["bid"]
        ):
            g["bids_tried"].append(r["bid"])
        if r.get("drop") and (
            not g["drops_tried"] or g["drops_tried"][-1] != r["drop"]
        ):
            g["drops_tried"].append(r["drop"])
        g["final_verdict"] = verdict
        g["final_msg"] = str(r.get("msg") or "")
        g["last_ts"] = str(r["ts"])
    out = []
    for g in groups.values():
        g["attempts"] = g.pop("submissions") or 1
        g["bid"] = g["bids_tried"][-1] if g["bids_tried"] else None
        g["drop"] = g["drops_tried"][-1] if g["drops_tried"] else None
        g["result"] = ledger_result(g["final_verdict"], g["final_msg"])
        out.append(g)
    return sorted(
        out, key=lambda g: (g["league"], g["week"], g["key"], g["add_id"] or "")
    )


# ------------------------------------------------------------------ claims YAML

_CLAIM_LINE = re.compile(
    r"^(?P<lead>\s*#?\s*)-\s*(?P<body>\{.*?\})\s*(?:#\s*(?P<inline>.*))?$"
)
_FREEFORM = re.compile(r"^\s*#\s*(?P<league>[a-z_]+):\s*(?P<rest>\+.*)$")
_FREEFORM_ITEM = re.compile(
    r"\+\s*(?P<add>.+?)\s+\$(?P<bid>\d+)\s*"
    r"(?:\(no drop\)|drop\s+(?P<drop>.+?))?\s*(?:\(|$)"
)


def parse_claims_text(
    text: str, leagues: Sequence[str] = ("mantis", "la_liga", "feetball")
) -> List[Dict[str, Any]]:
    """Every claim a weekly claims YAML mentions, structured or in a comment.

    Structured lines are what ``waiver_claims.load_claims`` files. Commented
    ``- {league: ...}`` lines are claims kept out of the file: their status is
    ``not_filed`` or ``cancelled`` when the comment block above says so, else
    ``filed_by_hand`` (Feetball/Mantis claims entered on the site). Week 7's
    free-form ``league: + Name $N drop X`` lines are parsed the same way.

    Returns:
        ``{league, add, drop, bid, priority, commented, status, inline,
        context}`` in file order.
    """
    out: List[Dict[str, Any]] = []
    context: List[str] = []
    for line in text.splitlines():
        m = _CLAIM_LINE.match(line)
        if m and "league" in m.group("body"):
            try:
                body = yaml.safe_load(m.group("body"))
            except yaml.YAMLError:
                body = None
            if isinstance(body, dict) and body.get("league") in leagues:
                commented = "#" in m.group("lead")
                ctx = " ".join(context + [m.group("inline") or ""])
                status = "active"
                if commented:
                    up = ctx.upper()
                    status = (
                        "not_filed"
                        if "NOT FILED" in up
                        else "cancelled" if "CANCEL" in up else "filed_by_hand"
                    )
                out.append(
                    {
                        "league": body["league"],
                        "add": str(body.get("add")),
                        "drop": body.get("drop"),
                        "bid": body.get("bid"),
                        "priority": body.get("priority"),
                        "model_bid": body.get("model_bid"),
                        "edited_by": body.get("edited_by"),
                        "reason": body.get("reason"),
                        "commented": commented,
                        "status": status,
                        "inline": (m.group("inline") or "").strip(),
                        "context": " ".join(context).strip(),
                    }
                )
                context = []
                continue
        f = _FREEFORM.match(line)
        if f and f.group("league") in leagues:
            for prio, part in enumerate(f.group("rest").split("|"), start=1):
                item = _FREEFORM_ITEM.search(part.strip())
                if not item:
                    continue
                out.append(
                    {
                        "league": f.group("league"),
                        "add": item.group("add").strip(),
                        "drop": (item.group("drop") or "").strip() or None,
                        "bid": int(item.group("bid")),
                        "priority": prio,
                        "commented": True,
                        "status": "filed_by_hand",
                        "inline": "",
                        "context": "free-form comment",
                    }
                )
            continue
        stripped = line.strip()
        if stripped.startswith("#"):
            context.append(stripped.lstrip("#").strip())
        elif stripped.startswith("claims:"):
            context = []
    return out


def merge_structured_claims(
    parsed: Sequence[Mapping[str, Any]], structured: Optional[Sequence[Any]]
) -> List[Dict[str, Any]]:
    """Active claims from the validated loader, annotations from the comments.

    ``structured`` is ``waiver_claims.load_claims`` output (``Claim`` objects,
    any block or flow YAML style, with ``model_bid`` / ``edited_by`` /
    ``reason``); it replaces the line parser's ``active`` rows, which keep only
    their inline comment and context. ``None`` (the file did not validate)
    keeps the parser's rows. Commented claims always come from the parser.
    """
    if structured is None:
        return [dict(r) for r in parsed]
    notes = {
        (r["league"], player_key(r["add"])): r
        for r in parsed
        if r["status"] == "active"
    }
    out = [dict(r) for r in parsed if r["status"] != "active"]
    for c in structured:
        p = notes.get((c.league, player_key(c.add))) or {}
        out.append(
            {
                "league": c.league,
                "add": c.add,
                "drop": c.drop,
                "bid": c.bid,
                "priority": c.priority,
                "model_bid": c.model_bid,
                "edited_by": c.edited_by,
                "reason": c.reason,
                "commented": False,
                "status": "active",
                "inline": p.get("inline", ""),
                "context": p.get("context", ""),
            }
        )
    return out


_EDIT_WORDS = re.compile(
    r"deviation|raised|edited|\bedit\b|re-sized|resized|cut from|george's call|"
    r"request|not the model|moved ahead|re-?filed|not the emitted|instead|changed",
    re.I,
)


#: A comment line that opens a league's section: "La Liga: ...", "Feetball: ...".
_LEAGUE_HEAD = re.compile(r"^(mantis|la[ _]liga|feetball)\s*:", re.I)


def edit_notes(
    text: str, add: str, drop: Optional[str] = None, league: Optional[str] = None
) -> List[str]:
    """Sentences of the claims file that record a human edit to this claim.

    A sentence is attributed when it names the add's or the drop's surname (a
    defense by its nickname) and uses an edit word (raised, edited, deviation,
    George's call ...). Each league heading (``Feetball: ...``) starts a new
    block, even mid-comment, and a block headed by another league is not
    attributed to this ``league``'s claims. Nothing
    is inferred beyond that: an edit that names neither player stays
    unattributed.
    """
    names = {s for s in (_surname(add), _surname(drop)) if len(s) >= 3}
    if not names:
        return []
    blocks: List[str] = []
    cur: List[str] = []
    for line in text.splitlines():
        s = line.strip()
        if "#" not in s:
            if cur:
                blocks.append(" ".join(cur))
                cur = []
            continue
        if _CLAIM_LINE.match(line) and "league" in line:
            inline = line.split("}", 1)[-1]
            if cur:
                blocks.append(" ".join(cur))
                cur = []
            if "#" in inline:
                blocks.append(inline.split("#", 1)[1].strip())
            continue
        body = s.split("#", 1)[1].strip()
        if not body or body.upper().startswith("EDIT") or _LEAGUE_HEAD.match(body):
            if cur:
                blocks.append(" ".join(cur))
            cur = [body] if body else []
            continue
        cur.append(body)
    if cur:
        blocks.append(" ".join(cur))
    out: List[str] = []
    for block in blocks:
        named = _LEAGUE_HEAD.match(block)
        if league and named and named.group(1).lower().replace(" ", "_") != league:
            continue
        for sent in re.split(r"(?<=[.;])\s+", block):
            words = set(re.findall(r"[a-z]+", normalize_name(sent)))
            if names & words and _EDIT_WORDS.search(sent) and sent not in out:
                out.append(sent.strip())
    return out


# ------------------------------------------------------------- platforms


def _bid(t: Mapping[str, Any]) -> int:
    return int((t.get("settings") or {}).get("waiver_bid") or 0)


def _lost_to(ours: Optional[int], winner: Optional[int]) -> str:
    """Why a rival's win beat our claim, judged on the two bids.

    ``lost on tie`` (priority decided), ``lost to higher bid``, or, when the
    winner bid LESS, ``failed (rival won with a lower bid)``: not a price loss
    (our claim was invalid or processed after his), never called "higher".
    """
    if ours is None or winner is None:
        return "lost to higher bid"
    if int(winner) == int(ours):
        return "lost on tie"
    if int(winner) < int(ours):
        return "failed (rival won with a lower bid)"
    return "lost to higher bid"


def sleeper_claim_results(
    txs: Sequence[Mapping[str, Any]], me: int, week1_start: int
) -> List[Dict[str, Any]]:
    """Every waiver claim ``me`` made on Sleeper with what became of it.

    ``won``; ``lost to higher bid`` (a rival completed a claim on the player
    in the same run with a higher bid); ``lost on tie`` (the winning bid
    equalled ours, so waiver priority decided); ``invalidated fallback``
    (another of our claims in the run won with the same drop, or the roster
    filled); otherwise ``failed``
    with Sleeper's own note. ``rival_bids`` are the other teams' bids on the
    player in the same run (complete and failed). ``filed_ts`` is when the
    claim was created (``ts`` is when the run processed it).
    """
    mine = [
        t
        for t in txs
        if t.get("type") == "waiver"
        and me in (t.get("roster_ids") or [])
        and t.get("status") in ("complete", "failed")
        and t.get("adds")
        and t["status_updated"] >= week1_start
    ]
    out = []
    for t in sorted(
        mine, key=lambda t: (t["status_updated"], str(next(iter(t["adds"]))))
    ):
        pid = str(next(iter(t["adds"])))
        drops = [str(p) for p, r in (t.get("drops") or {}).items() if r == me]
        rivals = [
            x
            for x in txs
            if x.get("type") == "waiver"
            and pid in {str(p) for p in (x.get("adds") or {})}
            and abs(x["status_updated"] - t["status_updated"]) < sc.CONTEST_MS
            and me not in (x.get("roster_ids") or [])
        ]
        won_by = [x for x in rivals if x.get("status") == "complete"]
        note = str((t.get("metadata") or {}).get("notes") or "")
        same_run_wins = [
            x
            for x in mine
            if x is not t
            and x.get("status") == "complete"
            and abs(x["status_updated"] - t["status_updated"]) < sc.CONTEST_MS
        ]
        shares_drop = any(
            set(drops) & {str(p) for p, r in (x.get("drops") or {}).items() if r == me}
            for x in same_run_wins
        )
        low = note.lower()
        winner = _bid(won_by[0]) if won_by else None
        # Sleeper's own note is definitive; the drop/roster inference comes
        # before reading a rival's win as a price loss
        if t["status"] == "complete":
            result = "won"
        elif "claimed by another" in low:
            result = _lost_to(_bid(t), winner)
        elif shares_drop or (same_run_wins and "roster" in low):
            result = "invalidated fallback"
        elif won_by:
            result = _lost_to(_bid(t), winner)
        else:
            result = f"failed ({note[:60]})" if note else "failed"
        out.append(
            {
                "add": pid,
                "drop": drops[0] if drops else None,
                "bid": _bid(t),
                "week": sc.nfl_week(t["status_updated"], week1_start),
                "ts": t["status_updated"],
                "filed_ts": t.get("created"),
                "priority": (t.get("settings") or {}).get("priority"),
                "result": result,
                "note": note,
                "rival_bids": sorted((_bid(x) for x in rivals), reverse=True),
                "winner_bid": _bid(won_by[0]) if won_by else None,
            }
        )
    return out


def espn_claim_results(
    transactions: Sequence[Mapping[str, Any]], my_team_id: int, week1_start: int
) -> List[Dict[str, Any]]:
    """Our ESPN waiver claims with outcomes, from ``mTransactions2`` rows.

    A claim (``EXECUTE``) resolves through the ``PROCESS``/``CANCEL`` row that
    points back at it. Definitive statuses decide first:
    ``FAILED_PLAYERALREADYDROPPED`` (our drop was already used) is an
    invalidated fallback, ``FAILED_AUCTIONBUDGETEXCEEDED`` a failure.
    ``FAILED_INVALIDPLAYERSOURCE`` (the player was no longer free) is a loss
    when a rival's claim on him executed, judged on the bids (a tie or a lower
    winning bid is never "lost to higher bid"), else an invalidated fallback
    when another of our claims in the run used the same drop. ESPN shows every
    team's processed claims, so ``rival_bids`` are complete for processed runs.
    Player ids are returned as strings (``add`` / ``drop``).
    """
    by_id: Dict[str, Mapping[str, Any]] = {}
    for t in transactions:
        by_id.setdefault(str(t.get("id")), t)
    outcome: Dict[str, Mapping[str, Any]] = {}
    for t in by_id.values():
        rel = t.get("relatedTransactionId")
        if rel and t.get("executionType") in ("PROCESS", "CANCEL"):
            outcome[str(rel)] = t
    processed = [
        t
        for t in by_id.values()
        if t.get("type") == "WAIVER" and t.get("executionType") == "PROCESS"
    ]

    def items(t: Mapping[str, Any], kind: str) -> List[str]:
        return [
            str(i.get("playerId"))
            for i in t.get("items") or []
            if i.get("type") == kind
        ]

    claims = [
        t
        for t in by_id.values()
        if t.get("type") == "WAIVER"
        and t.get("executionType") == "EXECUTE"
        and t.get("teamId") == my_team_id
    ]
    mine_done = {
        str(t.get("relatedTransactionId")): t
        for t in processed
        if t.get("teamId") == my_team_id and t.get("status") == "EXECUTED"
    }
    out = []
    for t in sorted(
        claims, key=lambda t: (t.get("proposedDate") or 0, str(t.get("id")))
    ):
        adds, drops = items(t, "ADD"), items(t, "DROP")
        res = outcome.get(str(t.get("id")))
        status = str(res.get("status")) if res else "PENDING"
        when = int(
            (res or {}).get("processDate")
            or (res or {}).get("proposedDate")
            or t.get("proposedDate")
            or 0
        )
        pid = adds[0] if adds else ""
        rivals = [
            p
            for p in processed
            if p.get("teamId") != my_team_id
            and pid in items(p, "ADD")
            and abs(int(p.get("processDate") or 0) - when) < sc.CONTEST_MS
        ]
        won_by = [p for p in rivals if p.get("status") == "EXECUTED"]
        if status == "EXECUTED":
            result = "won"
        elif status == "CANCELED":
            result = "cancelled"
        elif status == "PENDING":
            result = "UNKNOWN (still pending on ESPN)"
        elif status == "FAILED_PLAYERALREADYDROPPED":
            # definitive: our drop was already gone (our own claim used it)
            result = "invalidated fallback"
        elif status == "FAILED_AUCTIONBUDGETEXCEEDED":
            result = "failed (budget exceeded)"
        elif won_by:
            # FAILED_INVALIDPLAYERSOURCE: the player was no longer free, a
            # rival's claim took him; the bids say whether price decided it
            result = _lost_to(t.get("bidAmount"), won_by[0].get("bidAmount"))
        elif drops and any(
            set(drops) & set(items(x, "DROP"))
            and abs(int(x.get("processDate") or 0) - when) < sc.CONTEST_MS
            for k, x in mine_done.items()
            if k != str(t.get("id"))
        ):
            result = "invalidated fallback"
        else:
            result = f"failed ({status})"
        out.append(
            {
                "add": pid,
                "drop": drops[0] if drops else None,
                "bid": t.get("bidAmount"),
                # the run that processed it (a Monday-night claim runs next week)
                "week": sc.nfl_week(when, week1_start),
                "ts": int(t.get("proposedDate") or 0),
                "filed_ts": int(t.get("proposedDate") or 0) or None,
                "priority": None,
                "result": result,
                "note": status,
                "rival_bids": sorted(
                    (int(p.get("bidAmount") or 0) for p in rivals), reverse=True
                ),
                "winner_bid": int(won_by[0].get("bidAmount") or 0) if won_by else None,
            }
        )
    return out


#: ESPN trade rows that move no player.
_NOT_A_TRADE = ("TRADE_DECLINE", "TRADE_PROPOSAL", "TRADE_VETO", "TRADE_ERROR")


def espn_moves_as_sleeper(
    transactions: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Executed ESPN adds/drops/trades in Sleeper's transaction shape.

    Includes standalone drops (executed ``ROSTER`` rows with ``DROP`` items);
    lineup-only ``ROSTER`` rows carry no ADD/DROP item and are skipped.

    So :func:`roster_at` / :func:`src.waiver_scorecard.rostered_at` can walk an
    ESPN league back to a past date exactly as they do a Sleeper one.
    """
    by_id: Dict[str, Mapping[str, Any]] = {}
    for t in transactions:
        by_id.setdefault(str(t.get("id")), t)
    out = []
    for t in by_id.values():
        if t.get("status") != "EXECUTED":
            continue
        kind = str(t.get("type"))
        if kind == "WAIVER" and t.get("executionType") != "PROCESS":
            continue
        trade = kind.startswith("TRADE") and kind not in _NOT_A_TRADE
        # ROSTER rows are lineup moves plus standalone drops; only ADD/DROP
        # items below change ownership, so LINEUP items fall through
        if kind not in ("WAIVER", "FREEAGENT", "ROSTER") and not trade:
            continue
        adds: Dict[str, int] = {}
        drops: Dict[str, int] = {}
        for i in t.get("items") or []:
            pid = str(i.get("playerId"))
            if i.get("type") == "ADD" or (
                i.get("type") == "TRADE" and i.get("toTeamId")
            ):
                adds[pid] = i.get("toTeamId")
            if i.get("type") == "DROP" or (
                i.get("type") == "TRADE" and i.get("fromTeamId")
            ):
                drops[pid] = i.get("fromTeamId")
        if adds or drops:
            out.append(
                {
                    "status": "complete",
                    "status_updated": int(
                        t.get("processDate") or t.get("proposedDate") or 0
                    ),
                    "adds": adds,
                    "drops": drops,
                }
            )
    return sorted(out, key=lambda t: t["status_updated"])


def roster_at(
    rosters_now: Mapping[Any, Iterable[str]],
    txs: Sequence[Mapping[str, Any]],
    when_ms: int,
    team: Any,
) -> Set[str]:
    """One team's roster at ``when_ms`` (today's roster with later moves undone)."""
    own = [
        {
            **t,
            "adds": {p: r for p, r in (t.get("adds") or {}).items() if r == team},
            "drops": {p: r for p, r in (t.get("drops") or {}).items() if r == team},
        }
        for t in txs
    ]
    return sc.rostered_at({team: list(rosters_now.get(team) or [])}, own, when_ms)


# ------------------------------------------------------------- linking


def _rec_lookup(record: Optional[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    out: Dict[str, Mapping[str, Any]] = {}
    for c in (record or {}).get("candidates") or []:
        k = player_key(c.get("name"))
        # targets first, then the best rank: the line the report led with
        prev = out.get(k)
        rank = (c.get("list") != "targets", c.get("rank") or 999)
        if prev is None or rank < (
            prev.get("list") != "targets",
            prev.get("rank") or 999,
        ):
            out[k] = c
    return out


def bid_grade(
    bid: Optional[int],
    result: str,
    winner_bid: Optional[int],
    rival_max: Optional[int],
    floor: int = 0,
) -> str:
    """Would this bid have won the observed waiver contest, and what did it overpay.

    Call it only for a waiver claim whose rival bids were observed (a complete
    site log); a free-agent add or an unobservable contest has no price.

    Args:
        bid: The bid to judge (submitted or model).
        result: The claim's outcome (``won`` / ``lost to higher bid`` /
            ``lost on tie``).
        winner_bid: The winning rival's bid when we lost.
        rival_max: The highest rival bid in the run when we won; None when no
            rival bid (then the league's minimum bid, ``floor``, cleared it).
        floor: The league's minimum bid.

    Returns:
        ``would win`` / ``would tie (priority decides)`` / ``would lose ...``
        for a lost claim; ``overpay $X`` / ``at clearing`` / ``tie ...`` /
        ``would lose ...`` for a won one; ``""`` when nothing can be said.
        A tie is never called a win or a loss: waiver priority decides it and
        the replay does not know the priority order.
    """
    if bid is None:
        return ""
    bid = int(bid)
    if result.startswith("lost"):
        if winner_bid is None:
            return ""
        if bid > winner_bid:
            return "would win"
        if bid == winner_bid:
            return "would tie (priority decides)"
        return f"would lose (winner ${winner_bid})"
    if not result.startswith("won"):
        return ""
    if rival_max is None:
        over = bid - int(floor)
        if over < 0:
            return f"would lose (minimum ${floor})"
        return f"overpay ${over}" if over > 0 else "at clearing"
    if bid > rival_max:
        over = bid - (rival_max + 1)
        return f"overpay ${over}" if over > 0 else "at clearing"
    if bid == rival_max:
        return f"tie with rival ${rival_max} (priority decides)"
    return f"would lose (rival bid ${rival_max})"


#: Where a model bid can come from and still be graded: advice that existed
#: before the waiver run. A reconstruction's bid is shown, never graded.
GRADEABLE_MODEL_SOURCES = ("record (archived)", "claims YAML", "ledger")


def grade_decision(
    row: Mapping[str, Any], rivals_observed: bool, floor: int = 0
) -> Dict[str, str]:
    """``model_bid_grade`` / ``submitted_bid_grade`` for one decision row.

    A price exists only for a waiver contest whose rival bids the site log
    shows in full (``rivals_observed`` and a site claim): never a free-agent
    add, never a site whose claims cannot be read. The submitted bid is the
    site's, else the ledger's, else the agreed one.
    """
    res = str(row.get("result") or "")
    priced = (
        rivals_observed
        and row.get("platform_bid") is not None
        and res.startswith(("won", "lost"))
        and not res.startswith("won (free")
    )
    if not priced:
        return {"model_bid_grade": "", "submitted_bid_grade": ""}
    rivals = [int(x) for x in str(row.get("rival_bids") or "").split("/") if x]

    def grade(bid: Optional[int]) -> str:
        return bid_grade(
            bid, res, row.get("winner_bid"), max(rivals) if rivals else None, floor
        )

    submitted = next(
        (
            row.get(k)
            for k in ("platform_bid", "ledger_bid", "agreed_bid")
            if row.get(k) is not None
        ),
        None,
    )
    model = (
        grade(row.get("model_bid"))
        if row.get("model_bid_source") in GRADEABLE_MODEL_SOURCES
        else ""
    )
    return {"model_bid_grade": model, "submitted_bid_grade": grade(submitted)}


def link_decisions(
    league: str,
    week: int,
    yaml_claims: Sequence[Mapping[str, Any]],
    ledger_groups: Sequence[Mapping[str, Any]],
    platform: Optional[Sequence[Mapping[str, Any]]],
    record: Optional[Mapping[str, Any]],
    name_of: Callable[[str], str] = lambda x: x,
    records: Sequence[Mapping[str, Any]] = (),
) -> List[Dict[str, Any]]:
    """One row per add for a league-week, joining every source by player key.

    Args:
        yaml_claims: :func:`parse_claims_text` rows for this league-week, with
            ``edit_notes`` attached.
        ledger_groups: :func:`dedup_ledger` groups for this league-week.
        platform: Site claim results (:func:`sleeper_claim_results` /
            :func:`espn_claim_results`) with ``add`` already a display name,
            or None when the site's history is unknown.
        record: The week's record for rows with no known filing time (the
            last archived one, else the last reconstruction), with ``file``,
            ``generated_at``, ``source`` (archived/reconstruction) and
            ``candidates``; None when no record exists.
        name_of: Display name for a platform id.
        records: Every record for the league-week. A claim with a known
            filing time (site ``filed_ts`` or the ledger's first row) is
            linked to the last of these written BEFORE it was filed; when
            none was, its recommendation is unknown. Empty: use ``record``.

    Returns:
        Rows with the recommendation, human edit, submission and result kept
        in separate columns. Names a pre-deadline record recommended
        (STARTS / BENCH+ targets) that nobody claimed are ``passed`` when the
        site's filings are observable (``platform`` not None), else
        ``not observed``. ``model_bid`` comes from the linked record, else
        from the claims YAML's ``model_bid`` (``model_bid_source`` says which).
    """
    rec = _rec_lookup(record)
    rows: Dict[str, Dict[str, Any]] = {}

    # Players are joined by name unless one name carries two site ids this
    # week (two Josh Allens): then each id gets its own row and an id-less
    # source for that name stays apart instead of being guessed onto one.
    ids: Dict[str, Set[str]] = {}
    for c in yaml_claims:
        if c.get("add_id"):
            ids.setdefault(player_key(c["add"]), set()).add(str(c["add_id"]))
    for g in ledger_groups:
        if g.get("add_id"):
            ids.setdefault(g["key"], set()).add(str(g["add_id"]))
    for p in platform or []:
        ids.setdefault(player_key(name_of(str(p["add"]))), set()).add(str(p["add"]))

    def rkey(name_key: str, pid: Optional[Any]) -> str:
        if len(ids.get(name_key) or ()) > 1 and pid:
            return f"{name_key}#{pid}"
        return name_key

    def row(key: str, name: str, pid: Optional[Any] = None) -> Dict[str, Any]:
        return rows.setdefault(
            rkey(key, pid),
            {
                "league": league,
                "week": week,
                "add": name,
                "add_key": key,
                "add_id": str(pid) if pid else "",
                "priority": None,
                "yaml_status": "",
                "agreed_bid": None,
                "agreed_drop": None,
                "edit_notes": "",
                "yaml_variants": "",
                "ledger_attempts": 0,
                "ledger_rows": 0,
                "ledger_final": "",
                "ledger_bid": None,
                "ledger_drop": None,
                "ledger_bids_tried": "",
                "platform_bid": None,
                "platform_drop": None,
                "result": "",
                "result_detail": "",
                "rival_bids": "",
                "winner_bid": None,
                "yaml_model_bid": None,
                "_model_bid_from": "",
                "edited_by": "",
                "edit_reason": "",
                "_filed_ms": None,
            },
        )

    def filed(r: Dict[str, Any], ms: Optional[int]) -> None:
        if ms is not None and (r["_filed_ms"] is None or ms < r["_filed_ms"]):
            r["_filed_ms"] = int(ms)

    for c in sorted(
        yaml_claims, key=lambda c: (c.get("commented", False), c.get("priority") or 99)
    ):
        r = row(player_key(c["add"]), str(c["add"]), c.get("add_id"))
        variant = f"{c.get('status')}: bid {c.get('bid')} drop {c.get('drop')}"
        if r["yaml_status"]:  # a second line for the same add (re-filed, not filed)
            r["yaml_variants"] = "; ".join(filter(None, [r["yaml_variants"], variant]))
            continue
        r.update(
            priority=c.get("priority"),
            yaml_status=c.get("status"),
            agreed_bid=c.get("bid"),
            agreed_drop=c.get("drop"),
            edit_notes=" | ".join(c.get("edit_notes") or []),
            yaml_model_bid=c.get("model_bid"),
            _model_bid_from="claims YAML" if c.get("model_bid") is not None else "",
            edited_by=c.get("edited_by") or "",
            edit_reason=c.get("reason") or "",
        )
    for g in ledger_groups:
        r = row(g["key"], str(g["add"]), g.get("add_id"))
        if r["priority"] is None:
            r["priority"] = g.get("priority")
        r.update(
            ledger_attempts=g["attempts"],
            ledger_rows=g["rows"],
            ledger_final=f"{g['final_verdict']}: {g['final_msg'][:90]}",
            ledger_bid=g["bid"],
            ledger_drop=g["drop"],
            ledger_bids_tried="/".join(str(b) for b in g["bids_tried"]),
            result=g["result"],
            result_detail="ledger",
        )
        if g.get("model_bid") is not None and r["yaml_model_bid"] is None:
            r["yaml_model_bid"] = g["model_bid"]
            r["_model_bid_from"] = "ledger"
        filed(r, ledger_ms(g["first_ts"]) if g.get("first_ts") else None)

    def standing(p: Mapping[str, Any]) -> Tuple[int, int, int]:
        """Which of several claims on one player in a week speaks for the row:
        a win, else a live claim with the highest bid, a cancelled one last."""
        res = str(p.get("result") or "")
        tier = 0 if res.startswith("won") else 2 if res == "cancelled" else 1
        return tier, -int(p.get("bid") or 0), -int(p.get("ts") or 0)

    by_player: Dict[str, List[Mapping[str, Any]]] = {}
    for p in platform or []:
        k = player_key(name_of(str(p["add"])))
        by_player.setdefault(rkey(k, str(p["add"])), []).append(p)
    for pkey in sorted(by_player):
        claims = sorted(by_player[pkey], key=standing)
        p = claims[0]
        name = name_of(str(p["add"]))
        r = row(player_key(name), name, str(p["add"]))
        others = "".join(
            f"; other claim {o['result']} at ${o.get('bid')}" for o in claims[1:]
        )
        r.update(
            platform_bid=p.get("bid"),
            platform_drop=name_of(str(p["drop"])) if p.get("drop") else None,
            result=p["result"],
            result_detail=f"platform: {p.get('note') or ''}".strip() + others,
            rival_bids="/".join(str(b) for b in p.get("rival_bids") or []),
            winner_bid=p.get("winner_bid"),
        )
        if r["priority"] is None:
            r["priority"] = p.get("priority")
        for o in claims:
            filed(r, o.get("filed_ts"))
    for r in rows.values():
        if (
            platform is not None
            and r["platform_bid"] is None
            and r["yaml_status"] in ("active", "filed_by_hand")
            and (not r["result"] or r["result"].startswith("UNKNOWN"))
        ):
            r["result_detail"] = "; ".join(
                filter(None, [r["result_detail"], r["result"] or ""])
            )
            r["result"] = "no site record"
            r[
                "result_detail"
            ] += " (complete site log: never filed, or withdrawn before processing)"
        if not r["result"]:
            if r["yaml_status"] in ("not_filed", "cancelled"):
                r["result"] = (
                    "cancelled" if r["yaml_status"] == "cancelled" else "not filed"
                )
                r["result_detail"] = "claims YAML comment"
            else:
                r["result"] = "UNKNOWN"
                r["result_detail"] = "no ledger row or site outcome"
    if record and record.get("source") == "archived":
        named = {r["add_key"] for r in rows.values()}
        for key, c in rec.items():
            if (
                key not in named
                and c.get("list") == "targets"
                and c.get("verdict") in RECOMMEND_VERDICTS
                and (c.get("rank") or 999) <= RECOMMEND_TOP
            ):
                r = row(key, str(c.get("name")))
                if platform is None:
                    r["result"] = "not observed"
                    r["result_detail"] = (
                        "recommended in the archived record; this site's "
                        "filings are not observable, so no pass is inferred"
                    )
                else:
                    r["result"] = "passed"
                    r["result_detail"] = (
                        "recommended in the archived record, not claimed"
                    )
    by_time = sorted(records, key=lambda x: iso_to_ms(str(x["generated_at"])))
    lookups: Dict[str, Dict[str, Mapping[str, Any]]] = {}
    out = []
    for r in rows.values():
        key = r["add_key"]
        when = r.pop("_filed_ms")
        bid_from = r.pop("_model_bid_from", "")
        chosen, why = record, ""
        if when is not None and by_time:
            before = [x for x in by_time if iso_to_ms(str(x["generated_at"])) < when]
            chosen = before[-1] if before else None
            why = "" if before else "none (no report before the claim was filed)"
        if chosen is not None and chosen.get("file") not in lookups:
            lookups[chosen.get("file")] = _rec_lookup(chosen)
        c = lookups.get(chosen.get("file")).get(key) if chosen is not None else None
        priced = c if c and c.get("bid") is not None else None
        r.update(
            claim_filed_at=ms_to_iso(when),
            rec_source=(chosen or {}).get("source", "none") if c else (why or "none"),
            record_file=(chosen or {}).get("file", "") if c else "",
            record_generated_at=(chosen or {}).get("generated_at", "") if c else "",
            rec_list=c.get("list") if c else "",
            rec_rank=c.get("rank") if c else None,
            rec_score=c.get("score") if c else None,
            rec_gain4=c.get("gain4") if c else None,
            rec_verdict=c.get("verdict") if c else "",
            # the record's bid when it priced the player, else the one the
            # claims file / ledger carried from the report that priced it
            model_bid=priced["bid"] if priced else r["yaml_model_bid"],
            model_bid_source=(
                f"record ({chosen.get('source')})" if priced else bid_from
            ),
            model_bid_reason=(priced.get("bid_reason") if priced else r["edit_reason"]),
        )
        out.append(r)
    return sorted(
        out,
        key=lambda r: (
            r["priority"] if r["priority"] is not None else 99,
            r["add_key"],
            r["add_id"],
        ),
    )


# ------------------------------------------------------------- hindsight


def _lineup_points(
    roster: Sequence[Mapping[str, Any]],
    pts: Callable[[str, int], float],
    week: int,
    slots: Sequence[str],
) -> float:
    players = [
        {
            "player_name": p["key"],
            "position": p["position"],
            "projected_points": pts(p["key"], week),
        }
        for p in roster
    ]
    lineup = optimal_lineup(players, roster_positions=list(slots))
    return sum(
        float(p["projected_points"]) for grp in lineup["starters"].values() for p in grp
    )


def hindsight_gain(
    roster: Sequence[Mapping[str, Any]],
    cand: Mapping[str, Any],
    pts: Callable[[str, int], float],
    weeks: Sequence[int],
    slots: Sequence[str],
) -> float:
    """Best legal lineup's ACTUAL points with ``cand`` added minus without.

    A hindsight upper bound, never a feature: the lineup is chosen knowing
    the scores, the roster is frozen at the cutoff and no drop is charged.
    """
    with_c = list(roster) + [dict(cand)]
    total = 0.0
    for w in weeks:
        total += _lineup_points(with_c, pts, w, slots) - _lineup_points(
            roster, pts, w, slots
        )
    return round(total, 2)


STAGES = (
    "availability",
    "news",
    "projection",
    "shortlist",
    "ranking",
    "drop choice",
    "pricing",
    "submission",
)


def first_failure(facts: Mapping[str, Any]) -> Tuple[str, str]:
    """The first stage a missed free agent fell out at, with the evidence.

    Order: availability, news, projection, shortlist, ranking, drop choice,
    pricing, submission. A claim we filed means the early stages passed, so a
    lost or failed claim is read off the site/ledger first. ``news`` fails
    only when no dated article existed AND the projection did not carry the
    player (rank > ``PROJ_TOP_K``); with an article it is the projection
    that failed. Without an archived record the stages after projection are
    UNKNOWN. ``ranking`` covers a listed name below ``RECOMMEND_TOP`` or with
    a non-recommending verdict; ``drop choice`` covers a recommended name
    nobody claimed (the record cannot say whether a drop or a human pass
    stopped it).

    Args:
        facts: ``available`` (True/False/None), ``claim_result``,
            ``n_news``, ``proj_known``, ``proj_rank``, ``in_record``
            (True/False/None = no archived record), ``rec_rank``,
            ``rec_verdict``, ``our_bid``, ``winner_bid``,
            ``filings_observed`` (False: the site's claims cannot be read, so
            an unclaimed recommendation is UNKNOWN, not a drop choice),
            ``in_report_pool`` (False: free, but the report never scored him).
    """
    avail = facts.get("available")
    if avail is None:
        return "availability", "UNKNOWN: pool at the cutoff not knowable"
    if avail is False:
        return "availability", "not a free agent at the cutoff"
    res = str(facts.get("claim_result") or "")
    if res == "lost on tie":
        return "pricing", (
            f"tied at ${facts.get('our_bid')}, lost on waiver priority "
            "(counterfactual uncertain: one more dollar may or may not have won)"
        )
    if res.startswith("lost"):
        return "pricing", (
            f"bid ${facts.get('our_bid')} vs winner ${facts.get('winner_bid')}"
        )
    if res.startswith("failed submission") or res.startswith("failed"):
        detail = res
        if "position" in res.lower() or "roster" in res.lower():
            return "drop choice", detail
        return "submission", detail
    if res == "invalidated fallback":
        return "ranking", "filed as a fallback; the primary landed"
    if res in ("cancelled", "not filed"):
        return "drop choice", f"claim {res} by a human decision"
    n_news = facts.get("n_news")
    if not facts.get("proj_known"):
        return (
            "UNKNOWN (no point-in-time projection)",
            f"{n_news if n_news is not None else '?'} article(s) before the cutoff",
        )
    rank = facts.get("proj_rank")
    if rank is None or rank > PROJ_TOP_K:
        where = "unprojected" if rank is None else f"projection rank {rank} at position"
        if facts.get("in_report_pool") is False:
            # free by the roster history, never scored by the report
            where += " (absent from the report's scoring pool)"
        if not n_news:
            return "news", f"no dated article before the cutoff; {where}"
        return "projection", f"{n_news} article(s) before the cutoff; {where}"
    in_rec = facts.get("in_record")
    if in_rec is None:
        return "UNKNOWN (no archived record)", f"projection rank {rank} at position"
    if not in_rec:
        return "shortlist", f"projection rank {rank}, absent from the archived record"
    if (
        facts.get("rec_verdict") not in RECOMMEND_VERDICTS
        or (facts.get("rec_rank") or 999) > RECOMMEND_TOP
    ):
        return "ranking", (
            f"record rank {facts.get('rec_rank')}, verdict {facts.get('rec_verdict')}"
        )
    if facts.get("filings_observed") is False:
        return "UNKNOWN (filing not observed)", (
            f"recommended (rank {facts.get('rec_rank')}, "
            f"{facts.get('rec_verdict')}); the site's claims are not observable"
        )
    return "drop choice", (
        f"recommended (rank {facts.get('rec_rank')}, "
        f"{facts.get('rec_verdict')}), not claimed"
    )
