"""Shared read-only league decision result: identity, provenance, verdicts.

My Week, ``/waivers?horizon=week`` and the Advisor's ``/decision`` lookup
all answer from one weekly result per league (built in
``web/api/routers/sleeper_user.py``). This module holds the pieces that are
independent of Sleeper I/O:

- :func:`build_basis` — the result's key (league, roster snapshot, scoring,
  season, week, board file) plus source, missing inputs and fallback reason;
- :data:`PLATFORM_CAPABILITIES` — what the site can read per platform, with
  unsupported features stated, and rival demand marked unknown (never zero);
- :func:`bid_guidance` — honest "no calibrated bid" until a bid model exists;
- :func:`player_verdict` — "would he start for me?" from the same result.

Read-only: nothing here files claims or sets lineups.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.roster_optimizer import optimal_lineup
from src.sleeper_player_map import normalize_name

from ..models.league_decision import (
    BidGuidance,
    DecisionBasis,
    PlatformCapabilities,
    PlatformCapability,
    PlayerVerdict,
)

#: How the web answer is derived. Not the CLI's lineup rule
#: (``src/lineup_setter.py`` blends Sleeper's projection and swaps by
#: P(bench outscores starter)); the web has always used this one.
WEEKLY_DECISION_RULE = (
    "Optimal lineup by league-scored GIQ weekly projection over the active "
    "roster (taxi and reserve excluded); free agents ranked by the same "
    "projection. A free agent would start when the optimal lineup with him "
    "added (FLEX and SUPER_FLEX included) uses him."
)

#: Injury designations that mean the player cannot play this week (Sleeper
#: writes suspensions as ``Sus``). Shared with the My Week ``is_out`` flag.
OUT_STATUSES = frozenset({"OUT", "IR", "PUP", "NFI", "SUS", "SUSPENDED"})
#: A start verdict also needs more than Doubtful odds (6.5% play, per
#: ``src/lineup_setter.P_PLAYS_DOUBTFUL``).
CANNOT_START_STATUSES = OUT_STATUSES | {"DOUBTFUL"}

_ROSTER_SLOT_LABELS = {"taxi": "taxi squad", "reserve": "reserve (IR) list"}

_BOARD_TS_RE = re.compile(r"_(\d{8})_(\d{6})\.parquet$")


def _short_hash(payload: Any) -> str:
    """Return a 12-hex-char SHA-1 of ``payload`` serialised canonically."""
    blob = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:12]


def scoring_hash(scoring_settings: Mapping[str, Any]) -> str:
    """Hash of the league's scoring settings (order-independent)."""
    return _short_hash(dict(scoring_settings or {}))


def roster_snapshot(rosters: Iterable[Mapping[str, Any]]) -> str:
    """Hash of every roster's players and set starters.

    The free-agent pool depends on all rosters, not only the user's, so the
    snapshot covers the whole league.
    """
    rows: List[Tuple[str, List[str], List[str]]] = []
    for r in rosters or []:
        if not isinstance(r, Mapping):
            continue
        rows.append(
            (
                str(r.get("roster_id") or r.get("owner_id") or ""),
                sorted(str(p) for p in (r.get("players") or []) if p),
                [str(p) for p in (r.get("starters") or []) if p],
            )
        )
    rows.sort()
    return _short_hash(rows)


def board_timestamp(board_file: Optional[str]) -> Optional[str]:
    """``projections_half_ppr_20261215_093000.parquet`` -> ``2026-12-15T09:30:00``."""
    if not board_file:
        return None
    m = _BOARD_TS_RE.search(board_file)
    if not m:
        return None
    d, t = m.group(1), m.group(2)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:{t[2:4]}:{t[4:]}"


def build_basis(
    *,
    league_id: str,
    user_id: str,
    season: int,
    week: Optional[int],
    scoring_settings: Mapping[str, Any],
    scoring_format_label: str,
    rosters: Sequence[Mapping[str, Any]],
    board_file: Optional[str],
    source: str,
    missing_inputs: Optional[List[str]] = None,
    fallback_reason: Optional[str] = None,
    platform: str = "sleeper",
) -> DecisionBasis:
    """Assemble the identity + provenance of one weekly decision result."""
    s_hash = scoring_hash(scoring_settings)
    r_snap = roster_snapshot(rosters)
    # user_id is in the key: upgrade annotations depend on the user's lineup.
    key = _short_hash(
        [platform, league_id, user_id, season, week, s_hash, r_snap, board_file]
    )
    return DecisionBasis(
        key=key,
        platform=platform,
        league_id=league_id,
        season=season,
        week=week,
        scoring_format_label=scoring_format_label,
        scoring_hash=s_hash,
        roster_snapshot=r_snap,
        source=source,
        decision_rule=WEEKLY_DECISION_RULE if source == "weekly_board" else "",
        board_file=board_file,
        data_timestamp=board_timestamp(board_file),
        missing_inputs=list(missing_inputs or []),
        fallback_reason=fallback_reason,
    )


# ---------------------------------------------------------------------------
# Platform capabilities (what this site reads today; it never writes)
# ---------------------------------------------------------------------------

_UNKNOWN_DEMAND = (
    "Rival demand for a given player (who else claims him, what they bid) is "
    "not modelled, so it is unknown — never read as zero competition."
)
_NO_WRITES = "Read-only: the site never sets lineups or files claims."

PLATFORM_CAPABILITIES: Dict[str, List[PlatformCapability]] = {
    "sleeper": [
        PlatformCapability(
            feature="roster_import",
            status="supported",
            detail="Every roster in the league and the lineup you set, from Sleeper's public API.",
        ),
        PlatformCapability(
            feature="free_agent_pool",
            status="partial",
            detail=(
                "Derived: Sleeper's player list minus every rostered player in the "
                "league. Players still on waivers are not told apart from free agents."
            ),
        ),
        PlatformCapability(
            feature="weekly_decisions",
            status="supported",
            detail="My Week lineup and weekly waiver targets under league scoring.",
        ),
        PlatformCapability(
            feature="transaction_history",
            status="partial",
            detail=(
                "The waivers page reads this season's Sleeper transactions to "
                "show the room's winning bids. The read is time-limited, so it "
                "can be missing; rival claims on one player are not modelled."
            ),
        ),
        PlatformCapability(
            feature="faab_budgets",
            status="supported",
            detail="Remaining FAAB per team, from Sleeper's roster settings.",
        ),
        PlatformCapability(
            feature="competition_demand", status="unknown", detail=_UNKNOWN_DEMAND
        ),
        PlatformCapability(
            feature="bid_recommendation",
            status="unsupported",
            detail="No calibrated FAAB bid model is available on the site.",
        ),
        PlatformCapability(feature="writes", status="unsupported", detail=_NO_WRITES),
    ],
    "espn": [
        PlatformCapability(
            feature="roster_import",
            status="supported",
            detail=(
                "League import: settings, teams and full rosters "
                "(private leagues need cookies)."
            ),
        ),
        PlatformCapability(
            feature="free_agent_pool",
            status="unsupported",
            detail="No verified free-agent pool on the site.",
        ),
        PlatformCapability(
            feature="weekly_decisions",
            status="unsupported",
            detail="My Week and weekly waiver targets are Sleeper-only on the site.",
        ),
        PlatformCapability(
            feature="transaction_history",
            status="unsupported",
            detail="Not loaded.",
        ),
        PlatformCapability(
            feature="competition_demand", status="unknown", detail=_UNKNOWN_DEMAND
        ),
        PlatformCapability(
            feature="bid_recommendation",
            status="unsupported",
            detail="No calibrated FAAB bid model is available on the site.",
        ),
        PlatformCapability(feature="writes", status="unsupported", detail=_NO_WRITES),
    ],
    "yahoo": [
        PlatformCapability(
            feature="roster_import",
            status="partial",
            detail="Teams and rosters through the site owner's read-only Yahoo grant only.",
        ),
        PlatformCapability(
            feature="free_agent_pool",
            status="unsupported",
            detail="No verified free-agent pool on the site.",
        ),
        PlatformCapability(
            feature="weekly_decisions",
            status="unsupported",
            detail="My Week and weekly waiver targets are Sleeper-only on the site.",
        ),
        PlatformCapability(
            feature="transaction_history",
            status="unsupported",
            detail="Not loaded.",
        ),
        PlatformCapability(
            feature="competition_demand", status="unknown", detail=_UNKNOWN_DEMAND
        ),
        PlatformCapability(
            feature="bid_recommendation",
            status="unsupported",
            detail="No calibrated FAAB bid model is available on the site.",
        ),
        PlatformCapability(
            feature="writes",
            status="unsupported",
            detail="Yahoo's API is read-only; the site never files moves.",
        ),
    ],
}


def capabilities_for(platform: str) -> PlatformCapabilities:
    """Capabilities of one platform; raises ``KeyError`` for unknown ones."""
    key = platform.strip().lower()
    return PlatformCapabilities(platform=key, capabilities=PLATFORM_CAPABILITIES[key])


def bid_guidance() -> BidGuidance:
    """No calibrated bid model exists for the site: say so, never guess."""
    return BidGuidance(
        available=False,
        amount=None,
        reason=(
            "No calibrated FAAB bid is available, so no amount is recommended. "
            "The waivers page shows every team's remaining FAAB and the room's "
            "past winning bids, but who else wants this player is not "
            "modelled: competition is unknown — not zero. Weigh his projected "
            "lineup gain against your remaining budget."
        ),
    )


# ---------------------------------------------------------------------------
# Player verdict — "would he start for me?"
# ---------------------------------------------------------------------------


def _pts(row: Mapping[str, Any]) -> float:
    try:
        v = float(row.get("projected_points"))
    except (TypeError, ValueError):
        return 0.0
    return v if v == v else 0.0  # NaN -> 0


def _opt_float(row: Mapping[str, Any], key: str) -> Optional[float]:
    try:
        v = float(row.get(key))
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _first(*values: Optional[float]) -> Optional[float]:
    return next((v for v in values if v is not None), None)


def _status(row: Mapping[str, Any]) -> Optional[str]:
    s = row.get("injury_status")
    if s is None or (isinstance(s, float) and s != s):
        return None
    return str(s)


def cannot_play(row: Mapping[str, Any]) -> Optional[str]:
    """Why ``row`` cannot be started this week ("on bye", "Out", ...), or None."""
    if bool(row.get("is_bye_week") or False):
        return "on bye"
    status = _status(row)
    if status and status.strip().upper() in CANNOT_START_STATUSES:
        return status.strip()
    return None


def _pid(row: Mapping[str, Any]) -> str:
    return str(row.get("sleeper_player_id") or "")


def _starters(lineup: Mapping[str, Any]) -> List[Tuple[str, Mapping[str, Any]]]:
    return [
        (slot, p) for slot, ps in (lineup.get("starters") or {}).items() for p in ps
    ]


def _matches(query: str, name: str) -> bool:
    q, n = normalize_name(query), normalize_name(name)
    if not q or not n:
        return False
    if q == n:
        return True
    # A bare surname ("Hall") matches the last token of the full name.
    return " " not in q and n.split()[-1] == q


def player_verdict(
    query: str,
    *,
    matched: Sequence[Mapping[str, Any]],
    lineup: Mapping[str, Any],
    current_starter_ids: Sequence[str],
    free_agents: Sequence[Mapping[str, Any]],
    rostered_elsewhere: Mapping[str, Mapping[str, Any]],
    own_unprojected: Optional[Mapping[str, Mapping[str, Any]]] = None,
    roster_format: str = "standard",
    roster_positions: Optional[Sequence[str]] = None,
) -> PlayerVerdict:
    """Answer "would he start for me?" from one weekly decision result.

    Never returns an actionable start for a player who is on bye or
    Out/IR/PUP/NFI/Suspended/Doubtful: when such a player is in the optimal
    lineup only because the healthy roster cannot fill every slot, the status
    is ``slot_unfilled``.

    Args:
        query: Player name as asked.
        matched: The user's roster rows joined to the weekly board (each has
            ``sleeper_player_id``, ``player_name``, ``position``, points).
            Rows with a ``roster_slot`` (taxi / reserve) are not startable.
        lineup: ``optimal_lineup`` output for the startable rows.
        current_starter_ids: Sleeper ids in the lineup the user has set.
        free_agents: Full weekly free-agent ranking (dicts), best first.
        rostered_elsewhere: ``sleeper_id -> {full_name, position}`` for players
            on other teams in the league.
        own_unprojected: Same shape, for the user's players with no weekly row.
        roster_format: ``ROSTER_CONFIGS`` key when ``roster_positions`` absent.
        roster_positions: The league's Sleeper ``roster_positions``; used to
            re-solve the lineup with a free agent added.
    """
    positions = list(roster_positions) if roster_positions else None

    def _solve(rows: List[Mapping[str, Any]]) -> Dict[str, Any]:
        return optimal_lineup(rows, roster_format, roster_positions=positions)

    startable = [r for r in matched if not r.get("roster_slot")]
    slot_by_id: Dict[str, str] = {}
    weakest: Dict[str, Tuple[float, str]] = {}
    for slot, players in (lineup.get("starters") or {}).items():
        for p in players:
            pid = str(p.get("sleeper_player_id") or "")
            slot_by_id[pid] = slot
            pos = str(p.get("position") or "").upper()
            pts = _pts(p)
            if pos not in weakest or pts < weakest[pos][0]:
                weakest[pos] = (pts, str(p.get("player_name") or ""))

    hits: List[Tuple[str, Mapping[str, Any]]] = []
    hits += [
        ("own", r) for r in matched if _matches(query, str(r.get("player_name") or ""))
    ]
    hits += [
        ("fa", r)
        for r in free_agents
        if _matches(query, str(r.get("player_name") or ""))
    ]
    for kind, pool in (
        ("elsewhere", rostered_elsewhere),
        ("own_unprojected", own_unprojected or {}),
    ):
        hits += [
            (kind, dict(meta, sleeper_player_id=pid))
            for pid, meta in pool.items()
            if _matches(query, str(meta.get("full_name") or ""))
        ]

    if not hits:
        return PlayerVerdict(
            query=query,
            status="not_found",
            explanation=(
                "Not on your roster, not on another roster in this league and not "
                "among this week's projected free agents. He may have no weekly "
                "projection; this result cannot say whether he would start."
            ),
        )
    names = sorted(
        {str(r.get("player_name") or r.get("full_name") or "") for _, r in hits}
    )
    if len(hits) > 1:
        return PlayerVerdict(
            query=query,
            status="ambiguous",
            candidates=names,
            explanation="More than one player matches; ask with the full name.",
        )

    kind, row = hits[0]
    pid = str(row.get("sleeper_player_id") or "")
    pos = str(row.get("position") or "").upper() or None
    name = str(row.get("player_name") or row.get("full_name") or "") or None
    base = dict(
        query=query,
        player_name=name,
        sleeper_player_id=pid or None,
        position=pos,
    )
    if kind == "elsewhere":
        return PlayerVerdict(
            status="rostered_elsewhere",
            explanation=f"{name} is on another team's roster in this league.",
            **base,
        )
    if kind == "own_unprojected":
        return PlayerVerdict(
            status="unavailable",
            explanation=(
                f"{name} is on your roster but has no weekly projection in this "
                "result, so it cannot say whether he should start."
            ),
            **base,
        )

    pts = _pts(row)
    stats = dict(
        projected_points=_opt_float(row, "projected_points"),
        # Board rows say projected_floor; ranked free agents say floor.
        floor=_first(_opt_float(row, "projected_floor"), _opt_float(row, "floor")),
        ceiling=_first(
            _opt_float(row, "projected_ceiling"), _opt_float(row, "ceiling")
        ),
        injury_status=_status(row),
        is_bye_week=bool(row.get("is_bye_week") or False),
    )
    w_pts, w_name = weakest.get(pos or "", (None, None))  # type: ignore[assignment]
    why_not = cannot_play(row)
    started = pid in set(current_starter_ids)

    if kind == "own" and row.get("roster_slot"):
        label = _ROSTER_SLOT_LABELS.get(str(row["roster_slot"]), "inactive list")
        return PlayerVerdict(
            status="bench",
            currently_started=started,
            explanation=(
                f"No: {name} is on your {label}, so he cannot start until he "
                f"is moved to your active roster. He projects {pts:.1f}."
            ),
            **base,
            **stats,
        )

    if kind == "own" and pid in slot_by_id and why_not:
        # In the lineup only by points; check what the healthy roster fills.
        healthy = _solve([r for r in startable if not cannot_play(r)])
        if len(_starters(healthy)) < len(_starters(lineup)):
            return PlayerVerdict(
                status="slot_unfilled",
                slot=slot_by_id[pid],
                currently_started=started,
                explanation=(
                    f"{name} is {why_not} and will not score. He is in your "
                    f"optimal lineup at {slot_by_id[pid]} only because no healthy "
                    "player on your roster can fill every starting slot. Fill "
                    "that slot from waivers or a trade."
                ),
                **base,
                **stats,
            )
        return PlayerVerdict(
            status="bench",
            currently_started=started,
            explanation=(
                f"No: {name} is {why_not}. Your healthy players fill every "
                "starting slot without him."
            ),
            **base,
            **stats,
        )

    if kind == "own" and pid in slot_by_id:
        note = "" if started else " Your set lineup has him on the bench — start him."
        return PlayerVerdict(
            status="starter",
            slot=slot_by_id[pid],
            currently_started=started,
            explanation=(
                f"Yes: {name} is in your optimal lineup at {slot_by_id[pid]} with "
                f"{pts:.1f} projected points.{note}"
            ),
            **base,
            **stats,
        )

    compare = (
        f" The weakest starter at {pos} is {w_name} at {w_pts:.1f}."
        if w_name is not None
        else f" You start no {pos}."
    )
    if kind == "own":
        return PlayerVerdict(
            status="bench",
            currently_started=started,
            compared_to=w_name,
            compared_points=w_pts,
            explanation=f"No: {name} projects {pts:.1f} and sits on your bench.{compare}",
            **base,
            **stats,
        )
    if why_not:
        return PlayerVerdict(
            status="free_agent",
            compared_to=w_name,
            compared_points=w_pts,
            explanation=(
                f"{name} is a free agent projecting {pts:.1f}, but he is "
                f"{why_not}, so he would not help your lineup this week."
            ),
            **base,
            **stats,
        )
    # Re-solve the whole lineup with him added, so FLEX / SUPER_FLEX count.
    candidate = dict(row, _verdict_candidate=True)
    with_him = _solve(startable + [candidate])
    new_slot = next(
        (s for s, p in _starters(with_him) if p.get("_verdict_candidate")), None
    )
    if new_slot is None:
        return PlayerVerdict(
            status="free_agent",
            compared_to=w_name,
            compared_points=w_pts,
            explanation=(
                f"{name} is a free agent projecting {pts:.1f}. He would not "
                f"start for you this week.{compare}"
            ),
            **base,
            **stats,
        )
    kept = {_pid(p) for _, p in _starters(with_him) if not p.get("_verdict_candidate")}
    displaced = [p for _, p in _starters(lineup) if _pid(p) not in kept]
    if displaced:
        d_name = str(displaced[0].get("player_name") or "") or None
        d_pts: Optional[float] = _pts(displaced[0])
        instead = f", in place of {d_name} ({d_pts:.1f})"
    else:
        d_name, d_pts, instead = None, None, ", filling an open starting slot"
    return PlayerVerdict(
        status="free_agent",
        slot=new_slot,
        compared_to=d_name,
        compared_points=d_pts,
        explanation=(
            f"{name} is a free agent projecting {pts:.1f}. He would start for "
            f"you if added: at {new_slot}{instead}."
        ),
        **base,
        **stats,
    )
