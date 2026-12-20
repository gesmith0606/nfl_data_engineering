#!/usr/bin/env python3
"""Weekly lineup setter: roster -> one estimate per player -> P(bench beats starter).

    python scripts/set_lineups.py --league mantis
    python scripts/set_lineups.py --league mantis --week 2 --swap-p 0.60 --lean-p 0.55

Pulls the Sleeper roster, roster_positions and scoring_settings for a league
preset and builds ONE estimate per player: Sleeper's weekly projection scored under
those exact settings (TE premium, 6-pt pass TD, first downs), with our projection
blended in at ``lineup_setter.OURS_WEIGHT`` (fitted on the replay by actual lineup
points: 0 today). Expected points then carry the injury discount (a Questionable
player plays ~71% of the time and scores less when he does).

It prints only the deltas vs the lineup currently set, each with P(bench player
outscores the starter): SWAP at P >= 0.52 (no LEAN band by default: the band just under
the line lost points on the replay; ``--lean-p`` shows close calls). The
ESPN writer files a SWAP only at P >= 0.60 (``WRITE_P``) -- it acts, so it asks more.

OURS = the newest weekly Gold parquet for the week, newest by the timestamp in
its filename (file mtime is rewritten by every checkout). When that board is
missing or thin (< 150 skill rows — e.g. Week 1 of a new season, where the weekly
engine has no current-season usage yet) this tool does NOT fall back to
preseason pace (season stats / 17): it says CONSENSUS ONLY, loudly, and advises
on Sleeper's projection alone. ``*_derived`` boards are never read (see
LINEUP_TOOL_ENHANCEMENT.md).

The report opens with MUST FIX: any starter on bye, ruled Out, on IR, Doubtful,
or without a team, and any empty slot, each with the best eligible replacement.
Only then are the bench-vs-starter deltas weighed, on the repaired lineup.

Sleeper only for now; ESPN/Yahoo need a roster reader (tracked in the doc).
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import importlib.util
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src import config, sleeper_http  # noqa: E402
from src.league_scoring import (  # noqa: E402
    scoring_from_format,
    unmodeled_offense_keys,
)
from src.lineup_setter import (  # noqa: E402
    ET,
    _SKIP_SLOTS,
    MIN_WEEKLY_ROWS,
    SKILL_POSITIONS,
    InjuryContext,
    build_id_maps,
    KDEF_DEFAULT_SCORING,
    LEAN_P,
    SWAP_P,
    SlotMove,
    build_rows,
    full_name_map,
    kickoffs_for_week,
    official_reports,
    optimal_starters,
    ours_by_sleeper_id,
    preseason_to_weekly,
    recommend,
    render,
    roster_gsis_map,
    score_ours,
    sleeper_to_gsis,
    slot_moves,
    weekly_gold_to_stats,
)
from src.sleeper_player_map import (  # noqa: E402
    load_sleeper_players,
    normalize_name,
)

#: The ESPN writer files a SWAP only at this probability or better (the report's own
#: SWAP bar is lower: see lineup_setter.SWAP_P).
WRITE_P = 0.60
GOLD = REPO_ROOT / "data" / "gold" / "projections"
SCHEDULES = REPO_ROOT / "data" / "bronze" / "schedules"
ROSTERS = REPO_ROOT / "data" / "bronze" / "players" / "rosters"
INJURIES = REPO_ROOT / "data" / "bronze" / "players" / "injuries"
SENTIMENT = REPO_ROOT / "data" / "gold" / "sentiment"
# Injury tags go stale within a day in-season; the registry's default 7-day
# cache showed DJ Moore "Out" for a week after Sleeper had moved him to Q.
REGISTRY_MAX_AGE_DAYS = 0.25
_SNAP_TS = re.compile(r"(\d{8}_\d{6})")


def _stamp(path: str) -> Tuple[int, float]:
    """Sort key: the timestamp in the filename; mtime only for unstamped files.

    The filesystem's mtime is not the board's time. A checkout, copy or restore
    rewrites it, and in 2026 that made the tool read a board that was not the
    newest one for weeks 4-7.
    """
    m = _SNAP_TS.search(os.path.basename(path))
    if m:
        return 1, dt.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").timestamp()
    return 0, os.path.getmtime(path)


def _latest(pattern: str, exclude: str = "derived") -> Optional[Path]:
    files = [f for f in glob.glob(pattern) if exclude not in os.path.basename(f)]
    return Path(max(files, key=_stamp)) if files else None


def _default_week(season_hint: Optional[int]) -> Tuple[int, int]:
    spec = importlib.util.spec_from_file_location(
        "resolve_pipeline_week", REPO_ROOT / "scripts" / "resolve_pipeline_week.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    season, week, _ = mod.resolve_target_week(dt.date.today())
    return (season_hint or season), week


#: Label prefix when our board is missing or thin. Callers (and the banner) key on it.
CONSENSUS_ONLY = "CONSENSUS ONLY"


def _empty_board() -> pd.DataFrame:
    from src.lineup_setter import _ID_COLS, _STAT_COLS

    return pd.DataFrame(columns=_ID_COLS + _STAT_COLS)


def load_ours(
    season: int, week: int, allow_preseason: bool = True
) -> Tuple[pd.DataFrame, str]:
    """Weekly Gold if healthy, else preseason pace. Returns (stat rows, label).

    ``allow_preseason=False`` (the lineup CLI) refuses the pace fallback: season
    totals / 17 know nothing about this week's usage, matchup or injuries, and
    a lineup tool that quietly mixes them in is advising on a different number
    than it prints. It returns an EMPTY board labelled ``CONSENSUS ONLY ...`` so
    the caller advises on Sleeper's projection alone and says so. The waiver
    tools keep the default (they were built around the fallback).
    """
    weekly = _latest(
        str(
            GOLD
            / f"season={season}"
            / f"week={week}"
            / "projections_half_ppr_*.parquet"
        )
    )
    why = f"no weekly board for {season} week {week}"
    if weekly is not None:
        df = pd.read_parquet(weekly)
        skill = (
            df[df["position"].isin(SKILL_POSITIONS)] if "position" in df.columns else df
        )
        if len(skill) >= MIN_WEEKLY_ROWS:
            kind, ts = _stamp(str(weekly))
            made = (
                dt.datetime.fromtimestamp(ts, dt.timezone.utc)
                if kind
                else dt.datetime.fromtimestamp(weekly.stat().st_mtime, dt.timezone.utc)
            )
            age_h = (dt.datetime.now(dt.timezone.utc) - made).total_seconds() / 3600
            fmt = re.search(r"projections_(.+?)_[0-9]{8}_", weekly.name)
            return (
                weekly_gold_to_stats(df).assign(
                    published_format=fmt.group(1) if fmt else None
                ),
                f"weekly Gold {weekly.name} ({age_h:.0f}h old)",
            )
        why = (
            f"newest board {weekly.name} has only {len(skill)} skill rows "
            f"(< {MIN_WEEKLY_ROWS})"
        )
        print(f"WARN: {why}")
    if not allow_preseason:
        return _empty_board(), f"{CONSENSUS_ONLY} ({why})"
    pre = _latest(
        str(GOLD / "preseason" / f"season={season}" / "season_proj_*.parquet")
    )
    if pre is None:
        sys.exit(
            f"No usable projections for {season} week {week}. Generate one:\n"
            f"  python scripts/generate_projections.py --week {week} --season {season} --scoring ppr"
        )
    return (
        preseason_to_weekly(pd.read_parquet(pre)),
        f"preseason pace {pre.name} (season/17)",
    )


def load_injury_snapshots(season: int) -> pd.DataFrame:
    """Every Bronze nflverse injuries snapshot for *season*, with ``snapshot_at``.

    Each file is a full season-to-date pull (one practice status per
    player-week), so the daily snapshots are the only record of how a player's
    practice week went. Refreshed daily by ``daily-sentiment.yml``.
    """
    frames = []
    for f in sorted(
        glob.glob(str(INJURIES / f"season={season}" / "injuries_*.parquet"))
    ):
        m = _SNAP_TS.search(os.path.basename(f))
        if not m:
            continue
        df = pd.read_parquet(f)
        frames.append(
            df.assign(snapshot_at=dt.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S"))
        )
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def sentiment_flags(season: int, week: int) -> Dict[str, str]:
    """``gsis player_id -> "ruled_out,questionable"`` from the week's latest Gold
    sentiment file.

    Returns ``{}`` when *week* has no file. It used to fall back to the latest
    file of ANY week, so a replay or an early-week run showed another week's
    (even a future week's) status flags as this week's news.
    """
    files = sorted(
        glob.glob(
            str(SENTIMENT / f"season={season}" / f"week={week:02d}" / "*.parquet")
        )
    )
    if not files:
        return {}
    df = pd.read_parquet(files[-1])
    flags = [c for c in df.columns if c.startswith("is_")]
    out: Dict[str, str] = {}
    for row in df.itertuples(index=False):
        tags = [c[3:] for c in flags if getattr(row, c)]
        if tags:
            out[str(row.player_id)] = ",".join(tags)
    return out


def injury_context(
    season: int,
    week: int,
    registry: Dict[str, Any],
    gsis_map: Dict[str, str],
    weekly: pd.DataFrame,
) -> InjuryContext:
    """Official report for *week* + who played week-1, for resolve_injury_status."""
    snaps = load_injury_snapshots(season)
    reports, teams = official_reports(snaps, week)
    played_prev = None
    if (
        weekly is not None
        and not weekly.empty
        and {"week", "player_id"} <= set(weekly.columns)
    ):
        if (weekly["week"] == week - 1).any():
            played_prev = set(
                weekly.loc[weekly["week"] == week - 1, "player_id"].astype(str)
            )
    if snaps.empty:
        print(f"Injury report: no {season} snapshots in {INJURIES} — Sleeper tags only")
    else:
        print(
            f"Injury report: week {week} official lines for {len(reports)} players "
            f"({len(teams)} teams); latest snapshot "
            f"{snaps['snapshot_at'].max():%Y-%m-%d %H:%M}"
        )
    return InjuryContext(
        week=week,
        reports=reports,
        teams_reported=teams,
        played_prev=played_prev,
        gsis_by_sleeper=sleeper_to_gsis(registry, gsis_map),
    )


def news_by_sleeper(
    flags_by_gsis: Dict[str, str], registry: Dict[str, Any], gsis_map: Dict[str, str]
) -> Dict[str, str]:
    """Re-key gsis sentiment flags onto Sleeper ids."""
    to_sid = {g: s for s, g in sleeper_to_gsis(registry, gsis_map).items()}
    return {to_sid[g]: f for g, f in flags_by_gsis.items() if g in to_sid}


def load_sleeper_projections(season: int, week: int) -> Dict[str, Dict[str, Any]]:
    """Live Sleeper weekly projections keyed by sleeper player id."""
    url = config.SENTIMENT_CONFIG["sleeper_projections_url"].format(
        season=season, week=week
    )
    raw = sleeper_http.fetch_sleeper_json(url)
    if not raw:
        sys.exit(
            f"Sleeper projections unavailable ({url}) — refusing to recommend on one source."
        )
    if isinstance(
        raw, list
    ):  # defensive: some endpoints return a list of {player_id, stats}
        return {str(x.get("player_id")): (x.get("stats") or x) for x in raw}
    return {
        str(k): (v.get("stats") or v) for k, v in raw.items() if isinstance(v, dict)
    }


def find_my_roster(league_id: str, username: str) -> Dict[str, Any]:
    users = sleeper_http.get_league_users(league_id)
    me = next(
        (
            u
            for u in users
            if str(u.get("display_name", "")).lower() == username.lower()
        ),
        None,
    )
    if me is None:
        sys.exit(
            f"User '{username}' not in league {league_id}: {[u.get('display_name') for u in users]}"
        )
    rosters = sleeper_http.get_league_rosters(league_id)
    mine = next((r for r in rosters if r.get("owner_id") == me["user_id"]), None)
    if mine is None:
        sys.exit(f"No roster owned by {username} in league {league_id}")
    return mine


def last_week_bench_loss(
    league_id: str,
    username: str,
    season: int,
    week: int,
    registry: Mapping[str, Any],
    league: Mapping[str, Any],
) -> str:
    """One line: what last week's lineup left on the bench.

    Measured for the first time on 2026-10-23, after six weeks: a median 26.4
    points a week, of which 53% was already visible on our own board. A loss
    that size went unnoticed because nothing ever reported it, and the lineup
    tool is the one place it cannot be missed -- you are looking at it at
    exactly the moment the same decision comes round again.

    Returns "" when the previous week cannot be scored (week 1, a bye, or no
    matchup data), because an empty string is honest and a zero is not.
    """
    prior = week - 1
    if prior < 1:
        return ""
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "_bl", Path(__file__).resolve().parent / "backtest_lineups.py"
        )
        bl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bl)
        rosters = sleeper_http.fetch_sleeper_json(
            bl.MATCHUPS.format(lid=league_id, week=prior)
        )
        if not rosters:
            return ""
        users = {
            u["user_id"]: u.get("display_name")
            for u in sleeper_http.get_league_users(str(league_id))
        }
        mine = next(
            (
                str(r.get("roster_id"))
                for r in sleeper_http.get_league_rosters(str(league_id))
                if users.get(r.get("owner_id")) == username
            ),
            None,
        )
        roster = next((r for r in rosters if str(r.get("roster_id")) == mine), None)
        if roster is None:
            return ""
        slots = [s for s in (league.get("roster_positions") or []) if s != "BN"]
        positions = {
            sid: str((meta or {}).get("position") or "")
            for sid, meta in registry.items()
        }
        got = bl.week_regret(roster, slots, positions)
        if got is None:
            return ""
        actual, best = got
        lost = max(0.0, best - actual)
        if lost < 0.05:
            return f"\n  week {prior}: perfect lineup — nothing left on the bench."
        swaps = bl.missed_swaps(roster, slots, positions, limit=1)
        detail = ""
        if swaps:
            started, benched, gain = swaps[0]

            def name(sid: str) -> str:
                return str((registry.get(sid) or {}).get("full_name") or sid)

            detail = f" Worst: {name(started)} over {name(benched)} (-{gain:.1f})."
        return (
            f"\n  week {prior}: left {lost:.1f}pt on the bench.{detail}"
            f"\n  (room median is ~24.7pt/wk, so this is only bad if it is much"
            f" worse — scripts/backtest_lineups.py for the season view)"
        )
    except Exception as exc:  # noqa: BLE001 — a note must never break the tool
        return f"\n  (last week's bench loss unavailable: {type(exc).__name__})"


#: ROSTER_CONFIGS uses DST where Sleeper uses DEF.
_SHAPE_TO_SLEEPER_SLOT = {"DST": "DEF", "SFLEX": "SUPER_FLEX"}


def slots_from_shape(preset: Mapping[str, Any]) -> list:
    """A Sleeper-style flat slot list from a preset's ROSTER_CONFIGS shape.

    Sleeper publishes ``roster_positions`` as one entry per slot; ESPN and
    Yahoo do not publish it at all, but the shape is already in
    ``config.ROSTER_CONFIGS`` for every league we play. Bench slots are
    dropped: a lineup tool only allocates starters.
    """
    shape = config.ROSTER_CONFIGS[preset["roster"]]
    out = []
    for slot, count in shape.items():
        if slot == "BN":
            continue
        name = _SHAPE_TO_SLEEPER_SLOT.get(slot, slot)
        out.extend([name] * int(count))
    return out


def scoring_for_preset(preset: Mapping[str, Any]) -> Dict[str, float]:
    """Sleeper-keyed scoring for a league with no live settings feed.

    Mirrors ``waiver_wire.scoring_for`` for the no-league case so both tools
    price a pasted board the same way.
    """
    # The presets carry offensive rules only; without K/DEF rules every kicker
    # and defence would score 0 and tie for the slot.
    return {**KDEF_DEFAULT_SCORING, **scoring_from_format(preset["scoring_format"])}


def resolve_sleeper_id(
    name: str,
    registry: Mapping[str, Any],
    by_name: Mapping[Tuple[str, str], str],
    team: Optional[str] = None,
    position: Optional[str] = None,
) -> Optional[str]:
    """Sleeper id for a roster entry from ESPN/Yahoo/a pasted file, or None.

    A defence is keyed by its team code in Sleeper's registry ("HOU") and named
    differently by every site ("Texans D/ST", "Houston", "Houston Texans"), so
    it resolves through the team code (``team`` from the site, else the nickname
    table) and only then by name. Everyone else resolves by normalised name.
    """
    if str(position or "").upper() in ("DEF", "DST", "D/ST") or "D/ST" in name:
        from src.league_pools import dst_abbr

        abbr = str(team or dst_abbr(name) or "").upper()
        abbr = {"LA": "LAR", "JAC": "JAX", "WSH": "WAS", "OAK": "LV"}.get(abbr, abbr)
        if (registry.get(abbr) or {}).get("position") == "DEF":
            return abbr
    norm = normalize_name(name)
    # Same-name players are never guessed between (a wrong twin that is Out
    # would turn a healthy starter into a MUST FIX the writer files): narrow by
    # position and team, and give up (None) when more than one still matches.
    cands = [
        str(sid)
        for sid, meta in registry.items()
        if isinstance(meta, dict)
        and meta.get("active", True)
        and str(meta.get("position") or "") in SKILL_POSITIONS | {"K"}
        and normalize_name(
            meta.get("full_name")
            or " ".join(p for p in (meta.get("first_name"), meta.get("last_name")) if p)
        )
        == norm
    ]
    if len(cands) > 1:
        for attr, want in (("position", position), ("team", team)):
            if want:
                narrowed = [
                    c
                    for c in cands
                    if str(registry[c].get(attr) or "").upper() == str(want).upper()
                ]
                cands = narrowed or cands
        if len(cands) > 1:
            teams = ", ".join(f"{c}/{registry[c].get('team')}" for c in cands)
            print(
                f"  AMBIGUOUS NAME: '{name}' matches several active players "
                f"({teams}): left unresolved, no move is generated for them"
            )
            return None
    if cands:
        return cands[0]
    return next((sid for (n, _pos), sid in by_name.items() if n == norm), None)


def roster_from_names(names: Sequence[str], registry: Mapping[str, Any]) -> list:
    """Sleeper ids for a list of player names.

    Unresolvable names are reported rather than dropped silently: a missing
    starter changes the lineup, and a fullback that our registry has no entry
    for is a known gap, not a surprise. Kickers and D/ST resolve now.
    """
    _by_gsis, by_name = build_id_maps(dict(registry))
    ids, missing = [], []
    for raw in names:
        name = str(raw).split("#", 1)[0].strip()
        if not name:
            continue
        hit = resolve_sleeper_id(name, registry, by_name)
        if hit is None:
            missing.append(name)
        else:
            ids.append(hit)
    if missing:
        print(f"  not in the Sleeper registry (skipped): {', '.join(missing)}")
    return ids


def roster_from_file(path: Path, registry: Mapping[str, Any]) -> list:
    """Sleeper ids for the names in a pasted roster file."""
    return roster_from_names(
        Path(path).read_text(encoding="utf-8").splitlines(), registry
    )


def _yahoo_grant_present() -> bool:
    """True when a Yahoo app credential and a stored grant are both on disk.

    Checked before demanding ``--roster-file`` so Feetball stops needing a
    pasted roster the moment the one-time grant exists.
    """
    from dotenv import load_dotenv

    load_dotenv()
    from src.yahoo_oauth import YahooOAuth

    manager = YahooOAuth()
    return manager.has_credentials() and os.path.exists(manager.token_path)


def yahoo_live_lineup(
    league_id: str,
    team_id: str,
    registry: Mapping[str, Any],
    roster_positions: Sequence[str],
) -> Optional[Dict[str, Any]]:
    """Our Yahoo roster AND the lineup actually set, as Sleeper ids.

    Yahoo's read-only Fantasy API went live for this app on 2026-10-28. Before
    it, the pasted ``--roster-file`` was the only source and went stale without
    saying so: the week-8 2026 file was missing a starting QB, a WR1, the
    kicker and the defense. Reading live also exposes an *unfilled* slot --
    the Feetball DEF slot was empty with the Bengals on the bench, which a
    names-only file cannot represent at all.

    Writes remain unavailable (vendor verdict 2026-10-26), so the deltas this
    enables are real but must be applied by hand.

    Returns None when the grant is absent or the roster cannot be read, so the
    caller falls back to the file.
    """
    from src.yahoo_league import fetch_team_roster

    roster = fetch_team_roster(str(league_id), str(team_id))
    if not roster:
        return None

    _by_gsis, by_name = build_id_maps(dict(registry))
    sid_by_name: Dict[str, str] = {}
    for player in roster:
        hit = resolve_sleeper_id(
            player["name"],
            registry,
            by_name,
            team=player.get("team"),
            position=player.get("position"),
        )
        if hit:
            sid_by_name[player["name"]] = hit

    labels = [s for s in roster_positions if str(s).upper() not in _SKIP_SLOTS]
    by_slot: Dict[str, list] = {}
    for player in roster:
        by_slot.setdefault(str(player["slot"]).upper(), []).append(player["name"])
    starters = []
    for label in labels:
        queue = by_slot.get(str(label).upper()) or []
        sid = ""
        while queue and not sid:
            sid = sid_by_name.get(queue.pop(0), "")
        starters.append(sid or "0")

    print(f"  roster + lineup: read live from Yahoo ({len(roster)} players)")
    return {
        "players": list(sid_by_name.values()),
        "starters": starters,
        "roster": roster,
    }


def _espn_team_pos(
    payload: Mapping[str, Any], team_id: int
) -> Dict[int, Tuple[Any, Any]]:
    """``{playerId: (NFL team code, position)}`` for one ESPN team, to pin twins."""
    from src.espn_league import POSITION_ID_MAP, PRO_TEAM_MAP

    team = next((t for t in (payload.get("teams") or []) if t.get("id") == team_id), {})
    out: Dict[int, Tuple[Any, Any]] = {}
    for entry in (team.get("roster") or {}).get("entries") or []:
        pool = entry.get("playerPoolEntry") or {}
        pid = pool.get("id") or entry.get("playerId")
        player = pool.get("player") or {}
        if pid is not None:
            out[int(pid)] = (
                PRO_TEAM_MAP.get(player.get("proTeamId")),
                POSITION_ID_MAP.get(player.get("defaultPositionId")),
            )
    return out


def espn_live_lineup(
    league_id: int,
    season: int,
    registry: Mapping[str, Any],
    roster_positions: Sequence[str],
) -> Optional[Dict[str, Any]]:
    """Our ESPN roster AND the lineup actually set, as Sleeper ids.

    Before cookies, ESPN "published no lineup without a login", so the tool
    could only print a recommendation and the SWAP rule had nothing to compare
    against. It does now, which makes ESPN behave like Sleeper: the table shows
    deltas against the real lineup, and the writer can file exactly those.

    Returns None when cookies are absent or the team cannot be identified.
    """
    from dotenv import load_dotenv

    load_dotenv()
    from src.espn_league import cookies_from_env, fetch_league, find_my_team_id
    from src.espn_lineup import LINEUP_SLOT_MAP, espn_names_by_id, espn_slots_by_id

    cookies = cookies_from_env()
    if not cookies.get("SWID") or not cookies.get("espn_s2"):
        return None
    payload = fetch_league(
        league_id, season, views=["mRoster", "mTeam"], cookies=cookies
    )
    team_id = find_my_team_id(payload, cookies.get("SWID", ""))
    if team_id is None:
        return None

    names = espn_names_by_id(payload, team_id)
    slots = espn_slots_by_id(payload, team_id)
    _by_gsis, by_name = build_id_maps(dict(registry))
    sid_by_pid: Dict[int, str] = {}
    meta_by_pid = _espn_team_pos(payload, team_id)
    for pid, name in names.items():
        team_code, pos_code = meta_by_pid.get(pid, (None, None))
        hit = resolve_sleeper_id(
            name, registry, by_name, team=team_code, position=pos_code
        )
        if hit:
            sid_by_pid[pid] = hit

    labels = [s for s in roster_positions if str(s).upper() not in _SKIP_SLOTS]
    by_label: Dict[str, list] = {}
    for pid, slot_id in slots.items():
        # ESPN calls slot 16 "DST"; slots_from_shape names it "DEF". Same rename,
        # or the started D/ST never matches and reads as an empty slot.
        label = LINEUP_SLOT_MAP.get(slot_id, "")
        by_label.setdefault(_SHAPE_TO_SLEEPER_SLOT.get(label, label), []).append(pid)
    starters = []
    for label in labels:
        queue = by_label.get(str(label).upper()) or by_label.get(str(label)) or []
        sid = ""
        while queue and not sid:
            sid = sid_by_pid.get(queue.pop(0), "")
        starters.append(sid or "0")

    print(f"  roster + lineup: read live from ESPN ({len(names)} players)")
    return {
        "players": [sid for sid in sid_by_pid.values()],
        "starters": starters,
        "team_id": team_id,
        "payload": payload,
    }


def roster_from_espn(
    league_id: int, season: int, registry: Mapping[str, Any]
) -> Optional[list]:
    """Sleeper ids for our LIVE ESPN roster, or None when cookies are absent.

    A pasted file is a snapshot of whenever someone last pasted it. The one in
    the repo on 2026-10-24 was two days old and already wrong in six places --
    it still listed three players we had dropped and missed the three we added
    on waivers, so the lineup it produced was for a team we no longer had.
    With cookies, ESPN will just tell us.
    """
    from dotenv import load_dotenv

    load_dotenv()
    from src.espn_league import cookies_from_env, fetch_league, find_my_team_id
    from src.espn_lineup import espn_names_by_id

    cookies = cookies_from_env()
    if not cookies.get("SWID") or not cookies.get("espn_s2"):
        return None
    payload = fetch_league(
        league_id, season, views=["mRoster", "mTeam"], cookies=cookies
    )
    team_id = find_my_team_id(payload, cookies.get("SWID", ""))
    if team_id is None:
        return None
    names = list(espn_names_by_id(payload, team_id).values())
    print(f"  roster: {len(names)} players read live from ESPN")
    return roster_from_names(names, registry)


def recommended_starters(rows: Sequence[Any], roster_positions: Sequence[str]) -> list:
    """A starters list in ``roster_positions`` order, from the optimizer.

    Sleeper tells us which players are currently started, so the tool can show
    deltas against a real lineup. ESPN and Yahoo tell us nothing without a
    login, so there is no lineup to compare against — the honest output there
    is the lineup we RECOMMEND, allocated by the same optimizer, with the
    comparison left to the reader's own screen.

    Fills every slot the optimizer knows (SUPER_FLEX, K and DEF included), never
    starts a player who cannot score this week, and marks a slot nobody
    eligible can fill with ``"0"``.
    """
    return optimal_starters(rows, roster_positions)


# Our Sleeper-style slot labels that ESPN names differently.
_ESPN_ALIAS = {
    "SUPER_FLEX": "OP",
    "SUPERFLEX": "OP",
    "WRRB_FLEX": "RB/WR",
    "REC_FLEX": "WR/TE",
}


def espn_write(
    preset: Mapping[str, Any],
    deltas: Sequence[Any],
    espn_live: Mapping[str, Any],
    season: int,
    week: int,
    apply_changes: bool,
    write_p: float = WRITE_P,
    must_fix_moves: Sequence[SlotMove] = (),
) -> int:
    """File exactly the SWAPs and MUST FIX moves the report just printed. Nothing else.

    The writer files only what the report printed as a SWAP, never the
    optimizer's full allocation, and it asks for more than the report does: a
    SWAP is filed only at P >= ``WRITE_P`` (0.60). The report calls 53% a SWAP
    because the expected gain is positive; a script that moves your lineup for
    you should want a clearer edge. Filing a move the tool declined to
    recommend out loud is a surprise, and a surprise in a lineup is
    indistinguishable from a bug. LEAN is too close to call and CHECK STATUS
    means a Sleeper injury tag the official report has not confirmed:
    automating those would be automating the uncertainty away.

    A MUST FIX move (a starter on bye or ruled out, swapped for the best live
    bench player) is filed the same way: it is printed first, and it is the one
    move no projection source argues with. The repair arrives as
    ``must_fix_moves`` (:func:`src.lineup_setter.slot_moves`: the diff of the
    lineup set and the repaired one), so an EMPTY slot being filled and a
    starter shifting slots to make room are filed too. The fileable SWAPs are
    applied on top, per player, so the batch takes each player from his ESPN
    slot now to his final slot. A move that cannot be expressed to ESPN (an
    unknown slot label, a player we cannot name) is printed as BLOCKED and
    nothing is filed -- never silently dropped.

    Run with ``--swap-p 0.5 --write-p 0.5`` to file every edge the optimizer sees.
    """
    from dotenv import load_dotenv

    load_dotenv()
    from src.espn_league import cookies_from_env, submit_lineup
    from src.espn_lineup import (
        BENCH_SLOT,
        SLOT_LABEL_TO_ID,
        describe_moves,
        espn_names_by_id,
        espn_roster_index,
        espn_slots_by_id,
        resolve_players,
    )

    league_id = int(str(preset.get("league_id") or 0))
    team_id = int(espn_live["team_id"])
    payload = espn_live["payload"]
    index = espn_roster_index(payload, team_id)
    slots = espn_slots_by_id(payload, team_id)
    names_by_pid = espn_names_by_id(payload, team_id)

    def fileable(d: Any) -> bool:
        if getattr(d, "verdict", "") == "MUST FIX":
            return True
        return getattr(d, "verdict", "") == "SWAP" and (d.p or 0.0) >= write_p

    swaps = [d for d in deltas if fileable(d)]
    skipped = [d for d in deltas if not fileable(d)]

    print()
    print(f"ESPN lineup — league {league_id}, team {team_id}, week {week}")
    for d in skipped:
        print(
            f"  not filing ({d.verdict}): {d.in_player.name} over {d.out_player.name}"
        )
    # Compose per player: the repair's moves first, then the fileable swaps on
    # the repaired lineup, keeping each player's first origin and last target.
    plan: Dict[str, list] = {}  # key -> [player row, from label, to label]

    def step(m: SlotMove) -> None:
        key = m.player.sleeper_id if m.player is not None else f"?{m.player_id}"
        if key in plan:
            plan[key][2] = m.to_slot
        else:
            plan[key] = [m, m.from_slot, m.to_slot]

    for m in must_fix_moves:
        step(m)
    for d in swaps:
        step(SlotMove(d.out_player, d.slot, None))
        step(SlotMove(d.in_player, None, d.slot))
    plan = {k: v for k, v in plan.items() if v[1] != v[2]}
    if not plan:
        print("  no SWAPs or MUST FIX moves — the lineup already matches the report")
        return 0

    moves, problems = [], []
    resolved: Dict[str, tuple] = {}  # key -> (espn pid, espn slot now)
    for key, (m, a, _b) in plan.items():
        if m.player is None:
            problems.append(
                f"slot {a or 'BN'} holds player id {m.player_id}, whom we cannot "
                "name; set that slot by hand"
            )
            continue
        got, unresolved = resolve_players([m.player.name], index)
        if unresolved:
            problems.append(f"no ESPN player for {', '.join(unresolved)}")
            continue
        pid = got[m.player.name]
        now = slots.get(pid)
        if a is not None and (now is None or now == BENCH_SLOT):
            problems.append(f"{m.player.name} is not starting on ESPN")
            continue
        if a is None and now != BENCH_SLOT:
            problems.append(f"{m.player.name} is not on the ESPN bench")
            continue
        resolved[key] = (pid, now)
    # Our slot label -> ESPN lineupSlotId, read off the players leaving each
    # label (exact for this league); the static map covers a slot nobody leaves.
    espn_slot: Dict[str, int] = {}
    for key, (pid, now) in resolved.items():
        a = plan[key][1]
        if a is not None:
            espn_slot.setdefault(str(a).upper(), now)
    for key, (pid, now) in resolved.items():
        b = plan[key][2]
        if b is None:
            moves.append((pid, now, BENCH_SLOT))
            continue
        label = str(b).upper()
        target = espn_slot.get(
            label, SLOT_LABEL_TO_ID.get(_ESPN_ALIAS.get(label, label))
        )
        if target is None:
            problems.append(
                f"cannot express moving {plan[key][0].player.name} to {b} on ESPN "
                "(no ESPN slot for that label); set it by hand"
            )
            continue
        moves.append((pid, now, target))

    for line in describe_moves(moves, names_by_pid):
        print("  " + line)
    if problems:
        print()
        for why in problems:
            print(f"  BLOCKED: {why}")
        print("  Nothing was filed.")
        return 1
    if not apply_changes:
        print()
        print(f"  {len(moves)} move(s) — DRY RUN. Add --apply to file them.")
        return 0

    cookies = cookies_from_env()
    result = submit_lineup(league_id, season, team_id, week, moves, cookies)
    if result.get("status") == 0 or result.get("errors"):
        for why in result.get("errors") or [["", "refused"]]:
            print(f"  NOT FILED: {why[-1]}")
        return 1
    from src.espn_league import current_lineup_slots

    after = current_lineup_slots(league_id, season, team_id, week, cookies)
    landed = sum(1 for pid, _a, b in moves if after.get(pid) == b)
    print(
        f"  filed: HTTP {result.get('status')} — "
        f"{landed}/{len(moves)} moves confirmed on read-back"
    )
    return 0 if landed == len(moves) else 1


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--league", required=True, help="LEAGUE_PRESETS key (e.g. mantis)")
    ap.add_argument(
        "--week", type=int, help="NFL week (default: upcoming week per schedule)"
    )
    ap.add_argument("--season", type=int, help="Season (default: current)")
    ap.add_argument("--user", help="Sleeper display name (default: preset my_user)")
    ap.add_argument(
        "--roster-file",
        type=Path,
        help="ESPN/Yahoo: your roster, one player name per line (the same "
        "file the waiver report takes). Slots and scoring come from "
        "LEAGUE_PRESETS, so no login is needed.",
    )
    ap.add_argument(
        "--swap-p",
        type=float,
        default=SWAP_P,
        help="SWAP when P(bench player outscores the starter) is at least this",
    )
    ap.add_argument(
        "--lean-p",
        type=float,
        default=LEAN_P,
        help="LEAN (shown, never applied) at this probability or better",
    )
    ap.add_argument(
        "--write-p",
        type=float,
        default=WRITE_P,
        help="--espn-write files a SWAP only at this probability or better",
    )
    ap.add_argument(
        "--espn-write",
        action="store_true",
        help="ESPN only: diff the recommended lineup against the live one and "
        "print the moves. Prints only; add --apply to file them.",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="With --espn-write, actually set the lineup on ESPN.",
    )
    args = ap.parse_args(argv)

    try:
        preset = config.our_league(args.league)
    except (KeyError, ValueError) as exc:
        sys.exit(exc.args[0])
    platform = preset.get("platform")
    espn_live: Optional[Dict[str, Any]] = None
    yahoo_live: Optional[Dict[str, Any]] = None
    espn_cookies_present = bool(
        os.environ.get("ESPN_S2") and os.environ.get("ESPN_SWID")
    )
    if not espn_cookies_present:
        # .env is only loaded further down, where the ESPN paths need it.
        from dotenv import load_dotenv

        load_dotenv()
        espn_cookies_present = bool(
            os.environ.get("ESPN_S2") and os.environ.get("ESPN_SWID")
        )
    # ESPN publishes its roster to a logged-in caller, so the pasted file is
    # only needed when we have no cookies.
    yahoo_grant = platform == "yahoo" and _yahoo_grant_present()
    if (
        platform != "sleeper"
        and not args.roster_file
        and not (
            platform == "espn" and espn_cookies_present and preset.get("league_id")
        )
        and not (yahoo_grant and preset.get("league_id") and preset.get("my_team_id"))
    ):
        sys.exit(
            f"{args.league} is on {platform}, which publishes no roster we can read "
            "without a login. Pass --roster-file with your roster (one name per "
            "line) — the same file the waiver report takes. Slots and scoring come "
            "from LEAGUE_PRESETS, projections from our board plus Sleeper's, so "
            "nothing else is needed:\n"
            f"  python scripts/set_lineups.py --league {args.league} "
            f"--roster-file data/draft/{args.league}_2026_roster.txt"
        )
    username = args.user or preset.get("my_user") or args.league
    if platform == "sleeper" and not username:
        sys.exit("Pass --user <Sleeper display name> (preset has no my_user).")

    if args.season and args.week:
        season, week = args.season, args.week
    else:
        season, week = _default_week(args.season)
        week = args.week or week
    league_id = str(preset["league_id"])

    league = sleeper_http.get_league(league_id)
    registry = load_sleeper_players(max_age_days=REGISTRY_MAX_AGE_DAYS)
    if platform == "sleeper":
        if not league:
            sys.exit(f"Sleeper league {league_id} unavailable.")
        roster_positions = league.get("roster_positions") or []
        scoring = league.get("scoring_settings") or {}
        mine = find_my_roster(league_id, username)
    else:
        # ESPN and Yahoo expose no roster without a login, but the shape and
        # the scoring are already in LEAGUE_PRESETS and the roster is the same
        # pasted file the waiver report takes. Two of three teams had no
        # lineup tool at all purely because nobody wired this path.
        roster_positions = slots_from_shape(preset)
        scoring = scoring_for_preset(preset)
        espn_live = (
            espn_live_lineup(
                int(str(preset.get("league_id") or 0)),
                season,
                registry,
                roster_positions,
            )
            if platform == "espn" and preset.get("league_id")
            else None
        )
        yahoo_live = (
            yahoo_live_lineup(
                str(preset.get("league_id") or ""),
                str(preset.get("my_team_id") or ""),
                registry,
                roster_positions,
            )
            if yahoo_grant and preset.get("league_id") and preset.get("my_team_id")
            else None
        )
        live = espn_live or yahoo_live
        if live:
            # The live read wins: a pasted file is only as fresh as the last
            # paste, and a lineup built for a team you no longer have is wrong
            # in a way no optimizer can recover from.
            mine = {
                "players": live["players"],
                "starters": live["starters"],
            }
        elif args.roster_file:
            mine = {"players": roster_from_file(args.roster_file, registry)}
        else:
            sys.exit(
                f"{args.league}: could not read the roster live and no "
                "--roster-file was given. For Yahoo, run "
                "`python scripts/yahoo_auth.py --check` to see whether the "
                "grant is still good."
            )

    ours_df, ours_label = load_ours(season, week, allow_preseason=False)
    consensus_only = ours_label.startswith(CONSENSUS_ONLY)
    banner = (
        f"*** {ours_label}\n"
        "*** Every projection below is Sleeper's, re-scored under this league's "
        "rules. Our model is NOT in this advice."
        if consensus_only
        else None
    )
    roster_files = sorted(
        glob.glob(str(ROSTERS / "season=*" / "**" / "*.parquet"), recursive=True)
    )
    rosters = (
        pd.concat([pd.read_parquet(f) for f in roster_files], ignore_index=True)
        if roster_files
        else pd.DataFrame()
    )
    weekly_files = sorted(
        glob.glob(str(REPO_ROOT / "data/bronze/players/weekly/season=*/*.parquet"))
    )
    weekly = pd.read_parquet(weekly_files[-1]) if weekly_files else pd.DataFrame()
    gsis_map = roster_gsis_map(rosters)
    ours = ours_by_sleeper_id(
        score_ours(ours_df, scoring, adjust_published=True),
        registry,
        gsis_map=gsis_map,
        full_names=full_name_map(rosters, weekly),
    )
    this_season_weekly = (
        weekly[weekly["season"] == season] if "season" in weekly.columns else weekly
    )
    sleeper_proj = load_sleeper_projections(season, week)

    sched_file = _latest(
        str(SCHEDULES / f"season={season}" / "*.parquet"), exclude="\0"
    )
    kickoffs = (
        kickoffs_for_week(pd.read_parquet(sched_file), week) if sched_file else {}
    )
    if not kickoffs:
        print(f"WARN: no schedule for {season} week {week}; lock/bye flags disabled")

    injury_ctx = injury_context(season, week, registry, gsis_map, this_season_weekly)
    rows = build_rows(
        player_ids=[
            p for p in mine.get("players") or [] if p not in (mine.get("taxi") or [])
        ],
        starters=mine.get("starters") or [],
        roster_positions=roster_positions,
        registry=registry,
        ours=ours,
        sleeper_proj=sleeper_proj,
        scoring_settings=scoring,
        kickoffs=kickoffs,
        now=dt.datetime.now(tz=ET),
        injury_ctx=injury_ctx,
        news=news_by_sleeper(sentiment_flags(season, week), registry, gsis_map),
    )
    if platform != "sleeper" and not (mine.get("starters")):
        # Second pass: the first had no starters to key off, so everything
        # rendered as bench. Allocate the recommendation and rebuild.
        mine["starters"] = recommended_starters(rows, roster_positions)
        rows = build_rows(
            player_ids=[p for p in mine.get("players") or []],
            starters=mine["starters"],
            roster_positions=roster_positions,
            registry=registry,
            ours=ours,
            sleeper_proj=sleeper_proj,
            scoring_settings=scoring,
            kickoffs=kickoffs,
            injury_ctx=injury_ctx,
            news=news_by_sleeper(sentiment_flags(season, week), registry, gsis_map),
        )
    mismatched = [r for r in rows if r.schedule_mismatch]
    if mismatched:
        print(
            f"WARN: schedule mismatch -- the {season} week {week} schedule has no game "
            f"for {', '.join(sorted({r.team for r in mismatched}))} but Sleeper projects "
            f"{', '.join(r.name for r in mismatched)}. Not treated as bye; check the "
            "schedule file before trusting any BYE line."
        )
    rec = recommend(
        rows,
        roster_positions,
        mine.get("starters") or [],
        swap_p=args.swap_p,
        lean_p=args.lean_p,
    )
    deltas = rec.deltas
    header = (
        f"{league.get('name', league_id)} — {username} — {season} week {week} "
        f"(SWAP at P>={args.swap_p:.2f}"
        + (f", LEAN at P>={args.lean_p:.2f}" if args.lean_p < args.swap_p else "")
        + ")"
    )
    print(
        render(rows, deltas, header, ours_label, must_fix=rec.must_fix, banner=banner)
    )
    if platform != "sleeper":
        # The delta line below render() says "no bench player beats a starter",
        # which reads as "your lineup is fine". On a pasted roster there IS no
        # current lineup to compare against — the whole table is a
        # recommendation, and saying otherwise would be a claim we cannot make.
        unfilled = [
            slot
            for slot, pid in zip(
                [p for p in roster_positions if str(p).upper() not in _SKIP_SLOTS],
                mine.get("starters") or [],
            )
            if pid == "0"
        ]
        if not (espn_live or yahoo_live):
            print(
                f"\n  NOTE: {platform} publishes no lineup without a login, so the SLOT"
                " column above is\n  what we RECOMMEND, not what you have set."
                " Compare it against your own screen."
            )
        elif yahoo_live:
            print(
                "\n  NOTE: the lineup above is the one actually set on Yahoo, so the"
                " deltas are real.\n  Yahoo's API is read-only (vendor verdict"
                " 2026-10-26), so apply them yourself."
            )
        if unfilled:
            print(
                f"  Could not fill: {', '.join(unfilled)} — nobody on this roster is"
                " eligible.\n  scripts/stream_dst_k.py ranks the K/DEF pool to pick one up."
            )
        if yahoo_live:
            # "Could not fill" above means OUR registry cannot model the slot.
            # A slot nobody occupies on Yahoo is a different, worse thing: it
            # scores zero on Sunday, and a names-only roster file could never
            # show it. Week 8 2026 found DEF empty with the Bengals benched.
            from src.yahoo_league import starters_by_slot

            occupancy = starters_by_slot(
                yahoo_live["roster"],
                [p for p in roster_positions if str(p).upper() not in _SKIP_SLOTS],
            )
            empty = [slot for slot, names in occupancy.items() if not names]
            if empty:
                print(
                    f"  EMPTY ON YAHOO: {', '.join(empty)} — no player is in"
                    " that slot, so it scores 0.\n  Fill it from your bench"
                    " before kickoff."
                )
    gaps = unmodeled_offense_keys(scoring)
    if gaps:
        print(f"\n  note: OURS cannot model {', '.join(gaps)} (Sleeper side does)")
    print(last_week_bench_loss(league_id, username, season, week, registry, league))

    if args.espn_write:
        if platform != "espn":
            print(f"\n--espn-write only applies to ESPN leagues ({platform} given)")
            return 1
        if not espn_live:
            print("\n--espn-write needs ESPN_S2 / ESPN_SWID in .env")
            return 1
        return espn_write(
            preset=preset,
            deltas=list(deltas),
            espn_live=espn_live,
            season=season,
            week=week,
            apply_changes=args.apply,
            write_p=args.write_p,
            must_fix_moves=slot_moves(
                rows, roster_positions, mine.get("starters") or [], rec.repaired
            ),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
