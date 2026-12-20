"""A machine-readable record of every waiver report, so past advice can be scored.

Until 2026-11-15 the report existed only as terminal output: nothing saved it,
so "what did the board say in week 5 and what did those names go on to score?"
could only be answered by rebuilding the board from data that had since moved
(rosters, depth charts and injury reports are overwritten in place). The record
is that week's listing, frozen: every candidate the report printed with its
rank and score components, the bid it recommended, the board file it used, and
how old each input was -- plus every place the report fell back to a guess, so
a number built on one is never mistaken for a consensus.

Written to ``data/waivers/reports/<league>/season=YYYY/week=WW/`` (tracked, see
``.gitignore``); read back by ``scripts/waiver_scorecard.py``.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from src.waiver_scorecard import decision_cutoff

REPO_ROOT = Path(__file__).resolve().parent.parent
RECORD_ROOT = REPO_ROOT / "data" / "waivers" / "reports"
SCHEMA = 1
#: Sentiment flags older than this are named in the report's input block.
NEWS_STALE_HOURS = 72.0


_STAMP = re.compile(r"(\d{8}_\d{6})")


def file_freshness(path: Optional[Path], now: Optional[float] = None) -> Dict[str, Any]:
    """``{file, stamp, age_hours}`` for an input file; all None when it is absent.

    ``stamp`` is the write time the producer put in the file name. ``age_hours``
    is measured from it (read as UTC, which is what CI writes; a local build is
    a few hours off) because a committed file's mtime is its checkout time and
    says nothing about the data. Files without a stamp fall back to mtime.
    """
    if path is None or not Path(path).exists():
        return {"file": None, "stamp": None, "age_hours": None}
    now = now if now is not None else time.time()
    m = _STAMP.search(Path(path).name)
    if m:
        made = dt.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S")
        made_at = made.replace(tzinfo=dt.timezone.utc).timestamp()
    else:
        made_at = Path(path).stat().st_mtime
    return {
        "file": Path(path).name,
        "stamp": m.group(1) if m else None,
        "age_hours": round((now - made_at) / 3600, 1),
    }


def _clean(v: Any) -> Any:
    """JSON-safe: numpy scalars to Python, NaN/inf to None, tuples to lists."""
    if hasattr(v, "item") and not isinstance(v, (list, tuple, dict)):
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(v, float):
        return round(v, 3) if math.isfinite(v) else None
    if isinstance(v, Mapping):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_clean(x) for x in v]
    return v


def candidate_row(list_name: str, rank: int, r: Mapping[str, Any]) -> Dict[str, Any]:
    """One listed candidate: its rank, score components and recommended bid."""
    ours, slpr = r.get("ours"), r.get("slpr")
    has_ours = ours is not None and not _isnan(ours)
    has_slpr = slpr is not None and not _isnan(slpr)
    snap = r.get("snap")
    bid = r.get("bid")
    adv = r.get("advice")
    return _clean(
        {
            "list": list_name,
            "rank": rank,
            "sid": r.get("sid"),
            "name": r.get("name"),
            "pos": r.get("pos"),
            "team": r.get("team"),
            "age": r.get("age"),
            "ours": ours if has_ours else None,
            "slpr": slpr if has_slpr else None,
            "blend": r.get("blend"),
            # Which sources the blend actually averaged. A row whose projection
            # of ours is missing is Sleeper alone, and a Sleeper zero halves
            # the blend; both used to be invisible in the number.
            "blend_basis": (
                "both"
                if has_ours and has_slpr
                else "ours_only" if has_ours else "sleeper_only"
            ),
            "sleeper_zero": bool(has_slpr and float(slpr) == 0.0),
            "last": r.get("last"),
            "adds_48h": r.get("adds"),
            "snap_pct": snap[0] if snap else None,
            "snap_delta": snap[1] if snap else None,
            "dyn": r.get("dyn"),
            "dyn_known": r.get("dyn_known"),
            # src/waiver_rank.py: gain to my lineup over four weeks, dynasty points
            "gain4": r.get("gain4"),
            "dyn_pts": r.get("dyn_pts"),
            "score": r.get("score"),
            "verdict": r.get("verdict"),
            "bid": bid[0] if bid else None,
            "bid_reason": bid[1] if bid else None,
            # the clearing-price model's reading of the same claim
            "tier": r.get("tier"),
            "pos_rank": r.get("rank"),
            # at the bid actually recommended, which the hazard rules can
            # change from the model's own (a role ending, "no help", a depth cap)
            "bid_p_win": (
                r["p_win_at_bid"]
                if r.get("p_win_at_bid") is not None
                else getattr(adv, "p_win", None)
            ),
            "bid_price80": r.get("price80"),
            "bid_ceiling": getattr(adv, "ceiling", None),
            "p_contested": getattr(adv, "p_contested", None),
            "demand": r.get("demand") or None,
            "injury": r.get("inj") or None,
            "news": r.get("news") or None,
            "blocked_by": list(r.get("blocked_by") or []),
            "role_ending": bool(r.get("blocked_returning")),
            "bye": bool(r.get("bye")),
        }
    )


def decision_period(
    today: Optional[dt.date] = None,
) -> "tuple[Optional[int], Optional[int]]":
    """``(season, week)`` of the waiver run being decided today, else ``(None, None)``.

    The claims ledger used to carry only a timestamp, so a row could be tied to
    a waiver period only by guessing from the date. This is the same resolver
    the weekly cron uses (the upcoming week per the committed schedule).
    """
    import importlib.util

    try:
        spec = importlib.util.spec_from_file_location(
            "resolve_pipeline_week", REPO_ROOT / "scripts" / "resolve_pipeline_week.py"
        )
        mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        season, week, _ = mod.resolve_target_week(today or dt.date.today())
        return int(season), int(week)
    except Exception:  # noqa: BLE001 - a ledger row is still written without it
        return None, None


def record_purpose(generated_at: str, week: int, week1_start: Optional[int]) -> str:
    """``live`` for a report written before its waiver run, else ``rerun``.

    The boundary is the decision cutoff (``waiver_scorecard.decision_cutoff``,
    Wednesday 04:00 UTC of the waiver week), the same one the decision replay
    uses to call a record a reconstruction. A record written after it was built
    from data that has since moved (claims processed, rosters, injuries,
    Sleeper's revised projections) and must never be graded as the advice
    given; every week-7 record on disk in December 2026 was one of these.
    ``unknown`` when the schedule (``week1_start``, epoch ms) could not be read.
    """
    if week1_start is None:
        return "unknown"
    made = dt.datetime.fromisoformat(str(generated_at))
    if made.tzinfo is None:
        made = made.replace(tzinfo=dt.timezone.utc)
    made_ms = int(made.timestamp() * 1000)
    return "live" if made_ms < decision_cutoff(int(week), int(week1_start)) else "rerun"


def pool_rows(fas: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The free agents the ranking drew from, not only the names it listed.

    Without this a missed player cannot be placed: "not free", "free but
    filtered out before ranking" and "ranked low" all look the same later.
    """
    return _clean(
        [
            {
                "sid": r.get("sid"),
                "name": r.get("name"),
                "pos": r.get("pos"),
                "team": r.get("team"),
                "blend": r.get("blend"),
                "adds_48h": r.get("adds"),
            }
            for r in fas
        ]
    )


def _isnan(v: Any) -> bool:
    try:
        return math.isnan(float(v))
    except (TypeError, ValueError):
        return False


def build_record(
    *,
    league: str,
    platform: str,
    season: int,
    week: int,
    title: str,
    generated_at: str,
    inputs: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    fallbacks: Sequence[str],
    extras: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble the record. ``extras`` carries roster, drops, claims file, gate."""
    return _clean(
        {
            "schema": SCHEMA,
            "league": league,
            "platform": platform,
            "season": season,
            "week": week,
            "title": title,
            "generated_at": generated_at,
            "inputs": dict(inputs),
            "fallbacks": list(fallbacks),
            "candidates": list(candidates),
            **(dict(extras) if extras else {}),
        }
    )


def record_dir(league: str, season: int, week: int, root: Path = RECORD_ROOT) -> Path:
    return Path(root) / league / f"season={season}" / f"week={week:02d}"


def write_record(record: Mapping[str, Any], root: Path = RECORD_ROOT) -> Path:
    """Write one file per run (never overwrites); returns its path."""
    stamp = dt.datetime.fromisoformat(str(record["generated_at"])).strftime(
        "%Y%m%d_%H%M%S"
    )
    folder = record_dir(
        str(record["league"]), int(record["season"]), int(record["week"]), root
    )
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"report_{stamp}.json"
    path.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    return path


def latest_record(
    league: str, season: int, week: int, root: Path = RECORD_ROOT
) -> Optional[Path]:
    """The newest record for a league-week, or None."""
    files = sorted(record_dir(league, season, week, root).glob("report_*.json"))
    return files[-1] if files else None


def fallback_notes(
    *,
    week: int,
    ours_label: str,
    weekly_board: bool,
    guessed_pool: bool,
    draft_size: int,
    dynasty_missing: bool,
    news_flags: int,
    official_reports: int,
    snap_players: int,
    have_history: bool,
    have_budget: bool,
    bronze_max_week: int,
    recorded: Sequence[Mapping[str, Any]],
    news_age_hours: Optional[float] = None,
    dyn_unknown: int = 0,
    dyn_listed: int = 0,
    extra_notes: Sequence[str] = (),
) -> List[str]:
    """Every place this run quietly substituted a guess for a reading.

    Each of these used to be a warning line that scrolled past (or nothing at
    all): a missing weekly board became preseason points / 17, a Sleeper zero
    halved the blend, an unknown dynasty value read as 0, an unknown pool was
    guessed from ADP. The record carries them so a score can be read next to
    how much of the advice was a reading.
    """
    out: List[str] = []
    if not weekly_board:
        out.append(
            f"board: no usable weekly Gold for week {week} -- OURS is {ours_label}"
        )
    if guessed_pool:
        out.append(
            "pool: other rosters unknown -- free agents guessed from ADP "
            f"(undrafted or beyond pick {draft_size})"
        )
    if dynasty_missing:
        out.append("dynasty value: FantasyCalc unavailable -- DYN is 0 for everyone")
    if not news_flags:
        out.append(f"news: no sentiment flags for week {week}")
    elif news_age_hours is not None and news_age_hours > NEWS_STALE_HOURS:
        out.append(
            f"news: the sentiment flags are {news_age_hours:.0f}h old -- a role "
            "change since then is not in them"
        )
    if not official_reports:
        out.append(f"injuries: no official report for week {week} -- Sleeper tags only")
    if not snap_players:
        out.append("snaps: no Bronze snap counts -- SNAP column empty")
    if not have_history:
        out.append("demand: no transaction history -- no bids computed")
    elif not have_budget:
        out.append("budget: FAAB left unknown -- no bids computed")
    if bronze_max_week < week - 1:
        out.append(
            f"last: Bronze weekly stops at week {bronze_max_week}, LAST wants {week - 1}"
        )
    if dyn_unknown:
        out.append(
            f"dynasty value: unknown for {dyn_unknown} of {dyn_listed} listed names "
            "-- they rank on points alone (printed as ?, not as 0)"
        )
    out.extend(extra_notes)
    zero = sum(1 for c in recorded if c.get("sleeper_zero"))
    one = sum(1 for c in recorded if c.get("blend_basis") != "both")
    if zero:
        out.append(
            f"blend: {zero} listed row(s) have a Sleeper projection of 0 (blend halved)"
        )
    if one:
        out.append(f"blend: {one} listed row(s) rest on a single projection source")
    return out


def status_block(notes: Sequence[str]) -> str:
    """The block printed above every list: what was NOT read, or that all was.

    Printed either way. An absent block used to be indistinguishable from a
    check that never ran, which is the same silence that let three CRITICALs
    through once a filter had trimmed the output.
    """
    if not notes:
        return "-- Inputs -- every input was read; nothing below rests on a guess"
    return "\n".join(
        [
            "-- INPUTS NOT READ (anything below that depends on them is a guess) --",
            *[f"  - {n}" for n in notes],
        ]
    )
