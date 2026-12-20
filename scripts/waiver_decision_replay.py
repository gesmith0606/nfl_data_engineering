#!/usr/bin/env python3
"""Read-only replay of the season's waiver decisions for all three leagues.

    python scripts/waiver_decision_replay.py --season 2026
    python scripts/waiver_decision_replay.py --season 2026 --league mantis --no-network

P0 of ``.planning/TEAM_MANAGEMENT_INTELLIGENCE.md``. Reads, never writes to a
fantasy site, never tunes anything. Writes four files under ``--out``:

* ``coverage.csv`` — per league x week: what is on disk / readable for that
  waiver run, and a one-word replayability grade.
* ``decisions.csv`` — per league x week x add: the initial recommendation
  (archived record or reconstruction), the human edit and its reason, the
  submitted claim (ledger retries collapsed), the platform result, rival
  bids, and the next 1/2/4 weeks' actual points.
* ``misses.csv`` — free agents at the cutoff ranked by hindsight lineup gain
  (an UPPER BOUND that knows the results; never a feature), with the first
  stage at which each one fell out.
* ``summary.md`` — sample sizes, unknowns, reconciliation, cost by stage.

Inputs: ``data/waivers/reports`` records, ``data/draft/claims_week*.yaml``
(plus versions only in git history), ``data/draft/claims_ledger.jsonl``,
Sleeper's public API (cached in ``data/cache/sleeper/<league_id>/`` by
``src/waiver_replay.py``), ESPN's read API with the ``.env`` cookies (cached
under ``--out``/cache/espn), git-history pool snapshots, weekly boards,
``gameday_inputs`` Sleeper snapshots, Bronze sentiment news and Bronze weekly
actuals. Yahoo's transaction log has no headless reader here, so Feetball
outcomes come from the ledger read-back alone.

The default ``--out`` is ``data/cache/waiver_replay/season=YYYY`` because it is
gitignored in full (``output/`` is only partly ignored, and these tables hold
private league material).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import json
import logging
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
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

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from src import config, sleeper_http  # noqa: E402
from src import recommendation_backtest as rb  # noqa: E402
from src import waiver_decisions as wd  # noqa: E402
from src import waiver_scorecard as sc  # noqa: E402
from src.league_scoring import scoring_from_format  # noqa: E402
from src.lineup_setter import (  # noqa: E402
    full_name_map,
    ours_by_sleeper_id,
    roster_gsis_map,
    score_ours,
    score_sleeper_stats,
    weekly_gold_to_stats,
)
from src.scoring_calculator import calculate_fantasy_points_df  # noqa: E402
from src.waiver_claims import ClaimsFileError, load_claims  # noqa: E402
from src.waiver_replay import (  # noqa: E402
    last_complete_week,
    latest_weekly,
    load_replay,
    schedule,
    week1_start_ms,
)

logger = logging.getLogger("waiver_decision_replay")

LEAGUES = ("mantis", "la_liga", "feetball")
SKILL = ("QB", "RB", "WR", "TE")
#: Misses below this hindsight gain are not attributed (noise).
MIN_GAIN = 5.0
TOP_MISSES = 15
#: player key -> display name, from Bronze weekly (filled by bronze_points)
BRONZE_DISPLAY: Dict[str, str] = {}
SLEEPER_API = "https://api.sleeper.app/v1"
#: Where the replay's working-tree inputs live: claims files, ledger, records,
#: news, boards, gameday snapshots, the registry. Tests point it at a tmp dir.
DATA_ROOT = REPO_ROOT
#: Read claims files and pool snapshots from git history too (tests: False).
GIT_HISTORY = True


def registry_path() -> Path:
    """The Sleeper player registry cache (src/sleeper_player_map._CACHE_PATH)."""
    return DATA_ROOT / "data" / "bronze" / "players" / "sleeper_players.json"


#: The leagues' presets, claims files, pool files and ledger are this season's.
SUPPORTED_SEASONS = (2026,)
ESPN_PLAYERS_URL = (
    "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/players"
)
_STAMP = re.compile(r"(\d{8}_\d{6})")
_READ_DATE = re.compile(r"\b(?:read|as drafted)\b[^\n]{0,30}?(\d{4}-\d{2}-\d{2})", re.I)


# ---------------------------------------------------------------- small utils


def _stamp_ms(name: str) -> Optional[int]:
    m = _STAMP.search(name)
    if not m:
        return None
    t = dt.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").replace(
        tzinfo=dt.timezone.utc
    )
    return int(t.timestamp() * 1000)


def _git(*args: str) -> str:
    if not GIT_HISTORY:
        return ""
    done = subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    return done.stdout if done.returncode == 0 else ""


def _rel(path: Any) -> str:
    try:
        return str(Path(path).resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _fmt(v: Any) -> Any:
    if isinstance(v, float):
        return f"{v:.2f}"
    if v is None:
        return ""
    return v


def _write_csv(
    path: Path, rows: Sequence[Mapping[str, Any]], cols: Sequence[str]
) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            w.writerow([_fmt(r.get(c)) for c in cols])


# ---------------------------------------------------------------- inputs


def load_records(season: int) -> List[Dict[str, Any]]:
    """Every saved waiver report record, oldest first."""
    out = []
    pattern = DATA_ROOT / f"data/waivers/reports/*/season={season}/week=*/report_*.json"
    for f in sorted(glob.glob(str(pattern))):
        rec = json.loads(Path(f).read_text(encoding="utf-8"))
        rec["file"] = _rel(f)
        out.append(rec)
    return out


def load_claim_files() -> List[Tuple[int, str, str]]:
    """``(week, source, text)`` for every claims YAML on disk or in git history."""
    out: Dict[int, Tuple[int, str, str]] = {}
    for f in sorted(glob.glob(str(DATA_ROOT / "data/draft/claims_week*.yaml"))):
        wk = int(re.search(r"claims_week(\d+)", f).group(1))
        out[wk] = (wk, _rel(f), Path(f).read_text(encoding="utf-8"))
    names = _git("log", "--all", "--format=", "--name-only", "--", "data/draft/")
    for path in sorted(
        {p for p in names.split() if re.search(r"claims_week\d+\.yaml$", p)}
    ):
        wk = int(re.search(r"claims_week(\d+)", path).group(1))
        if wk in out:
            continue
        sha = _git(
            "log", "--all", "-1", "--format=%H", "--diff-filter=AM", "--", path
        ).strip()
        text = _git("show", f"{sha}:{path}") if sha else ""
        if text:
            out[wk] = (wk, f"git {sha[:9]}:{path}", text)
    return [out[k] for k in sorted(out)]


def load_ledger() -> List[Dict[str, Any]]:
    path = DATA_ROOT / "data/draft/claims_ledger.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(x)
        for x in path.read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]


def season_ledger(
    rows: Sequence[Mapping[str, Any]], season: int, week1_start: int
) -> List[Dict[str, Any]]:
    """Ledger rows of ``season``: its recorded season, else (legacy rows)
    a timestamp between two weeks before week 1 and the end of week 22."""
    lo = week1_start - 2 * sc.WEEK_MS
    hi = week1_start + 22 * sc.WEEK_MS
    out = []
    for r in rows:
        if r.get("season") is not None:
            if int(r["season"]) == season:
                out.append(dict(r))
        elif lo <= wd.ledger_ms(str(r["ts"])) < hi:
            out.append(dict(r))
    return out


def version_read_ms(head: str, subject: str, commit_ms: int) -> int:
    """When a committed pool file was read: its ``read YYYY-MM-DD`` stamp.

    A date on the commit's own (ET) day is the commit time, so same-day
    revisions keep their commit order (a noon guess could put a later,
    verified file before an earlier partial one). An earlier date is noon ET
    of that day; no date is the commit time.
    """
    m = _READ_DATE.search(head) or _READ_DATE.search(subject)
    if not m:
        return commit_ms
    day = pd.Timestamp(commit_ms, unit="ms", tz="UTC").tz_convert(wd.LEDGER_TZ)
    if m.group(1) == day.strftime("%Y-%m-%d"):
        return commit_ms
    return min(commit_ms, wd.ledger_ms(f"{m.group(1)}T12:00:00"))


def file_versions(path: str) -> List[Dict[str, Any]]:
    """Every committed version of a pool file with the time it was read.

    The read time is the header's / commit message's ``read YYYY-MM-DD``.
    A date-only stamp on the commit's own (ET) day is the commit time, so
    same-day revisions keep their commit order; an earlier date is taken as
    noon ET of that day. A header that says ``PARTIAL`` marks the version
    ``partial``.
    """
    out = []
    log = _git("log", "--format=%H%x09%ct%x09%s", "--", path)
    for line in log.splitlines():
        sha, ct, subject = line.split("\t", 2)
        text = _git("show", f"{sha}:{path}")
        head = "\n".join(text.splitlines()[:3])
        commit_ms = int(ct) * 1000
        read_ms = version_read_ms(head, subject, commit_ms)
        out.append(
            {
                "sha": sha[:9],
                "read_ms": read_ms,
                "commit_ms": commit_ms,
                "partial": "PARTIAL" in head.upper(),
                "text": text,
            }
        )
    return sorted(out, key=lambda v: (v["read_ms"], v["commit_ms"]))


def snapshot_for(
    versions: Sequence[Mapping[str, Any]], cutoff: int
) -> Optional[Mapping[str, Any]]:
    """The newest version read within ``SNAPSHOT_MAX_AGE_MS`` before ``cutoff``."""
    ok = [
        v for v in versions if cutoff - wd.SNAPSHOT_MAX_AGE_MS <= v["read_ms"] < cutoff
    ]
    return ok[-1] if ok else None


def _day(version: Mapping[str, Any]) -> str:
    return wd.ms_to_iso(version["read_ms"])[:10]


def name_lines(text: str) -> List[str]:
    return [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def load_news() -> List[Dict[str, Any]]:
    """Bronze sentiment articles with publish time and the capture file's time."""
    docs: Dict[str, Dict[str, Any]] = {}
    for path in sorted(
        glob.glob(str(DATA_ROOT / "data/bronze/sentiment/**/*.json"), recursive=True)
    ):
        observed = _stamp_ms(Path(path).name)
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = (
            raw
            if isinstance(raw, list)
            else (raw.get("items") or raw.get("docs") or [])
        )
        for doc in items:
            if not isinstance(doc, dict) or not doc.get("published_at"):
                continue
            try:
                pub = wd.iso_to_ms(str(doc["published_at"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            key = str(doc.get("external_id") or doc.get("url") or doc.get("title"))
            prev = docs.get(key)
            if prev is None or (observed or 0) < (prev["observed_ms"] or 0):
                docs[key] = {**doc, "published_ms": pub, "observed_ms": observed}
    return sorted(docs.values(), key=lambda d: (d["published_ms"], str(d.get("title"))))


# ---------------------------------------------------------------- ESPN


def espn_data(
    season: int, through: int, cache: Path, network: bool
) -> Tuple[Optional[Dict[str, Any]], str]:
    """League payload + every period's transactions + player names, cached.

    Online, every run re-reads the site (a cache is never reused, so a later
    run can't inherit an earlier, shorter one) and fetches transactions
    through the league's CURRENT scoring period, because today's rosters are
    walked back through every move since. Offline, the cache is used only if
    it is this season's and covers ``through``.

    Returns ``(data, reason)``; ``data`` is None when neither the cache nor a
    headless read works (the reason says why).
    """
    path = cache / "espn" / f"la_liga_{season}.json"
    if not network:
        if not path.exists():
            return None, "UNKNOWN (--no-network and no ESPN cache)"
        data = json.loads(path.read_text(encoding="utf-8"))
        meta = data.get("meta") or {}
        if int(meta.get("season") or 0) != season:
            return None, "UNKNOWN (--no-network; ESPN cache has no season stamp)"
        if int(meta.get("tx_through_period") or 0) < through + 1:
            return None, (
                "UNKNOWN (--no-network; ESPN cache covers transactions through "
                f"period {meta.get('tx_through_period')}, need {through + 1})"
            )
        return data, "cache"
    try:
        import requests

        from src import espn_league

        cookies = espn_league.cookies_from_env()
        if not cookies:
            return None, "UNKNOWN (no ESPN cookies in the environment; needs browser)"
        lid = int(config.LEAGUE_PRESETS["la_liga"]["league_id"])
        payload = espn_league.fetch_league(
            lid, season, views=["mSettings", "mTeam", "mRoster"], cookies=cookies
        )
        current = int(payload.get("scoringPeriodId") or 0)
        last_period = max(through + 1, current)
        tx: List[Dict[str, Any]] = []
        for wk in range(0, last_period + 1):
            got = espn_league.fetch_league(
                lid,
                season,
                views=["mTransactions2"],
                cookies=cookies,
                scoring_period=wk,
            )
            tx += got.get("transactions") or []
        names: Dict[str, str] = {}
        pos: Dict[str, int] = {}
        for t in payload.get("teams") or []:
            for e in (t.get("roster") or {}).get("entries") or []:
                p = (e.get("playerPoolEntry") or {}).get("player") or {}
                if p.get("id") is not None:
                    names[str(p["id"])] = p.get("fullName", "")
                    pos[str(p["id"])] = p.get("defaultPositionId")
        missing = sorted(
            {
                int(i.get("playerId"))
                for t in tx
                for i in t.get("items") or []
                if i.get("playerId") is not None and str(i.get("playerId")) not in names
            }
        )
        for k in range(0, len(missing), 200):
            resp = requests.get(
                ESPN_PLAYERS_URL.format(season=season),
                params={"scoringPeriodId": 0, "view": "players_wl"},
                headers={
                    "X-Fantasy-Filter": json.dumps(
                        {"filterIds": {"value": missing[k : k + 200]}}
                    ),
                    "Accept": "application/json",
                },
                cookies=cookies,
                timeout=30,
            )
            resp.raise_for_status()
            for p in resp.json() or []:
                names[str(p.get("id"))] = p.get("fullName", "")
                pos[str(p.get("id"))] = p.get("defaultPositionId")
        data = {
            "meta": {
                "season": season,
                "tx_through_period": last_period,
                "rosters_period": current,
            },
            "teams": [
                {
                    "id": t.get("id"),
                    "players": [
                        str(
                            ((e.get("playerPoolEntry") or {}).get("player") or {}).get(
                                "id"
                            )
                        )
                        for e in (t.get("roster") or {}).get("entries") or []
                    ],
                }
                for t in payload.get("teams") or []
            ],
            "acquisition": (payload.get("settings") or {}).get("acquisitionSettings")
            or {},
            "transactions": tx,
            "names": names,
            "pos": pos,
        }
    except (
        Exception
    ) as exc:  # noqa: BLE001 — an unreadable site is an UNKNOWN, not a crash
        return None, f"UNKNOWN (ESPN read failed: {type(exc).__name__})"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    return data, "network"


# ---------------------------------------------------------------- per-league context


class League:
    """What one league needs: points, positions, pools, rosters, claims."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.platform = config.LEAGUE_PRESETS[key]["platform"]
        self.slots: List[str] = []
        self.pts: Callable[[str, int], float] = lambda k, w: 0.0
        self.pos: Dict[str, str] = {}
        self.display: Dict[str, str] = {}
        self.platform_claims: Optional[List[Dict[str, Any]]] = None
        self.platform_status = "UNKNOWN"
        self.history: Optional[List[Dict[str, Any]]] = None
        # week -> (free keys or None, my roster keys or None, pool source, complete?)
        self.pools: Dict[int, Dict[str, Any]] = {}
        self.name_of: Callable[[str], str] = lambda x: x
        self.key_to_pts: Callable[[str], Optional[str]] = lambda k: k
        self.clearing_floor = 0
        #: False when this league's actual points could not be loaded: claims
        #: then show blank actuals, never zeros
        self.pts_source = True
        #: the last week this league's actuals source actually covers; later
        #: weeks are incomplete, never scoreless
        self.pts_last = 0
        #: week -> why the lineup baseline is uncertain ("" = not)
        self.baseline_note: Dict[int, str] = {}


def sleeper_cache_gaps(cache: Path, last_week: int, season: int) -> str:
    """What an offline Mantis replay would be missing ("" = nothing).

    The cache must be this season's, written by an online run that covered
    ``last_week``, and hold every file ``waiver_replay.load_sleeper`` reads,
    so an offline run never falls through to a network fetch.
    """
    meta_path = cache / "meta.json"
    if not meta_path.exists():
        return "no meta.json (never filled by an online run)"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if int(meta.get("season") or 0) != season:
        return f"cache is season {meta.get('season')}"
    if int(meta.get("last_week") or 0) < last_week:
        return f"covers through week {meta.get('last_week')}, need {last_week}"
    names = ["league", "users", "rosters"]
    names += [f"tx_{w}" for w in range(1, last_week + 3)]
    names += [f"stats_{w}" for w in range(1, last_week + 1)]
    names += [f"proj_{w}" for w in range(1, last_week + 2)]
    names.append("players")
    absent = [n for n in names if not (cache / f"{n}.json").exists()]
    return f"missing {', '.join(absent)}" if absent else ""


def lineup_players(
    mine: Iterable[str],
    taxi_now: Set[str],
    pos: Mapping[str, Optional[str]],
    name_of: Callable[[str], str],
) -> Tuple[List[str], str]:
    """Our skill players who could start, and why that is uncertain.

    Taxi players are owned but cannot start (the live report and the lineup
    setter leave them out). Sleeper exposes only TODAY's taxi list, no dated
    history, so they are kept out of every week's lineup and the week says so.
    """
    owned = set(mine)
    taxi = sorted(taxi_now & owned)
    active = sorted(s for s in owned if pos.get(s) in SKILL and s not in taxi_now)
    note = (
        "taxi status at the cutoff not recorded; today's taxi "
        f"({', '.join(name_of(t) for t in taxi)}) kept out of the lineup"
        if taxi
        else ""
    )
    return active, note


def pool_eligible(pool: Mapping[str, Any], key: str) -> bool:
    """Was ``key`` a free agent at the cutoff, as far as the pool knows.

    Decided from the cutoff's roster state alone (never from whether he went
    on to play), so it can rank projections the way the report saw them.
    """
    if key in pool["rostered"]:
        return False
    return pool["listed"] is None or key in pool["listed"]


def slots_from_preset(roster_format: str) -> List[str]:
    cfg = config.ROSTER_CONFIGS[roster_format]
    out: List[str] = []
    for s in SKILL:
        out += [s] * cfg.get(s, 0)
    out += ["FLEX"] * cfg.get("FLEX", 0) + ["SUPER_FLEX"] * cfg.get("SFLEX", 0)
    return out


def bronze_points(
    weekly: pd.DataFrame,
) -> Tuple[Dict[Tuple[str, int], float], Dict[str, str]]:
    """Half-PPR actual points per (player key, week) from Bronze weekly."""
    df = weekly[weekly["position"].isin(SKILL)].copy()
    df["fumbles_lost"] = sum(
        df[c].fillna(0)
        for c in ("sack_fumbles_lost", "rushing_fumbles_lost", "receiving_fumbles_lost")
        if c in df.columns
    )
    df["two_pt_conversions"] = sum(
        df[c].fillna(0)
        for c in (
            "passing_2pt_conversions",
            "rushing_2pt_conversions",
            "receiving_2pt_conversions",
        )
        if c in df.columns
    )
    df = calculate_fantasy_points_df(df, "half_ppr", output_col="pts")
    df["key"] = df["player_display_name"].map(wd.player_key)
    pts = df.groupby(["key", "week"])["pts"].sum().to_dict()
    last = df.sort_values("week").groupby("key")
    pos = last["position"].last().to_dict()
    BRONZE_DISPLAY.update(last["player_display_name"].last().to_dict())
    return {(str(k), int(w)): float(v) for (k, w), v in pts.items()}, pos


# ---------------------------------------------------------------- the replay


class ReplayRun:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.season = args.season
        #: the leagues this run covers: every summary count is scoped to them
        self.wanted = LEAGUES if args.league == "all" else (args.league,)
        self.roots = [REPO_ROOT]
        self.sched = schedule(self.season, self.roots)
        self.w1 = week1_start_ms(self.sched)
        self.last_week = args.last_week or last_complete_week(self.sched)
        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        nxt = self.last_week + 1
        self.through = (
            nxt if wd.decision_cutoff(nxt, self.w1) < now_ms else self.last_week
        )
        if args.through_week:
            self.through = args.through_week
        self.weeks = list(range(1, self.through + 1))
        self.cutoffs = {w: wd.decision_cutoff(w, self.w1) for w in self.weeks}
        self.unknowns: List[str] = []
        self.weekly = latest_weekly(self.season, self.roots)
        rost = sorted(
            glob.glob(
                str(REPO_ROOT / "data/bronze/players/rosters/season=*/**/*.parquet"),
                recursive=True,
            )
        )
        self.rosters_df = pd.concat(
            [pd.read_parquet(f) for f in rost], ignore_index=True
        )
        self.gsis_map = roster_gsis_map(self.rosters_df)
        self.full_names = full_name_map(self.rosters_df, self.weekly)
        self.bronze_pts, self.bronze_pos = bronze_points(self.weekly)
        #: Bronze weekly's last week: ESPN/Yahoo actuals stop there, whatever
        #: the schedule says is complete
        self.bronze_last = min(
            self.last_week, int(self.weekly["week"].max()) if len(self.weekly) else 0
        )
        if self.bronze_last < self.last_week:
            self.unknowns.append(
                f"ESPN/Yahoo actuals: Bronze weekly stops at week {self.bronze_last}; "
                f"weeks {self.bronze_last + 1}-{self.last_week} are incomplete, "
                "not scoreless"
            )
        self.records = [
            r
            for r in load_records(self.season)
            if r.get("league") in self.wanted
            and int(r.get("week") or 0) in self.cutoffs
        ]
        self.rec_summary = wd.summarize_records(self.records, self.cutoffs)
        self.claim_files = [c for c in load_claim_files() if c[0] in self.cutoffs]
        self.ledger = season_ledger(load_ledger(), self.season, self.w1)
        all_groups = wd.dedup_ledger(
            self.ledger, lambda ts: wd.ledger_week(ts, self.w1)
        )
        #: every ledger claim of the season (later acquisitions, scoring horizon)
        self.all_ledger_groups = [g for g in all_groups if g["league"] in self.wanted]
        self.ledger_groups = [
            g for g in self.all_ledger_groups if g["week"] in self.cutoffs
        ]
        self.ledger = [
            r
            for r in self.ledger
            if r.get("league") in self.wanted
            and (
                int(r["week"])
                if r.get("week") is not None
                else wd.ledger_week(str(r["ts"]), self.w1)
            )
            in self.cutoffs
        ]
        self.news = load_news()
        self.registry: Dict[str, Any] = {}
        self.leagues: Dict[str, League] = {}

    # ------------------------------------------------------------ boards

    def board_before(self, week: int) -> Optional[str]:
        cut = self.cutoffs[week]
        best, best_at = None, None
        for f in glob.glob(
            str(
                DATA_ROOT
                / f"data/gold/projections/season={self.season}/week={week}"
                / "projections_half_ppr_*.parquet"
            )
        ):
            at = rb.board_stamp(f)
            if at is None:
                continue
            ms = int(at.tz_localize("UTC").timestamp() * 1000)
            if ms < cut and (best_at is None or ms > best_at):
                best, best_at = f, ms
        return best

    def sleeper_snapshot(self, week: int) -> Optional[str]:
        cut = self.cutoffs[week]
        files = [
            f
            for f in glob.glob(
                str(
                    DATA_ROOT
                    / f"data/bronze/gameday_inputs/season={self.season}/week={week}"
                    / "sleeper_projections_*.parquet"
                )
            )
            if (_stamp_ms(Path(f).name) or cut) < cut
        ]
        return sorted(files)[-1] if files else None

    # ------------------------------------------------------------ leagues

    def setup_mantis(self) -> League:
        lg = League("mantis")
        lg.slots = []
        lg.pts_source = False
        lid = str(config.LEAGUE_PRESETS["mantis"]["league_id"])
        # the replay's own cache (not the shared data/cache/sleeper one): an
        # online run refreshes every file, so rosters and transaction legs are
        # never frozen at an older run; an offline run needs full coverage
        cache = self.args.out / "cache" / "sleeper" / lid
        upto = max(self.last_week, last_complete_week(self.sched))
        missing = sleeper_cache_gaps(cache, upto, self.season)
        if self.args.no_network and missing:
            lg.platform_status = (
                f"UNKNOWN (--no-network; Sleeper cache incomplete: {missing})"
            )
            self.unknowns.append(f"mantis: {lg.platform_status}")
            return lg
        if not self.args.no_network:
            league = sleeper_http.fetch_sleeper_json(f"{SLEEPER_API}/league/{lid}")
            if str((league or {}).get("season")) != str(self.season):
                lg.platform_status = (
                    f"UNKNOWN (Sleeper league {lid} is season "
                    f"{(league or {}).get('season')}, not {self.season})"
                )
                self.unknowns.append(f"mantis: {lg.platform_status}")
                return lg
        rp = load_replay(
            "mantis",
            self.season,
            last_week=upto,
            cache=str(cache),
            refresh=not self.args.no_network,
        )
        if not self.args.no_network:
            reg_path = cache / "players.json"
            if not reg_path.exists():
                reg_path.write_text(json.dumps(rp.data["registry"]), encoding="utf-8")
            (cache / "meta.json").write_text(
                json.dumps({"season": self.season, "last_week": upto}),
                encoding="utf-8",
            )
        lg.pts_source = True
        self.registry = rp.data["registry"]
        lg.slots = [
            s
            for s in rp.data["league"].get("roster_positions") or []
            if s not in ("BN", "IR", "TAXI")
        ]
        lg.pts_last = max(
            [w for w in range(1, self.last_week + 1) if rp.data["stats"].get(w)],
            default=0,
        )
        lg.pts = lambda k, w: rp.pts(k, w) if w <= lg.pts_last else 0.0
        reg = rp.data["registry"]
        lg.pos = {
            sid: m.get("position") for sid, m in reg.items() if isinstance(m, dict)
        }
        lg.display = {sid: rp.name(sid) for sid in lg.pos}
        lg.name_of = rp.name
        by_key: Dict[str, List[str]] = defaultdict(list)
        for sid, m in reg.items():
            if isinstance(m, dict) and m.get("position") in SKILL + ("DEF", "K"):
                by_key[wd.player_key(m.get("full_name"))].append(sid)
        rostered_ever = {str(p) for t in rp.data["txs"] for p in (t.get("adds") or {})}

        def resolve(key: str) -> Optional[str]:
            sids = sorted(by_key.get(key) or [])
            if len(sids) > 1:
                sids = [s for s in sids if s in rostered_ever] or sids
            return sids[0] if sids else None

        lg.key_to_pts = resolve
        txs, me = rp.data["txs"], rp.me
        claims = wd.sleeper_claim_results(txs, me, self.w1)
        for a in sc.filed_adds(txs, me, self.w1):
            if a["type"] == "free_agent":
                claims.append(
                    {
                        "add": a["add"],
                        "drop": a["drop"],
                        "bid": 0,
                        "week": a["week"],
                        "ts": a["ts"],
                        "priority": None,
                        "result": "won (free agent)",
                        "note": "free agent add",
                        "rival_bids": [],
                        "winner_bid": None,
                    }
                )
        lg.platform_claims = claims
        lg.platform_status = "complete"
        lg.clearing_floor = 1
        lg.history = [
            {
                "key": wd.player_key(rp.name(next(iter(t["adds"])))),
                "week": sc.nfl_week(t["status_updated"], self.w1),
                "bid": (t.get("settings") or {}).get("waiver_bid"),
            }
            for t in txs
            if t.get("type") == "waiver"
            and t.get("adds")
            and me not in (t.get("roster_ids") or [])
        ]
        rosters_now = {
            r["roster_id"]: r.get("players") or [] for r in rp.data["rosters"]
        }
        stat_keys = {
            w: set(rp.data["stats"].get(w, {})) for w in range(1, lg.pts_last + 1)
        }
        # taxi players are owned but cannot start (the live report and lineup
        # setter leave them out). Sleeper keeps only TODAY's taxi list: no
        # dated history, so earlier weeks carry an explicit uncertainty note
        my_row = next(r for r in rp.data["rosters"] if r["roster_id"] == me)
        taxi_now = {str(p) for p in (my_row.get("taxi") or [])}
        for w in self.weeks:
            cut = self.cutoffs[w]
            rostered = sc.rostered_at(rosters_now, txs, cut)
            mine = wd.roster_at(rosters_now, txs, cut, me)
            window = [x for x in range(w, w + 4) if x <= lg.pts_last]
            active, note = lineup_players(mine, taxi_now, lg.pos, rp.name)
            if note:
                lg.baseline_note[w] = note
            pool = sorted(
                sid
                for x in window
                for sid in stat_keys.get(x, ())
                if sid not in rostered and lg.pos.get(sid) in SKILL
            )
            lg.pools[w] = {
                "free": sorted(set(pool) - set(mine)),
                "mine": active,
                "rostered": set(rostered) | set(mine),
                "listed": None,
                "source": "sleeper tx undo",
                "complete": True,
            }
        self.mantis_rp = rp
        return lg

    def setup_la_liga(self) -> League:
        lg = League("la_liga")
        lg.slots = slots_from_preset(config.LEAGUE_PRESETS["la_liga"]["roster"])
        lg.pts_last = self.bronze_last
        lg.pts = lambda k, w: (
            self.bronze_pts.get((k, w), 0.0) if w <= lg.pts_last else 0.0
        )
        lg.pos = dict(self.bronze_pos)
        lg.display = dict(BRONZE_DISPLAY)
        data, reason = espn_data(
            self.season, self.through, self.args.out / "cache", not self.args.no_network
        )
        my_id = int(config.LEAGUE_PRESETS["la_liga"]["my_team_id"])
        if data is not None:
            names = data["names"]
            lg.name_of = lambda pid: names.get(str(pid)) or f"espn:{pid}"
            lg.platform_claims = wd.espn_claim_results(
                data["transactions"], my_id, self.w1
            )
            for t in {str(t.get("id")): t for t in data["transactions"]}.values():
                if (
                    t.get("type") == "FREEAGENT"
                    and t.get("status") == "EXECUTED"
                    and t.get("teamId") == my_id
                ):
                    adds = [
                        str(i["playerId"])
                        for i in t.get("items") or []
                        if i.get("type") == "ADD"
                    ]
                    drops = [
                        str(i["playerId"])
                        for i in t.get("items") or []
                        if i.get("type") == "DROP"
                    ]
                    for k, pid in enumerate(adds):
                        when = int(t.get("proposedDate") or 0)
                        lg.platform_claims.append(
                            {
                                "add": pid,
                                "drop": drops[k] if k < len(drops) else None,
                                "bid": 0,
                                "week": int(
                                    t.get("scoringPeriodId")
                                    or sc.nfl_week(when, self.w1)
                                ),
                                "ts": when,
                                "priority": None,
                                "result": "won (free agent)",
                                "note": "free agent add",
                                "rival_bids": [],
                                "winner_bid": None,
                            }
                        )
            lg.platform_status = "complete (ESPN read API)"
            lg.clearing_floor = int(
                (data.get("acquisition") or {}).get("minimumBid") or 0
            )
            processed = [
                t
                for t in {str(t.get("id")): t for t in data["transactions"]}.values()
                if t.get("type") == "WAIVER"
                and t.get("executionType") == "PROCESS"
                and t.get("teamId") != my_id
            ]
            lg.history = []
            for t in processed:
                for i in t.get("items") or []:
                    if i.get("type") == "ADD":
                        lg.history.append(
                            {
                                "key": wd.player_key(names.get(str(i.get("playerId")))),
                                "week": int(t.get("scoringPeriodId") or 0),
                                "bid": t.get("bidAmount"),
                            }
                        )
            moves = wd.espn_moves_as_sleeper(data["transactions"])
            rosters_now = {t["id"]: t["players"] for t in data["teams"]}
            for w in self.weeks:
                cut = self.cutoffs[w]
                rostered = {
                    wd.player_key(names.get(p))
                    for p in sc.rostered_at(rosters_now, moves, cut)
                }
                mine = {
                    wd.player_key(names.get(p))
                    for p in wd.roster_at(rosters_now, moves, cut, my_id)
                }
                self._name_pool(lg, w, rostered, mine, "espn tx undo", True)
        else:
            lg.platform_status = reason
            self.unknowns.append(f"la_liga: ESPN outcomes {reason}")
            self._git_pools(lg, "la_liga")
        return lg

    def setup_feetball(self) -> League:
        lg = League("feetball")
        lg.slots = slots_from_preset(config.LEAGUE_PRESETS["feetball"]["roster"])
        lg.pts_last = self.bronze_last
        lg.pts = lambda k, w: (
            self.bronze_pts.get((k, w), 0.0) if w <= lg.pts_last else 0.0
        )
        lg.pos = dict(self.bronze_pos)
        lg.display = dict(BRONZE_DISPLAY)
        lg.platform_claims = None
        has_tokens = (REPO_ROOT / "data" / "yahoo_tokens.json").exists()
        lg.platform_status = (
            "UNKNOWN (no data/yahoo_tokens.json on this machine; the repo has no "
            "Yahoo API transaction reader — waiver_wire reads the page in a browser)"
            if not has_tokens
            else "UNKNOWN (the repo has no Yahoo API transaction reader; the page "
            "reader needs a browser)"
        )
        self.unknowns.append("feetball: " + lg.platform_status)
        self._git_pools(lg, "feetball")
        return lg

    def _name_pool(
        self,
        lg: League,
        w: int,
        rostered: Set[str],
        mine: Set[str],
        source: str,
        complete: bool,
        listed: Optional[Set[str]] = None,
    ) -> None:
        window = [x for x in range(w, w + 4) if x <= lg.pts_last]
        played = {k for (k, x) in self.bronze_pts if x in window}
        pool = {
            "mine": sorted(k for k in mine if lg.pos.get(k) in SKILL),
            "rostered": set(rostered) | set(mine),
            "listed": set(listed) if listed is not None else None,
            "source": source,
            "complete": complete,
        }
        # an ESPN/Yahoo "rostered" list may name only the other teams: our own
        # players are never free agents, whatever the list says
        pool["free"] = sorted(
            k for k in played if lg.pos.get(k) in SKILL and pool_eligible(pool, k)
        )
        lg.pools[w] = pool

    def _git_pools(self, lg: League, key: str) -> None:
        """Pools from committed snapshots of the pool files near each cutoff."""
        stem = f"data/draft/{key}_{self.season}"
        roster_v = [v for v in file_versions(f"{stem}_roster.txt") if not v["partial"]]
        rostered_v = file_versions(f"{stem}_all_rostered.txt")
        avail_v = file_versions(f"{stem}_available.txt")
        for w in self.weeks:
            cut = self.cutoffs[w]
            mine_snap = snapshot_for(roster_v, cut)
            mine: Optional[Set[str]] = None
            if mine_snap:
                mine = {wd.player_key(n) for n in name_lines(mine_snap["text"])}
            else:  # the archived record's roster, if one exists
                s = self.rec_summary.get((key, w))
                if s and s["last_archived_file"]:
                    rec = next(
                        r for r in self.records if r["file"] == s["last_archived_file"]
                    )
                    mine = {
                        wd.player_key(p.get("name")) for p in rec.get("my_roster") or []
                    }
            full = snapshot_for(rostered_v, cut)
            part = snapshot_for(avail_v, cut)
            if mine is None or not (full or part):
                self._record_pool(lg, key, w, mine)
                continue
            if full:
                rostered = {wd.player_key(n) for n in name_lines(full["text"])}
                self._name_pool(
                    lg,
                    w,
                    rostered,
                    mine,
                    f"git {full['sha']} rostered list ({_day(full)})",
                    True,
                )
            else:
                listed = {wd.player_key(n) for n in name_lines(part["text"])}
                self._name_pool(
                    lg,
                    w,
                    set(),
                    mine,
                    f"git {part['sha']} available list, partial ({_day(part)})",
                    False,
                    listed=listed,
                )

    def _record_pool(
        self, lg: League, key: str, w: int, mine: Optional[Set[str]]
    ) -> None:
        """The pool from an archived record's capture when git has none.

        The record's ``pool`` is the report's scoring pool (free agents it
        could project and believed free), so it is a PARTIAL availability
        list, labelled as such; ``my_roster`` supplies our roster.
        """
        rec = self.record_for(key, w)
        if not rec or rec["source"] != "archived" or not rec.get("pool"):
            return
        if mine is None:
            if not rec.get("my_roster"):
                return
            mine = {wd.player_key(p.get("name")) for p in rec["my_roster"]}
        members = {wd.player_key(p.get("name")) for p in rec["pool"]}
        self._name_pool(
            lg,
            w,
            set(),
            mine,
            f"record pool, partial ({Path(rec['file']).name})",
            False,
            listed=members,
        )

    # ------------------------------------------------------------ claims / decisions

    def yaml_claims(self) -> Dict[Tuple[str, int], List[Dict[str, Any]]]:
        out: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
        self.yaml_sources: Dict[int, str] = {}
        for wk, source, text in self.claim_files:
            self.yaml_sources[wk] = source
            parsed = wd.parse_claims_text(text, LEAGUES)
            structured = None
            try:
                tmp = self.args.out / "cache" / f"_claims_{wk}.yaml"
                tmp.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(text, encoding="utf-8")
                try:
                    structured = load_claims(tmp, config.LEAGUE_PRESETS)
                finally:
                    tmp.unlink()
            except ClaimsFileError as exc:
                logger.warning("week %s claims file: %s", wk, exc)
            rows = wd.merge_structured_claims(parsed, structured)
            for r in rows:
                r["week"] = wk
                r["source"] = source
                r["edit_notes"] = wd.edit_notes(
                    text, r["add"], r.get("drop"), r["league"]
                )
                out[(r["league"], wk)].append(r)
        return out

    def records_for(self, league: str, week: int) -> List[Dict[str, Any]]:
        """Every record for a league-week, labelled archived / reconstruction."""
        cut = self.cutoffs[week]
        return [
            {**r, "source": wd.classify_record(str(r["generated_at"]), cut)}
            for r in self.records
            if r.get("league") == league and int(r.get("week") or 0) == week
        ]

    def record_for(self, league: str, week: int) -> Optional[Dict[str, Any]]:
        s = self.rec_summary.get((league, week))
        if not s:
            return None
        f = s["last_archived_file"] or s["last_any_file"]
        rec = next(r for r in self.records if r["file"] == f)
        return {
            **rec,
            "source": "archived" if s["last_archived_file"] else "reconstruction",
        }

    def window_pts(self, lg: League, key: Optional[str], week: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for n in sc.WINDOWS:
            if key is None:
                out[f"p{n}"], out[f"p{n}_weeks"] = None, 0
                continue
            p, k = sc.window(lg.pts, key, week, n, lg.pts_last)
            out[f"p{n}"], out[f"p{n}_weeks"] = round(p, 2), k
        return out

    def decisions(self) -> List[Dict[str, Any]]:
        ymap = self.ymap = self.yaml_claims()
        rows: List[Dict[str, Any]] = []
        for key, lg in self.leagues.items():
            weeks = set(self.weeks)
            for w in sorted(weeks):
                plat = (
                    [p for p in lg.platform_claims if p["week"] == w]
                    if lg.platform_claims is not None
                    else None
                )
                led = [
                    g
                    for g in self.ledger_groups
                    if g["league"] == key and g["week"] == w
                ]
                rec = self.record_for(key, w)
                ys = ymap.get((key, w), [])
                if not (plat or led or ys or rec):
                    continue
                linked = wd.link_decisions(
                    key,
                    w,
                    ys,
                    led,
                    plat,
                    rec,
                    lg.name_of,
                    records=self.records_for(key, w),
                )
                for r in linked:
                    pts_key = lg.key_to_pts(r["add_key"]) if lg.pts_source else None
                    if key != "mantis" and lg.pos.get(pts_key) not in SKILL:
                        pts_key = None  # DST/K: no Bronze actuals
                    r.update(self.window_pts(lg, pts_key, w))
                    r["points_note"] = (
                        ""
                        if pts_key
                        else (
                            "no actuals (DST/K or unmatched name)"
                            if lg.pts_source
                            else f"actuals unavailable ({lg.platform_status})"
                        )
                    )
                    r.update(
                        wd.grade_decision(r, lg.history is not None, lg.clearing_floor)
                    )
                    r["human_vs_record"] = (
                        ""
                        if r["result"] == "passed"
                        else (
                            "in record"
                            if r["record_file"]
                            else ("not in record" if rec else "no record")
                        )
                    )
                    rows.append(r)
        self.decision_rows = rows
        return rows

    # ------------------------------------------------------------ coverage

    def coverage(self) -> List[Dict[str, Any]]:
        out = []
        ymap = self.ymap if hasattr(self, "ymap") else self.yaml_claims()
        for key, lg in self.leagues.items():
            for w in self.weeks:
                cut = self.cutoffs[w]
                s = self.rec_summary.get((key, w)) or {}
                ys = ymap.get((key, w), [])
                led = [
                    g
                    for g in self.ledger_groups
                    if g["league"] == key and g["week"] == w
                ]
                board, board_how = self.board_for(key, w)
                snap = self.sleeper_snapshot(w)
                pool = lg.pools.get(w)
                if lg.platform_claims is not None:
                    plat = lg.platform_status
                elif any(not g["result"].startswith("UNKNOWN") for g in led):
                    plat = "partial (ledger read-back only)"
                else:
                    plat = lg.platform_status
                row = {
                    "league": key,
                    "week": w,
                    "decision_cutoff_utc": wd.ms_to_iso(cut),
                    "archived_record": s.get("archived", 0),
                    "reconstruction_records": s.get("reconstruction", 0),
                    "revisions": s.get("revisions", 0),
                    "last_archived_record": (
                        Path(s["last_archived_file"]).name
                        if s.get("last_archived_file")
                        else ""
                    ),
                    "bids_computed": (
                        f"{s['bids_computed']} of {s['candidates']} listed "
                        f"({s['targets']} targets)"
                        if s.get("last_archived_file")
                        else "UNKNOWN (no archived record)"
                    ),
                    "claims_yaml": (
                        f"{sum(1 for r in ys if r['status'] == 'active')} structured / "
                        f"{sum(1 for r in ys if r['commented'])} comment-only"
                        if w in getattr(self, "yaml_sources", {})
                        else "no file"
                    ),
                    "ledger_attempts": sum(g["attempts"] for g in led),
                    "ledger_claims": len(led),
                    "platform_outcomes": plat,
                    "board_before_deadline": (
                        f"{Path(board).name} ({board_how})" if board else "none"
                    ),
                    "pool_known": (pool["source"] if pool else "none"),
                    "sleeper_proj_point_in_time": (
                        f"y ({Path(snap).name})" if snap else "n"
                    ),
                    "news_articles_before_cutoff": wd.news_summary(self.news, cut)["n"],
                }
                row["grade"] = wd.coverage_grade(
                    {**row, "archived_records": row["archived_record"]}
                )
                out.append(row)
        return out

    # ------------------------------------------------------------ projections

    def board_for(self, league: str, week: int) -> Tuple[Optional[str], str]:
        """The board the archived record says it read, else the last before
        the cutoff. Returns ``(path, how)``."""
        rec = self.record_for(league, week)
        if rec and rec["source"] == "archived":
            name = ((rec.get("inputs") or {}).get("board") or {}).get("file")
            hits = (
                sorted(
                    glob.glob(
                        str(
                            DATA_ROOT
                            / f"data/gold/projections/season={self.season}/week=*"
                            / Path(str(name)).name
                        )
                    )
                )
                if name
                else []
            )
            if hits:
                return hits[-1], "record"
        board = self.board_before(week)
        return board, "last before cutoff" if board else "none"

    def projections(
        self, lg: League, week: int
    ) -> Tuple[Dict[str, float], bool, Dict[str, str]]:
        """Point-in-time blend per pool key (ours board + Sleeper snapshot).

        Returns ``(blend, known, positions)``; ``positions`` covers every
        projected key, including players with no actual stats.
        """
        board = self.board_for(lg.key, week)[0]
        snap = self.sleeper_snapshot(week)
        if not (board or snap):
            return {}, False, {}
        ours: Dict[str, float] = {}
        slpr: Dict[str, float] = {}
        ppos: Dict[str, str] = {}
        mantis = lg.key == "mantis"
        scoring = (
            self.mantis_rp.scoring
            if mantis
            else scoring_from_format(config.LEAGUE_PRESETS[lg.key]["scoring_format"])
        )
        reg = self.registry
        if board:
            # the waiver report's own path (waiver_wire.py): the board's stat
            # lines re-scored under the league's rules, keyed by Sleeper id
            by_sid = ours_by_sleeper_id(
                score_ours(weekly_gold_to_stats(pd.read_parquet(board)), scoring),
                reg,
                gsis_map=self.gsis_map,
                full_names=self.full_names,
            )
            for sid, v in by_sid.items():
                meta = reg.get(str(sid)) or {}
                k = str(sid) if mantis else wd.player_key(meta.get("full_name"))
                if k and v is not None:
                    ours[k] = float(v)
                    if meta.get("position"):
                        ppos.setdefault(k, meta["position"])
        if snap:
            sdf = pd.read_parquet(snap)
            for sid, raw in zip(sdf["sleeper_player_id"], sdf["raw_payload"]):
                meta = reg.get(str(sid)) or {}
                pos = meta.get("position")
                if pos not in SKILL:
                    continue
                stats = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
                val = score_sleeper_stats(stats, scoring, pos)
                k = str(sid) if mantis else wd.player_key(meta.get("full_name"))
                slpr[k] = val
                ppos.setdefault(k, pos)
        keys = set(ours) | set(slpr)
        blend = {
            k: sum(v for v in (ours.get(k), slpr.get(k)) if v is not None)
            / len([v for v in (ours.get(k), slpr.get(k)) if v is not None])
            for k in keys
        }
        for k in keys:
            if lg.pos.get(k):
                ppos[k] = lg.pos[k]
        # known only when the inputs yielded rows (a snapshot is unusable
        # without the registry that names it)
        return blend, bool(blend), ppos

    # ------------------------------------------------------------ misses

    def misses(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        dec = {(r["league"], r["week"], r["add_key"]): r for r in self.decision_rows}
        added = self.acquisitions()
        self.miss_counts: Dict[str, Dict[str, int]] = {}
        for key, lg in self.leagues.items():
            best: Dict[str, Dict[str, Any]] = {}
            weeks_with_gain: Counter = Counter()
            computed = 0
            for w in self.weeks:
                pool = lg.pools.get(w)
                window = [x for x in range(w, w + 4) if x <= lg.pts_last]
                if not pool or not window or not pool["mine"]:
                    continue
                computed += 1
                roster = [{"key": k, "position": lg.pos.get(k)} for k in pool["mine"]]
                rec = self.record_for(key, w)
                archived = rec if rec and rec["source"] == "archived" else None
                blend, proj_known, ppos = self.projections(lg, w)
                captured = self.captured_pool(lg, archived)
                members: Optional[Set[str]] = None
                if captured is not None:
                    # the report's own blends for the players it scored. Who
                    # was FREE stays as the roster history says: a free player
                    # missing from the report's pool is the miss to explain
                    blend, cpos, members = captured
                    ppos = {**ppos, **cpos}
                    proj_known = True
                # rank among everyone free AT THE CUTOFF, whether or not he
                # went on to play: the competition the projection actually saw
                free_pos: Dict[str, List[Tuple[float, str]]] = defaultdict(list)
                for k, v in blend.items():
                    pos = ppos.get(k)
                    if pos in SKILL and pool_eligible(pool, k):
                        free_pos[pos].append((-v, k))
                rank = {
                    k: i
                    for p in free_pos.values()
                    for i, (_v, k) in enumerate(sorted(p), start=1)
                }
                rec_c = wd._rec_lookup(archived) if archived else {}
                for k in pool["free"]:
                    name = lg.display.get(k) or k
                    dkey = wd.player_key(name) if key == "mantis" else k
                    d = dec.get((key, w, dkey))
                    if d and str(d["result"]).startswith("won"):
                        continue
                    # a player we added later in the window is a miss only until then
                    later = [x for x in added.get((key, dkey), []) if x > w]
                    win = [x for x in window if not later or x < min(later)]
                    gain = wd.hindsight_gain(
                        roster,
                        {"key": k, "position": lg.pos.get(k)},
                        lg.pts,
                        win,
                        lg.slots,
                    )
                    if gain <= 0:
                        continue
                    weeks_with_gain[k] += 1
                    if k in best and best[k]["hindsight_gain"] >= gain:
                        continue
                    c = rec_c.get(dkey)
                    best[k] = {
                        "league": key,
                        "week": w,
                        "player": name,
                        "pos": lg.pos.get(k),
                        "hindsight_gain": gain,
                        "window_weeks": len(win),
                        "p4_actual": round(sum(lg.pts(k, x) for x in win), 2),
                        "pool_source": pool["source"],
                        "proj_known": proj_known,
                        "proj_blend": round(blend[k], 2) if k in blend else None,
                        "proj_rank_at_pos": rank.get(k),
                        "in_report_pool": None if members is None else k in members,
                        "baseline_note": lg.baseline_note.get(w, ""),
                        "in_record": (None if archived is None else bool(c)),
                        "rec_rank": c.get("rank") if c else None,
                        "rec_verdict": c.get("verdict") if c else "",
                        "claim_result": d["result"] if d else "",
                        "our_bid": (
                            d["platform_bid"]
                            if d and d["platform_bid"] is not None
                            else (d["ledger_bid"] if d else None)
                        ),
                        "winner_bid": d["winner_bid"] if d else None,
                        "_key": k,
                        "_cutoff": self.cutoffs[w],
                    }
            for k, m in best.items():
                m["weeks_free_with_gain"] = weeks_with_gain[k]
            ranked = sorted(
                best.values(),
                key=lambda m: (-m["hindsight_gain"], m["player"], m["week"]),
            )
            attributed = [m for m in ranked if m["hindsight_gain"] >= MIN_GAIN]
            for m in attributed:
                news = self.player_news(lg, m["_key"], m["player"], m["_cutoff"])
                m["n_news_before_cutoff"] = news["n"]
                m["n_news_unverified"] = news["n_unverified"]
                m["newest_news_utc"] = wd.ms_to_iso(news["newest_ms"])
                stage, detail = wd.first_failure(
                    {
                        "available": True,
                        "claim_result": m["claim_result"],
                        "n_news": news["n"],
                        "proj_known": m["proj_known"],
                        "proj_rank": m["proj_rank_at_pos"],
                        "in_report_pool": m["in_report_pool"],
                        "in_record": m["in_record"],
                        "rec_rank": m["rec_rank"],
                        "rec_verdict": m["rec_verdict"],
                        "our_bid": m["our_bid"],
                        "winner_bid": m["winner_bid"],
                        "filings_observed": lg.platform_claims is not None,
                    }
                )
                m["first_failure"], m["evidence"] = stage, detail
            for i, m in enumerate(attributed, start=1):
                m["rank"] = i
            self.miss_counts[key] = {
                "weeks_computed": computed,
                "players_with_gain": len(ranked),
                "attributed": len(attributed),
            }
            out += attributed
        return out

    def acquisitions(self) -> Dict[Tuple[str, str], List[int]]:
        """Weeks each player was added, from every observed win of the season.

        Site logs and the ledger, not only the decision rows of the replayed
        weeks: a hindsight window runs past ``--through-week``, and a player we
        added in it is a miss only until then.
        """
        added: Dict[Tuple[str, str], List[int]] = defaultdict(list)
        for key, lg in self.leagues.items():
            for p in lg.platform_claims or []:
                if str(p["result"]).startswith("won"):
                    k = wd.player_key(lg.name_of(str(p["add"])))
                    added[(key, k)].append(int(p["week"]))
        for g in self.all_ledger_groups:
            if g["result"] == "won":
                added[(g["league"], g["key"])].append(int(g["week"]))
        for r in self.decision_rows:
            if str(r["result"]).startswith("won"):
                added[(r["league"], r["add_key"])].append(int(r["week"]))
        return {k: sorted(set(v)) for k, v in added.items()}

    def captured_pool(
        self, lg: League, record: Optional[Mapping[str, Any]]
    ) -> Optional[Tuple[Dict[str, float], Dict[str, str], Set[str]]]:
        """``(blend, positions, members)`` from an archived record's ``pool``.

        Records written since 2026-12-20 list every free agent the ranking
        drew from (sid, name, pos, blend); older ones return None.
        """
        rows = (record or {}).get("pool")
        if not rows:
            return None
        blend: Dict[str, float] = {}
        pos: Dict[str, str] = {}
        members: Set[str] = set()
        for r in rows:
            k = (
                str(r.get("sid"))
                if lg.key == "mantis"
                else wd.player_key(r.get("name"))
            )
            if not k:
                continue
            members.add(k)
            pos[k] = str(r.get("pos") or lg.pos.get(k) or "")
            if r.get("blend") is not None:
                blend[k] = float(r["blend"])
        return blend, pos, members

    def player_news(self, lg: League, k: str, name: str, cutoff: int) -> Dict[str, Any]:
        from player_news import about

        window = [
            d
            for d in self.news
            if cutoff - wd.NEWS_LOOKBACK_MS <= d["published_ms"] < cutoff
        ]
        gsis: List[str] = []
        if lg.key == "mantis":
            g = (self.registry.get(k) or {}).get("gsis_id")
            gsis = [str(g)] if g else [x for x, s in self.gsis_map.items() if s == k]
        else:
            gsis = [
                pid for pid, nm in self.full_names.items() if wd.player_key(nm) == k
            ]
        return wd.news_summary(about(window, gsis, name), cutoff)


# ---------------------------------------------------------------- summary


COVERAGE_COLS = [
    "league",
    "week",
    "decision_cutoff_utc",
    "archived_record",
    "reconstruction_records",
    "revisions",
    "last_archived_record",
    "bids_computed",
    "claims_yaml",
    "ledger_attempts",
    "ledger_claims",
    "platform_outcomes",
    "board_before_deadline",
    "pool_known",
    "sleeper_proj_point_in_time",
    "news_articles_before_cutoff",
    "grade",
]
DECISION_COLS = [
    "league",
    "week",
    "priority",
    "add",
    "add_key",
    "rec_source",
    "record_file",
    "record_generated_at",
    "rec_list",
    "rec_rank",
    "rec_score",
    "rec_gain4",
    "rec_verdict",
    "claim_filed_at",
    "model_bid",
    "model_bid_source",
    "model_bid_reason",
    "yaml_status",
    "agreed_bid",
    "agreed_drop",
    "edit_notes",
    "yaml_model_bid",
    "edited_by",
    "edit_reason",
    "yaml_variants",
    "ledger_attempts",
    "ledger_rows",
    "ledger_bids_tried",
    "ledger_bid",
    "ledger_drop",
    "ledger_final",
    "platform_bid",
    "platform_drop",
    "result",
    "result_detail",
    "rival_bids",
    "winner_bid",
    "model_bid_grade",
    "submitted_bid_grade",
    "human_vs_record",
    "p1",
    "p1_weeks",
    "p2",
    "p2_weeks",
    "p4",
    "p4_weeks",
    "points_note",
]
MISS_COLS = [
    "league",
    "rank",
    "week",
    "player",
    "pos",
    "hindsight_gain",
    "window_weeks",
    "p4_actual",
    "weeks_free_with_gain",
    "first_failure",
    "evidence",
    "n_news_before_cutoff",
    "n_news_unverified",
    "newest_news_utc",
    "proj_known",
    "proj_blend",
    "proj_rank_at_pos",
    "in_report_pool",
    "baseline_note",
    "in_record",
    "rec_rank",
    "rec_verdict",
    "claim_result",
    "our_bid",
    "winner_bid",
    "pool_source",
]


def gain4_counts(records: Sequence[Mapping[str, Any]]) -> List[str]:
    """Week-15 ``targets`` rows with ``gain4 == 0``, per saved record."""
    out = []
    for r in records:
        if int(r.get("week") or 0) != 15:
            continue
        t = [c for c in r.get("candidates") or [] if c.get("list") == "targets"]
        z = sum(1 for c in t if c.get("gain4") == 0)
        name = Path(r["file"]).name
        out.append(f"| {r['league']} | `{name}` | {r['generated_at']} | {z}/{len(t)} |")
    return out


def md_table(rows: Sequence[Mapping[str, Any]], cols: Sequence[str]) -> List[str]:
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        cells = (str(_fmt(r.get(c))).replace("|", "/") for c in cols)
        out.append("| " + " | ".join(cells) + " |")
    return out


def _counts(items: Iterable[str]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(Counter(items).items()))


def _short(result: str) -> str:
    return str(result).split(" (")[0]


def _stage_table(misses: Sequence[Mapping[str, Any]], label: str) -> List[str]:
    agg: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for m in misses:
        agg[(m["league"], m["first_failure"])].append(m["hindsight_gain"])
        agg[("ALL", m["first_failure"])].append(m["hindsight_gain"])
    out = [f"| league | stage | {label} | sum gain |", "|---|---|---|---|"]
    order = sorted(agg.items(), key=lambda x: (x[0][0] != "ALL", x[0][0], -sum(x[1])))
    out += [f"| {lg} | {st} | {len(v)} | {sum(v):.1f} |" for (lg, st), v in order]
    return out


def _weeks(cov: Sequence[Mapping[str, Any]], test: Callable[[Mapping], bool]) -> str:
    wk = sorted({int(r["week"]) for r in cov if test(r)})
    return ", ".join(map(str, wk)) or "none"


def capture_list(cov: Sequence[Mapping[str, Any]]) -> List[str]:
    """What to start capturing, named from the gaps in the coverage table."""
    no_rec = _weeks(cov, lambda r: not r["archived_record"])
    no_board = _weeks(cov, lambda r: r["board_before_deadline"] == "none")
    no_snap = _weeks(cov, lambda r: r["sleeper_proj_point_in_time"] == "n")

    def no_pool(lg: str) -> str:
        return _weeks(cov, lambda r: r["league"] == lg and r["pool_known"] == "none")

    pool_gaps = "; ".join(
        f"{lg} wk {no_pool(lg)}" for lg in sorted({r["league"] for r in cov})
    )
    return [
        "- A waiver record per league written BEFORE each cutoff "
        f"(missing in some league for weeks {no_rec}; week 7's are reconstructions).",
        "- A bid on every listed candidate in that record "
        "(several pre-cutoff records carry 0 bids, see bids_computed).",
        "- A Sleeper projection + status snapshot before every cutoff "
        f"(none for weeks {no_snap}).",
        f"- A weekly board written before every cutoff (none for weeks {no_board}).",
        "- Dated full rostered lists + my roster for ESPN and Yahoo each Tuesday "
        f"(pool unknown: {pool_gaps}).",
        "- The Yahoo transaction log (claims, bids, winners): no headless reader "
        "exists, so Feetball outcomes are the ledger read-back only.",
        "- Mantis and Feetball claims as structured YAML lines (they live in "
        "comments) and a ledger row for every Mantis claim.",
        "- Human edits as fields (model bid, agreed bid, reason), not prose.",
        "- The model's own rank/bid for any name a human adds that the report "
        "did not list.",
    ]


COVERAGE_MD = [
    "league",
    "week",
    "archived_record",
    "reconstruction_records",
    "revisions",
    "bids_computed",
    "claims_yaml",
    "ledger_attempts",
    "platform_outcomes",
    "board_before_deadline",
    "pool_known",
    "sleeper_proj_point_in_time",
    "news_articles_before_cutoff",
    "grade",
]
MISS_MD = [
    "league",
    "rank",
    "week",
    "player",
    "pos",
    "hindsight_gain",
    "window_weeks",
    "first_failure",
    "evidence",
    "n_news_before_cutoff",
    "newest_news_utc",
    "proj_rank_at_pos",
    "pool_source",
]
NOTES = [
    "- Weeks without a pre-cutoff record: the initial recommendation and the "
    "shortlist/ranking stages are UNKNOWN (no archived record).",
    "- All week-7 records were written 2026-12-16/20, months after the run, by "
    "`scripts/audit_waiver_skill.py` (default `--week 7`; it shells out to "
    "`waiver_wire.py --week N`): reconstructions, never what we knew.",
    "- Sleeper projections fetched by `waiver_replay` are as served today; only "
    "`gameday_inputs` snapshots taken before a cutoff count as point-in-time.",
    "- ESPN/Yahoo actual points are Bronze weekly under half-PPR "
    "(`scoring_calculator`), not each site's exact settings. DST/K have no "
    "actuals here: their claims show no points and DST/K misses are not scored.",
    "- `news` as a first failure means no article in OUR Bronze feeds in the 7 "
    "days before the cutoff (published and fetched before it) while the "
    "projection ranked the player below the top "
    f"{wd.PROJ_TOP_K} free agents at his position. It measures feed coverage "
    "as much as the news.",
]


def render_summary(
    run: ReplayRun,
    cov: List[Dict[str, Any]],
    dec: List[Dict[str, Any]],
    misses: List[Dict[str, Any]],
) -> str:
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    recs = run.rec_summary.values()
    ysrc = ", ".join(run.yaml_sources[w] for w in sorted(run.yaml_sources))
    lines = [
        f"# Waiver decision replay — season {run.season}",
        "",
        f"generated_at: {now}",
        "",
        f"Weeks 1-{run.through}; actual points through week {run.last_week} "
        "(last complete week). Decision cutoff = Wednesday 04:00 UTC of the "
        "waiver week (`waiver_scorecard.week_cutoff` + 2h, see "
        "`src/waiver_decisions.py`). A record written before it is *archived*; "
        "after it, a *reconstruction*.",
        "",
        "## Sample sizes",
        "",
        f"- decisions: {_counts(r['league'] for r in dec)}",
        f"- records: {len(run.records)} files; archived (pre-cutoff) "
        f"{sum(s['archived'] for s in recs)}, reconstructions "
        f"{sum(s['reconstruction'] for s in recs)}",
        f"- ledger: {len(run.ledger)} rows -> {len(run.ledger_groups)} claims "
        "after collapsing retries",
        f"- claims YAML weeks {sorted(run.yaml_sources)}: {ysrc}",
        f"- news articles with a publish time: {len(run.news)}",
        "",
        "## Platform result categories",
        "",
        "| league | result | n |",
        "|---|---|---|",
    ]
    res = Counter((r["league"], _short(r["result"])) for r in dec)
    lines += [f"| {lg} | {r} | {n} |" for (lg, r), n in sorted(res.items())]
    lines += ["", "## Unknowns", ""]
    lines += [f"- {u}" for u in sorted(set(run.unknowns))] + NOTES
    lines += ["", "## Coverage", ""] + md_table(cov, COVERAGE_MD)
    lines += ["", "## Reconciliation against platform records", ""]
    for lg in ("mantis", "la_liga"):
        if lg not in run.leagues:
            continue
        rows = [r for r in dec if r["league"] == lg]
        plat = run.leagues[lg].platform_claims
        if plat is not None:  # the replayed weeks only
            plat = [p for p in plat if p["week"] in run.cutoffs]
        if plat is None:
            lines.append(f"- {lg}: platform log UNKNOWN")
            continue
        yaml_rows = [r for r in rows if r["yaml_status"]]
        matched = sum(1 for r in yaml_rows if r["platform_bid"] is not None)
        orphan = sum(
            1 for r in rows if r["platform_bid"] is not None and not r["yaml_status"]
        )
        claim_weeks = sorted(
            {p["week"] for p in plat if not p["result"].startswith("won (free")}
        )
        lines.append(
            f"- {lg}: the site log has {len(plat)} of our moves "
            f"({_counts(_short(p['result']) for p in plat)}), claims in weeks "
            f"{claim_weeks}; YAML covers weeks "
            f"{sorted({r['week'] for r in yaml_rows})}: {matched} YAML claims "
            f"matched a site claim, {len(yaml_rows) - matched} did not "
            f"({_counts(r['result'] for r in yaml_rows if r['platform_bid'] is None)})"
            f"; {orphan} site moves have no YAML line."
        )
    fb = [r for r in dec if r["league"] == "feetball"]
    if "feetball" in run.leagues:
        lines.append(
            f"- feetball: no site log; {len(fb)} decision rows from YAML/ledger/"
            f"records: {_counts(_short(r['result']) for r in fb)}"
        )
    lines += [
        "",
        f"## Cost by first failure stage (hindsight gain >= {MIN_GAIN})",
        "",
        "Hindsight gain = (best legal lineup's ACTUAL points over weeks W..W+3 "
        "with the player added) - (without), roster frozen at the cutoff, no "
        "drop charged. An upper bound that knows the results; never a feature. "
        "One row per player (his best week).",
        "",
    ]
    lines += _stage_table(misses, "n")
    top_wk: Dict[Tuple[str, int], Mapping[str, Any]] = {}
    for m in misses:
        k = (m["league"], m["week"])
        if k not in top_wk or m["hindsight_gain"] > top_wk[k]["hindsight_gain"]:
            top_wk[k] = m
    lines += [
        "",
        "These sums overlap: free agents compete for the same lineup slot (five "
        "QBs in one week are one QB of gain), so read n and the order, not the "
        "total. Non-overlapping view, the single biggest miss per league-week:",
        "",
    ]
    lines += _stage_table(list(top_wk.values()), "league-weeks")
    lines += [
        "",
        "Miss computation: "
        + "; ".join(
            f"{k}: {v['weeks_computed']} weeks with a known pool, "
            f"{v['players_with_gain']} players with any gain, "
            f"{v['attributed']} >= {MIN_GAIN}"
            for k, v in sorted(run.miss_counts.items())
        ),
        "",
        f"## Top misses (top {TOP_MISSES} per league)",
        "",
    ]
    lines += md_table([m for m in misses if m["rank"] <= TOP_MISSES], MISS_MD)
    lines += [
        "",
        "## Week-15 targets with gain4 == 0 (reproduction)",
        "",
        "| league | record | generated_at | zero gain4 / targets |",
        "|---|---|---|---|",
    ]
    lines += gain4_counts(run.records)
    lines += ["", "## Capture prospectively", ""] + capture_list(cov)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main


def load_registry(no_network: bool) -> Dict[str, Any]:
    """The Sleeper player registry; offline, only the on-disk cache."""
    if no_network:
        if not registry_path().exists():
            return {}
        return json.loads(registry_path().read_text(encoding="utf-8"))
    from src.sleeper_player_map import load_sleeper_players

    return load_sleeper_players(max_age_days=3650, cache_path=str(registry_path()))


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--league", default="all", choices=("all",) + LEAGUES)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument(
        "--no-network", action="store_true", help="caches only; no Sleeper/ESPN reads"
    )
    ap.add_argument(
        "--last-week", type=int, help="last complete week (default: from the schedule)"
    )
    ap.add_argument(
        "--through-week",
        type=int,
        help="last waiver week to cover (default: latest run)",
    )
    args = ap.parse_args(argv)
    if args.season not in SUPPORTED_SEASONS:
        # the league presets, claims files, git pool files and the ledger
        # describe the 2026 leagues only; another season would mix them in
        ap.error(
            f"--season {args.season}: only {SUPPORTED_SEASONS} can be replayed "
            "(league ids, claims and pool files are that season's)"
        )
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    args.out = (
        args.out
        or REPO_ROOT / "data" / "cache" / "waiver_replay" / f"season={args.season}"
    )
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.no_network:
        try:  # ESPN cookies live in .env; read by the library, never printed
            from dotenv import load_dotenv

            load_dotenv(REPO_ROOT / ".env")
        except ImportError:  # pragma: no cover
            pass

    run = ReplayRun(args)
    wanted = run.wanted
    if "mantis" in wanted:  # it also loads the Sleeper registry
        run.leagues["mantis"] = run.setup_mantis()
    if not run.registry:
        run.registry = load_registry(args.no_network)
        if not run.registry:
            run.unknowns.append(
                "Sleeper player registry: not cached and --no-network "
                "(Sleeper snapshots cannot be named)"
            )
    if "la_liga" in wanted:
        run.leagues["la_liga"] = run.setup_la_liga()
    if "feetball" in wanted:
        run.leagues["feetball"] = run.setup_feetball()

    dec = run.decisions()
    cov = run.coverage()
    misses = run.misses()
    _write_csv(args.out / "coverage.csv", cov, COVERAGE_COLS)
    _write_csv(args.out / "decisions.csv", dec, DECISION_COLS)
    _write_csv(args.out / "misses.csv", misses, MISS_COLS)
    (args.out / "summary.md").write_text(
        render_summary(run, cov, dec, misses), encoding="utf-8"
    )
    logger.info(
        "wrote %s/{coverage,decisions,misses}.csv and summary.md", _rel(args.out)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
