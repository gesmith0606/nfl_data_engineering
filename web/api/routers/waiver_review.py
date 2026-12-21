"""Waiver review page (GIQ web review P3): read-only claim review for a Sleeper league.

Three GET endpoints, all REVIEW ONLY — nothing here files a claim or touches a
roster, and there is no write path to add one to:

* ``/league/{id}/waiver-review`` — the shared weekly free-agent ranking
  (``sleeper_user._rank_weekly_free_agents``, the one My Week, the Waivers tab
  and the Advisor use) turned into a claim table: proposed drop, this week's
  best-lineup gain, role, ceiling, shared drops, conditional order, FAAB left
  and the room's OBSERVED winning-bid levels.
* ``/league/{id}/waiver-review/player/{sleeper_id}`` — the expandable row:
  dated news, last five games, upcoming opponents.
* ``/league/{id}/waiver-review/history`` — the private replay history
  (``scripts/waiver_decision_replay.py`` output). Off unless the server sets
  ``GIQ_PRIVATE_WAIVER_HISTORY_DIR``; the replay tables are gitignored and
  never ship with the deployed app.

What is deliberately NOT computed, and reported as unavailable instead:
a suggested bid (no validated bid model exists), a win-probability curve (no
calibrated one exists), a confidence score, expected duration of a role, and
rival roster needs. The UI distinguishes "pricing unavailable" from a $0 bid
and from a pass; this module only ever emits ``unavailable`` (FAAB leagues) or
``not_applicable`` (rolling-priority leagues).
"""

from __future__ import annotations

import csv
import datetime as dt
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from src.config import LEAGUE_PRESETS
from src import league_context
from src.league_context import bid_summary, sleeper_context
from src.roster_optimizer import drop_candidates, optimal_lineup
from src.sleeper_http import fetch_sleeper_json

from . import sleeper_user as su

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/league", tags=["waiver_review"])

#: Server-side opt-in for the private replay history (a directory holding
#: ``season=YYYY/decisions.csv``). Unset in production on purpose.
HISTORY_DIR_ENV = "GIQ_PRIVATE_WAIVER_HISTORY_DIR"

REVIEW_ONLY_NOTE = (
    "Review only. GIQ never files claims or changes your roster. Filing any "
    "claim below needs your separate, explicit approval on the platform."
)
_NO_BID_MODEL = (
    "Pricing unavailable: GIQ has no validated bid model, so no amount is "
    "suggested. The room's observed winning bids are shown separately."
)
_NO_CONFIDENCE = "No calibrated confidence exists for a waiver claim's value."
_NO_COMPETITION = (
    "Rival demand for this player is not modelled. See the room's FAAB left "
    "and observed winning bids for league-level context."
)
_NO_DURATION = (
    "No validated model forecasts how long a role lasts or when an injured "
    "starter returns."
)
_NO_RIVAL_NEEDS = "Rival roster needs are not modelled."
_UNUSABLE_SLOTS = frozenset({"IR", "TAXI"})
_ALTERNATIVES = 2
#: Total seconds the claim table may spend reading Sleeper's transaction log
#: (one request per week). Room bids are optional context, so the table
#: returns without them once this runs out. Each request's timeout is the
#: smaller of what is left and the Sleeper default.
_TX_BUDGET_S = 8.0
_TX_REQUEST_TIMEOUT_S = 15.0
#: Clock for the budget (patched in tests).
_clock = time.monotonic


# ---------------------------------------------------------------------------
# Response models (kept here so this page owns its contract)
# ---------------------------------------------------------------------------


class BidInfo(BaseModel):
    state: Literal["amount", "zero", "pass", "unavailable", "not_applicable"]
    amount: Optional[int] = None
    reason: str


class Unavailable(BaseModel):
    available: bool = False
    reason: str


class ReviewPlayer(BaseModel):
    sleeper_player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_points: Optional[float] = None
    floor: Optional[float] = None
    ceiling: Optional[float] = None
    injury_status: Optional[str] = None
    is_bye_week: bool = False


class Alternative(BaseModel):
    sleeper_player_id: str
    player_name: Optional[str] = None
    projected_points: Optional[float] = None
    lineup_gain: Optional[float] = None


class ClaimRow(BaseModel):
    priority: int
    add: ReviewPlayer
    role: Optional[str] = None
    role_source: Optional[str] = None
    drop: Optional[ReviewPlayer] = None
    drop_reason: Literal[
        "open_roster_spot",
        "weakest_bench",
        "lowest_dynasty_value",
        "none_droppable",
        "dynasty_values_unavailable",
    ]
    #: What the drop was chosen on: this week's points (redraft) or the
    #: FantasyCalc dynasty market value (dynasty). None when no drop.
    drop_basis: Optional[Literal["weekly_projection", "dynasty_value"]] = None
    drop_dynasty_value: Optional[int] = None
    drop_dynasty_rank: Optional[int] = None
    drop_consequence: str
    lineup_gain: Optional[float] = None
    bid: BidInfo
    confidence: Unavailable
    competition: Unavailable
    alternatives: List[Alternative]
    shares_drop_with: List[int]
    conditional_note: Optional[str] = None


class SharedDrop(BaseModel):
    sleeper_player_id: str
    player_name: Optional[str] = None
    priorities: List[int]


class Budget(BaseModel):
    waiver_type: Literal["faab", "rolling", "unknown"]
    faab_budget: Optional[int] = None
    faab_used: Optional[int] = None
    faab_left: Optional[int] = None
    waiver_priority: Optional[int] = None


class RoomBids(BaseModel):
    available: bool
    reason: Optional[str] = None
    weeks_observed: List[int] = []
    n: int = 0
    median: Optional[float] = None
    p75: Optional[float] = None
    max: Optional[float] = None
    label: str = (
        "Observed winning waiver bids above $0 in this league this season. "
        "This is what the room has paid, not a bid recommendation."
    )


class DynastyValues(BaseModel):
    available: bool
    source: str = "FantasyCalc dynasty market value"
    fetched_at: Optional[str] = None
    reason: Optional[str] = None


class TeamBudget(BaseModel):
    team: str
    is_me: bool
    faab_left: Optional[int] = None


class WaiverReviewResponse(BaseModel):
    league_id: str
    user_id: str
    season: int
    week: Optional[int] = None
    mode: Literal["weekly", "unavailable"]
    message: Optional[str] = None
    unavailable_reason: Optional[str] = None
    retryable: bool = False
    review_only_note: str = REVIEW_ONLY_NOTE
    win_probability: Unavailable = Unavailable(
        reason="No calibrated win-probability curve exists, so none is shown."
    )
    budget: Optional[Budget] = None
    #: Present for dynasty leagues only: the basis of every proposed drop.
    dynasty_values: Optional[DynastyValues] = None
    room_bids: Optional[RoomBids] = None
    teams: List[TeamBudget] = []
    claims: List[ClaimRow] = []
    shared_drops: List[SharedDrop] = []


class NewsLine(BaseModel):
    title: Optional[str] = None
    source: Optional[str] = None
    url: Optional[str] = None
    published_at: Optional[str] = None


class UsageGame(BaseModel):
    week: int
    opponent: Optional[str] = None
    targets: Optional[float] = None
    carries: Optional[float] = None
    receptions: Optional[float] = None
    fantasy_points_half_ppr: Optional[float] = None


class Opponent(BaseModel):
    week: int
    opponent: str
    home_away: Literal["home", "away"]


class PlayerDetailResponse(BaseModel):
    sleeper_player_id: str
    season: int
    week: int
    news: List[NewsLine] = []
    news_unavailable: Optional[str] = None
    usage: List[UsageGame] = []
    usage_unavailable: Optional[str] = None
    upcoming: List[Opponent] = []
    upcoming_unavailable: Optional[str] = None
    expected_duration: Unavailable = Unavailable(reason=_NO_DURATION)
    competing_roster_needs: Unavailable = Unavailable(reason=_NO_RIVAL_NEEDS)


class HistoryRow(BaseModel):
    week: int
    priority: Optional[int] = None
    add: str
    original_advice: Optional[Dict[str, Any]] = None
    manager_edit: Optional[Dict[str, Any]] = None
    submitted: Optional[Dict[str, Any]] = None
    outcome_kind: str
    result: str
    result_detail: Optional[str] = None
    winner_bid: Optional[int] = None
    rival_bids: List[int] = []


class HistoryResponse(BaseModel):
    league_id: str
    season: int
    available: bool
    reason: Optional[str] = None
    decisions: List[HistoryRow] = []
    unknown_outcomes: List[HistoryRow] = []


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested directly)
# ---------------------------------------------------------------------------


def _lineup_total(players: List[Dict[str, Any]], ctx: Any) -> float:
    lineup = optimal_lineup(
        players, ctx.roster_format, roster_positions=ctx.roster_positions or None
    )
    return round(
        sum(
            float(p.get("projected_points") or 0.0)
            for group in lineup["starters"].values()
            for p in group
        ),
        1,
    )


def _active_capacity(roster_positions: List[str]) -> int:
    return sum(1 for p in roster_positions if str(p).upper() not in _UNUSABLE_SLOTS)


def budget_from(league: Dict[str, Any], roster: Dict[str, Any]) -> Budget:
    """FAAB / priority state from Sleeper league + roster settings."""
    ls = league.get("settings") or {}
    rs = roster.get("settings") or {}
    wtype = ls.get("waiver_type")
    if wtype == 2:
        budget = int(ls.get("waiver_budget") or 0)
        used = int(rs.get("waiver_budget_used") or 0)
        return Budget(
            waiver_type="faab",
            faab_budget=budget,
            faab_used=used,
            faab_left=budget - used,
        )
    priority = rs.get("waiver_position")
    return Budget(
        waiver_type="rolling" if wtype in (0, 1) else "unknown",
        waiver_priority=int(priority) if priority is not None else None,
    )


def classify_outcome(result: str, rival_bids: str, observed: bool = False) -> str:
    """Map a replay ``result`` to one display bucket; unknowns stay separate.

    A win with no rival bids is ``won_uncontested`` only when ``observed``:
    the platform's own bid history for that claim was read. A win known only
    from our filing ledger is ``won_competition_unknown`` — an unobserved
    contest is not evidence of zero rivals.
    """
    r = (result or "").strip()
    if r == "won":
        if rival_bids.strip():
            return "won_contested"
        return "won_uncontested" if observed else "won_competition_unknown"
    if r == "won (free agent)":
        return "won_free_agent"
    if r in ("lost to higher bid", "lost on tie"):
        return "lost_bid"
    if r == "invalidated fallback":
        return "invalidated_fallback"
    if r == "passed":
        return "passed"
    if r in ("not filed", "cancelled"):
        return "not_filed"
    if r.startswith("failed"):
        return "failed"
    return "unknown"


def _int(v: Any) -> Optional[int]:
    try:
        return int(float(v)) if str(v).strip() != "" else None
    except (TypeError, ValueError):
        return None


def _platform_observed(raw: Dict[str, str]) -> bool:
    """True when the row's outcome came from the platform's transaction log.

    ``src.waiver_decisions.link_decisions`` sets ``platform_bid`` and a
    ``result_detail`` starting ``platform:`` only from the site's own claim
    records, which list every team's bids on the player in that run; a
    ledger-only row (``result_detail == "ledger"``) has neither.
    """
    detail = (raw.get("result_detail") or "").strip()
    return detail.startswith("platform:") or _int(raw.get("platform_bid")) is not None


def history_row(raw: Dict[str, str]) -> HistoryRow:
    """One replay ``decisions.csv`` row -> its separated stages."""
    rec_source = (raw.get("rec_source") or "").strip()
    advice = None
    if rec_source and not rec_source.startswith("none"):
        advice = {
            "source": rec_source,
            "verdict": raw.get("rec_verdict") or None,
            "rank": _int(raw.get("rec_rank")),
            "model_bid": _int(raw.get("model_bid")),
            "model_bid_source": raw.get("model_bid_source") or None,
            "generated_at": raw.get("record_generated_at") or None,
        }
    edit = None
    if any(
        raw.get(k)
        for k in ("agreed_bid", "agreed_drop", "edit_notes", "edited_by", "edit_reason")
    ):
        edit = {
            "bid": _int(raw.get("agreed_bid")),
            "drop": raw.get("agreed_drop") or None,
            "notes": raw.get("edit_notes") or None,
            "edited_by": raw.get("edited_by") or None,
            "reason": raw.get("edit_reason") or None,
        }
    bid = _int(raw.get("platform_bid"))
    if bid is None:
        bid = _int(raw.get("ledger_bid"))
    submitted = None
    if bid is not None or raw.get("claim_filed_at"):
        submitted = {
            "bid": bid,
            "drop": raw.get("platform_drop") or raw.get("ledger_drop") or None,
            "filed_at": raw.get("claim_filed_at") or None,
        }
    rivals = [
        b
        for b in (_int(x) for x in (raw.get("rival_bids") or "").split("/"))
        if b is not None
    ]
    return HistoryRow(
        week=_int(raw.get("week")) or 0,
        priority=_int(raw.get("priority")),
        add=raw.get("add") or "?",
        original_advice=advice,
        manager_edit=edit,
        submitted=submitted,
        outcome_kind=classify_outcome(
            raw.get("result") or "",
            raw.get("rival_bids") or "",
            observed=_platform_observed(raw),
        ),
        result=raw.get("result") or "UNKNOWN",
        result_detail=raw.get("result_detail") or None,
        winner_bid=_int(raw.get("winner_bid")),
        rival_bids=rivals,
    )


# ---------------------------------------------------------------------------
# Claim table
# ---------------------------------------------------------------------------


def _review_player(row: Dict[str, Any], pid: str) -> ReviewPlayer:
    p = su._to_my_week_player({**row, "sleeper_player_id": pid})
    return ReviewPlayer(
        sleeper_player_id=pid,
        player_name=p.player_name,
        position=p.position,
        team=p.team,
        projected_points=p.projected_points,
        floor=p.floor,
        ceiling=p.ceiling,
        injury_status=p.injury_status,
        is_bye_week=p.is_bye_week,
    )


def _role(raw: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    pos, order = raw.get("depth_chart_position"), raw.get("depth_chart_order")
    if pos and order is not None:
        return f"{pos}{order} on the depth chart", "Sleeper depth chart"
    return None, None


def _league_users(league_id: str) -> List[Dict[str, Any]]:
    """League users (shares sleeper_user's TTL cache entry)."""
    key = f"league_users:{league_id}"
    users = su._cache_get(key)
    if users is None:
        users = su.get_league_users(league_id, timeout=su._SLEEPER_TIMEOUT_S)
        su._cache_set(key, users)
    return [u for u in users or [] if isinstance(u, dict)]


def _display_name(league_id: str, user_id: str) -> Optional[str]:
    return next(
        (
            u.get("display_name")
            for u in _league_users(league_id)
            if str(u.get("user_id")) == user_id
        ),
        None,
    )


def _dynasty_values(ctx: Any) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """FantasyCalc values for this league's shape, plus the cache file's date.

    Reuses ``league_context.fetch_dynasty_values`` (its on-disk day cache and
    stale fallback) and keeps a non-empty result in-process for the router's
    TTL. Never raises: any failure is ``({}, None)``.
    """
    positions = [str(p).upper() for p in ctx.roster_positions]
    qbs = 2 if ("SUPER_FLEX" in positions or positions.count("QB") > 1) else 1
    teams = int(ctx.league.get("total_rosters") or 12)
    try:
        ppr = float((ctx.scoring_settings or {}).get("rec") or 0.0)
    except (TypeError, ValueError):
        ppr = 0.0
    key = f"waiver_review_dynasty:{qbs}:{teams}:{ppr:g}"
    cached = su._cache_get(key)
    if cached is not None:
        return cached
    try:
        values = league_context.fetch_dynasty_values(
            num_qbs=qbs, num_teams=teams, ppr=ppr
        )
    except Exception:  # never let a value feed break the review
        logger.warning("dynasty values unavailable", exc_info=True)
        values = {}
    if not values:
        return {}, None
    fetched_at: Optional[str] = None
    cache = league_context._CACHE_DIR / f"values_{qbs}qb_{teams}t_{ppr:g}ppr.json"
    try:
        fetched_at = dt.datetime.fromtimestamp(
            cache.stat().st_mtime, tz=dt.timezone.utc
        ).strftime("%Y-%m-%d")
    except OSError:
        pass
    su._cache_set(key, (values, fetched_at))
    return values, fetched_at


def _dynasty_drop(
    with_add: List[Dict[str, Any]],
    unprojected: List[Dict[str, Any]],
    ctx: Any,
    values: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Droppable bench player with the lowest FantasyCalc value.

    Droppable = not in the best lineup after the add (taxi/reserve were
    removed upstream), plus active players with no weekly projection. A
    player with no value entry ranks lowest only when he also has no weekly
    projection; a projected player with no value is unknown and ranks after
    every known value.
    """
    lineup = optimal_lineup(
        with_add, ctx.roster_format, roster_positions=ctx.roster_positions or None
    )
    bench = [p for p in lineup["bench"] if not p.get("_is_add")] + unprojected

    def key(p: Dict[str, Any]) -> Tuple[int, float]:
        v = values.get(str(p["sleeper_player_id"]))
        if v is not None:
            return 1, float(v.get("value") or 0)
        if p.get("projected_points") is None:
            return 0, 0.0
        return 2, 0.0

    return min(bench, key=key) if bench else None


def _transactions_by_week(
    league_id: str, week: int
) -> Tuple[Dict[int, List[Any]], bool]:
    """Sleeper transactions for weeks 1..week, within :data:`_TX_BUDGET_S`.

    Returns ``(by_week, timed_out)``. A week that fails to load is absent.
    When the budget runs out the remaining weeks are not requested,
    ``timed_out`` is True and the partial read is not cached.
    """
    key = f"waiver_review_tx:{league_id}:{week}"
    cached = su._cache_get(key)
    if cached is not None:
        return cached, False
    by_week: Dict[int, List[Any]] = {}
    start = _clock()
    for wk in range(1, week + 1):
        left = _TX_BUDGET_S - (_clock() - start)
        if left <= 0:
            return by_week, True  # partial: never cached as complete
        got = fetch_sleeper_json(
            f"https://api.sleeper.app/v1/league/{league_id}/transactions/{wk}",
            timeout=min(left, _TX_REQUEST_TIMEOUT_S),
        )
        if isinstance(got, list):
            by_week[wk] = got
    if by_week:  # a failed read is not cached
        su._cache_set(key, by_week)
    return by_week, False


def build_review(
    league_id: str, user_id: str, ctx: Any, week: int, weekly: Any
) -> WaiverReviewResponse:
    view = su._weekly_roster_view(league_id, user_id, ctx, weekly)
    roster = view.roster
    taxi = {str(p) for p in (roster.get("taxi") or [])}
    reserve = {str(p) for p in (roster.get("reserve") or [])}
    unusable = taxi | reserve
    active = [p for p in view.matched if str(p["sleeper_player_id"]) not in unusable]
    for p in active:
        raw = view.raw_registry.get(str(p["sleeper_player_id"])) or {}
        p.setdefault("years_exp", raw.get("years_exp"))
    active_count = len(
        [p for p in (roster.get("players") or []) if p and str(p) not in unusable]
    )
    open_spot = active_count < _active_capacity(ctx.roster_positions)
    base = _lineup_total(active, ctx)
    taxi_names = [(view.player_index.get(t) or {}).get("full_name") or "" for t in taxi]

    targets = su._rank_weekly_free_agents(view, limit=su._WAIVERS_LIMIT)
    dynasty = (ctx.league.get("settings") or {}).get("type") == 2
    values: Dict[str, Dict[str, Any]] = {}
    dyn_info: Optional[DynastyValues] = None
    unprojected: List[Dict[str, Any]] = []
    if dynasty:
        values, fetched_at = _dynasty_values(ctx)
        dyn_info = DynastyValues(
            available=bool(values),
            fetched_at=fetched_at,
            reason=(
                None
                if values
                else "FantasyCalc values could not be loaded, so no drop is "
                "proposed."
            ),
        )
        # Active roster players with no weekly row are droppable too.
        for pid in view.unmatched_ids:
            if pid in unusable:
                continue
            meta = view.player_index.get(pid) or {}
            unprojected.append(
                {
                    "sleeper_player_id": pid,
                    "player_name": meta.get("full_name"),
                    "position": meta.get("position"),
                    "team": meta.get("team"),
                    "projected_points": None,
                }
            )
    rows: List[ClaimRow] = []
    gains: Dict[str, Optional[float]] = {}
    for i, t in enumerate(targets, start=1):
        add = t.model_dump()
        add_row = {
            "sleeper_player_id": t.sleeper_player_id,
            "player_name": t.player_name,
            "position": t.position,
            "projected_points": t.projected_points or 0.0,
            "_is_add": True,
        }
        with_add = active + [add_row]
        drop_dict: Optional[Dict[str, Any]] = None
        drop_basis: Optional[str] = None
        drop_value: Optional[Dict[str, Any]] = None
        gain: Optional[float]
        if open_spot:
            after = with_add
            drop_reason = "open_roster_spot"
            consequence = "No drop needed: you have an open roster spot."
        elif dynasty and not values:
            after = None
            drop_reason = "dynasty_values_unavailable"
            consequence = (
                "Drop not proposed: dynasty values unavailable. One week's "
                "projection is not used to pick a drop in a dynasty league."
            )
        elif dynasty:
            drop_dict = _dynasty_drop(with_add, unprojected, ctx, values)
            if drop_dict is None:
                after = with_add
                drop_reason = "none_droppable"
                consequence = (
                    "No bench player to drop; pick a drop yourself before filing."
                )
            else:
                after = [p for p in with_add if p is not drop_dict]
                drop_reason = "lowest_dynasty_value"
                drop_basis = "dynasty_value"
                drop_value = values.get(str(drop_dict["sleeper_player_id"]))
                if drop_value is not None:
                    consequence = (
                        "Lowest FantasyCalc dynasty market value among your "
                        f"droppable bench players ({drop_value.get('value')}, "
                        f"overall rank {drop_value.get('rank')}). Not in your "
                        "best lineup this week."
                    )
                elif drop_dict.get("projected_points") is None:
                    consequence = (
                        "No FantasyCalc dynasty value and no weekly "
                        "projection, so he ranks as the lowest-value drop. "
                        "Check his status before filing."
                    )
                else:
                    consequence = (
                        "Every droppable bench player lacks a FantasyCalc "
                        "dynasty value; this one is a guess. Check before filing."
                    )
        else:
            cands = [
                c
                for c in drop_candidates(
                    with_add,
                    ctx.roster_format,
                    top_n=len(with_add),
                    roster_positions=ctx.roster_positions or None,
                    protected_names=taxi_names,
                )
                if not c["player"].get("_is_add")
            ]
            if cands:
                drop_dict = cands[0]["player"]
                after = [p for p in with_add if p is not drop_dict]
                drop_reason = "weakest_bench"
                drop_basis = "weekly_projection"
                consequence = (
                    f"{cands[0]['reason']}. Your best lineup this week does not "
                    "use him; value beyond this week is not modelled."
                )
            else:
                after = with_add
                drop_reason = "none_droppable"
                consequence = (
                    "No projected bench player to drop; pick a drop yourself "
                    "before filing."
                )
        gain = None if after is None else round(_lineup_total(after, ctx) - base, 1)
        gains[t.sleeper_player_id] = gain
        raw = view.raw_registry.get(t.sleeper_player_id) or {}
        role, role_src = _role(raw)
        faab = (ctx.league.get("settings") or {}).get("waiver_type") == 2
        rows.append(
            ClaimRow(
                priority=i,
                add=ReviewPlayer(
                    **{k: add.get(k) for k in ReviewPlayer.model_fields if k in add}
                ),
                role=role,
                role_source=role_src,
                drop=(
                    _review_player(drop_dict, str(drop_dict["sleeper_player_id"]))
                    if drop_dict
                    else None
                ),
                drop_reason=drop_reason,
                drop_basis=drop_basis,
                drop_dynasty_value=(
                    _int(drop_value.get("value")) if drop_value else None
                ),
                drop_dynasty_rank=_int(drop_value.get("rank")) if drop_value else None,
                drop_consequence=consequence,
                lineup_gain=gain,
                bid=(
                    BidInfo(state="unavailable", reason=_NO_BID_MODEL)
                    if faab
                    else BidInfo(
                        state="not_applicable",
                        reason="This league uses waiver priority, not FAAB bids.",
                    )
                ),
                confidence=Unavailable(reason=_NO_CONFIDENCE),
                competition=Unavailable(reason=_NO_COMPETITION),
                alternatives=[],
                shares_drop_with=[],
            )
        )

    # Alternatives: the next ranked names at the same position.
    for r in rows:
        alts = [
            o
            for o in rows
            if o.add.position == r.add.position and o.priority != r.priority
        ][:_ALTERNATIVES]
        r.alternatives = [
            Alternative(
                sleeper_player_id=o.add.sleeper_player_id,
                player_name=o.add.player_name,
                projected_points=o.add.projected_points,
                lineup_gain=gains.get(o.add.sleeper_player_id),
            )
            for o in alts
        ]

    # Shared drops + conditional order: a claim whose drop an earlier claim
    # already uses only processes if every earlier claim with that drop fails.
    by_drop: Dict[str, List[ClaimRow]] = {}
    for r in rows:
        if r.drop is not None:
            by_drop.setdefault(r.drop.sleeper_player_id, []).append(r)
    shared: List[SharedDrop] = []
    for pid, group in by_drop.items():
        if len(group) < 2:
            continue
        prios = [g.priority for g in group]
        shared.append(
            SharedDrop(
                sleeper_player_id=pid,
                player_name=group[0].drop.player_name,
                priorities=prios,
            )
        )
        for g in group:
            g.shares_drop_with = [p for p in prios if p != g.priority]
            earlier = [p for p in prios if p < g.priority]
            if earlier:
                g.conditional_note = (
                    f"Shares the drop of #{', #'.join(map(str, earlier))}: it can "
                    "only process if those claims fail."
                )

    budget = budget_from(ctx.league, roster)
    room = RoomBids(available=False, reason="Room bids apply to FAAB leagues only.")
    teams: List[TeamBudget] = []
    if budget.waiver_type == "faab":
        by_week, timed_out = _transactions_by_week(league_id, week)
        # FAAB left comes from roster settings, so it is shown even when the
        # transaction log is missing or partial; room bids are not.
        team_df, tx = sleeper_context(
            ctx.league,
            _league_users(league_id),
            view.rosters,
            by_week if by_week and not timed_out else {},
            {},
            _display_name(league_id, user_id) or "",
        )
        if timed_out:
            room = RoomBids(
                available=False,
                reason=(
                    "Sleeper's transaction log did not load in time, so the "
                    "room's winning bids are not shown. Try again shortly."
                ),
            )
        elif not by_week:
            room = RoomBids(
                available=False,
                reason="Sleeper's transaction log could not be read right now.",
            )
        else:
            s = bid_summary(tx)
            room = RoomBids(available=True, weeks_observed=sorted(by_week), **s)
        teams = [
            TeamBudget(
                team=str(r.team),
                is_me=bool(r.is_me),
                faab_left=_int(r.faab_left),
            )
            for r in team_df.itertuples()
        ]

    return WaiverReviewResponse(
        league_id=league_id,
        user_id=user_id,
        season=ctx.use_season,
        week=week,
        mode="weekly",
        budget=budget,
        dynasty_values=dyn_info,
        room_bids=room,
        teams=teams,
        claims=rows,
        shared_drops=shared,
    )


@router.get("/{league_id}/waiver-review", response_model=WaiverReviewResponse)
def waiver_review(
    league_id: str,
    user_id: str = Query(..., description="Sleeper user_id"),
    season: Optional[int] = Query(None),
    week: Optional[int] = Query(None, ge=1, le=18),
) -> WaiverReviewResponse:
    """Read-only claim review for this week (404 if the user is not in the league)."""
    ctx = su._build_league_context(league_id, season)
    su._require_user_roster(su._cached_rosters(league_id), user_id, league_id)
    resolved, failed = su._resolve_week(ctx, week)

    def unavailable(reason: str, message: str, retryable: bool) -> WaiverReviewResponse:
        return WaiverReviewResponse(
            league_id=league_id,
            user_id=user_id,
            season=ctx.use_season,
            week=resolved,
            mode="unavailable",
            unavailable_reason=reason,
            message=message,
            retryable=retryable,
        )

    if resolved is None:
        if failed:
            return unavailable(
                "week_resolution_failed",
                "Couldn't determine the current NFL week. Try again shortly.",
                True,
            )
        return unavailable(
            "no_current_week",
            f"No week of the {ctx.use_season} season is in progress, so there "
            "are no weekly claims to review.",
            False,
        )
    weekly = su._league_weekly_projections(
        league_id, ctx.use_season, resolved, ctx.scoring_settings
    )
    if weekly is None or weekly.empty:
        return unavailable(
            "weekly_board_missing",
            f"Weekly projections for week {resolved} aren't published yet, so "
            "there is nothing to review. Season-long numbers are not substituted.",
            True,
        )
    return build_review(league_id, user_id, ctx, resolved, weekly)


# ---------------------------------------------------------------------------
# Expandable row detail
# ---------------------------------------------------------------------------


def _usage(gsis: str, season: int, week: int) -> List[UsageGame]:
    from src.game_archive import get_player_game_log

    log = get_player_game_log(gsis, season)
    if log is None or log.empty:
        return []
    log = log[log["week"] < week].tail(5)

    def num(v: Any) -> Optional[float]:
        return su._safe_float(v)

    return [
        UsageGame(
            week=int(r["week"]),
            opponent=str(r["opponent"]) if r.get("opponent") else None,
            targets=num(r.get("targets")),
            carries=num(r.get("carries")),
            receptions=num(r.get("receptions")),
            fantasy_points_half_ppr=num(r.get("fantasy_points")),
        )
        for r in log.to_dict("records")
    ]


def _upcoming(team: str, season: int, week: int) -> List[Opponent]:
    from src.game_archive import _load_schedules

    sched = _load_schedules(season)
    sched = sched[sched["week"] >= week].sort_values("week")
    out: List[Opponent] = []
    for r in sched.to_dict("records"):
        home = su.canonical_team(str(r.get("home_team") or ""))
        away = su.canonical_team(str(r.get("away_team") or ""))
        if team == home:
            out.append(Opponent(week=int(r["week"]), opponent=away, home_away="home"))
        elif team == away:
            out.append(Opponent(week=int(r["week"]), opponent=home, home_away="away"))
        if len(out) == 3:
            break
    return out


@router.get(
    "/{league_id}/waiver-review/player/{sleeper_player_id}",
    response_model=PlayerDetailResponse,
)
def waiver_review_player(
    league_id: str,
    sleeper_player_id: str,
    user_id: str = Query(...),
    week: int = Query(..., ge=1, le=18),
    season: Optional[int] = Query(None),
) -> PlayerDetailResponse:
    """News, five-game usage and upcoming opponents for one claim row."""
    ctx = su._build_league_context(league_id, season)
    su._require_user_roster(su._cached_rosters(league_id), user_id, league_id)
    raw = su._cached_raw_registry().get(sleeper_player_id) or {}
    gsis = str(raw.get("gsis_id") or "").strip()
    team = su.canonical_team(str(raw.get("team") or ""))
    out = PlayerDetailResponse(
        sleeper_player_id=sleeper_player_id, season=ctx.use_season, week=week
    )
    if not gsis:
        out.news_unavailable = out.usage_unavailable = (
            "This player has no NFL id in the Sleeper registry, so news and "
            "game logs can't be joined."
        )
    else:
        try:
            from ..services.news_service import get_player_news

            items = get_player_news(gsis, ctx.use_season, week, limit=5)
            out.news = [
                NewsLine(
                    title=i.get("title"),
                    source=i.get("source"),
                    url=i.get("url"),
                    published_at=i.get("published_at"),
                )
                for i in items
                if i.get("published_at")
            ]
            if not out.news:
                out.news_unavailable = (
                    "No dated articles about this player in GIQ's news store."
                )
        except Exception:
            logger.warning("waiver review news failed", exc_info=True)
            out.news_unavailable = "News could not be loaded."
        try:
            out.usage = _usage(gsis, ctx.use_season, week)
            if not out.usage:
                out.usage_unavailable = (
                    f"No games played before week {week} this season."
                )
        except FileNotFoundError:
            out.usage_unavailable = "Game logs for this season are not available."
    if not team:
        out.upcoming_unavailable = "Player has no current NFL team."
    else:
        try:
            out.upcoming = _upcoming(team, ctx.use_season, week)
            if not out.upcoming:
                out.upcoming_unavailable = "No remaining regular-season games found."
        except FileNotFoundError:
            out.upcoming_unavailable = "Schedule for this season is not available."
    return out


# ---------------------------------------------------------------------------
# Private history (replay output)
# ---------------------------------------------------------------------------


def _preset_for(league_id: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    for key, p in LEAGUE_PRESETS.items():
        if p.get("platform") == "sleeper" and str(p.get("league_id")) == league_id:
            return key, p
    return None


@router.get("/{league_id}/waiver-review/history", response_model=HistoryResponse)
def waiver_review_history(
    request: Request,
    league_id: str,
    user_id: str = Query(...),
    season: Optional[int] = Query(None),
) -> HistoryResponse:
    """The league's replayed claims, for the league owner's own session only.

    Gates, in order: the server must opt in (``GIQ_PRIVATE_WAIVER_HISTORY_DIR``),
    the request's Sleeper session cookie must be this ``user_id``, the user
    must hold a roster in the league, and the league must be one of the
    configured presets whose owner is this user. Sleeper sign-in is a
    username, not a password, so the opt-in stays off on a public server.
    """
    su._validate_numeric_league_id(league_id)
    use_season = season if season is not None else su._current_year()

    def off(reason: str) -> HistoryResponse:
        return HistoryResponse(
            league_id=league_id, season=use_season, available=False, reason=reason
        )

    root = os.environ.get(HISTORY_DIR_ENV)
    if not root:
        return off(
            "Private claim history is not enabled on this server. Replay "
            "outputs stay on the owner's machine and are never deployed."
        )
    if request.cookies.get(su._SESSION_COOKIE) != user_id:
        raise HTTPException(
            status_code=403, detail="Sign in as this Sleeper user first."
        )
    su._require_user_roster(su._cached_rosters(league_id), user_id, league_id)
    preset = _preset_for(league_id)
    if preset is None:
        return off("No replay history is kept for this league.")
    key, cfg = preset
    if cfg.get("my_user"):
        if _display_name(league_id, user_id) != cfg["my_user"]:
            raise HTTPException(status_code=403, detail="This history is private.")
    path = Path(root) / f"season={use_season}" / "decisions.csv"
    if not path.is_file():
        return off(f"No replay has been run for {use_season}.")
    with path.open(newline="", encoding="utf-8") as fh:
        rows = [history_row(r) for r in csv.DictReader(fh) if r.get("league") == key]
    return HistoryResponse(
        league_id=league_id,
        season=use_season,
        available=True,
        decisions=[r for r in rows if r.outcome_kind != "unknown"],
        unknown_outcomes=[r for r in rows if r.outcome_kind == "unknown"],
    )
