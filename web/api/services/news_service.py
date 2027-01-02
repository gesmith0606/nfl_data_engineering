"""
Service layer for reading player news and sentiment data.

Supports three data tiers:
  1. Gold sentiment Parquet  -- aggregated per-player-week multipliers
  2. Silver signals JSON     -- individual news items with extracted fields
  3. Bronze documents JSON   -- raw documents (title, body, URL) from RSS/Reddit/Sleeper

The news feed is built primarily from Bronze documents (which carry titles, URLs,
and body text) enriched with Silver signal data (sentiment scores, event flags).
This approach gives the frontend rich, readable news items rather than the sparse
signal records in Silver.

All reads fall back gracefully to empty results when files do not exist.
This is intentional: the pipeline may not have ingested sentiment data yet.
"""

import json
import logging
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..config import BRONZE_SENTIMENT_DIR, GOLD_SENTIMENT_DIR, SILVER_SENTIMENT_DIR

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Data path constants
# ---------------------------------------------------------------------------

_GOLD_SENTIMENT_DIR = GOLD_SENTIMENT_DIR
_SILVER_SIGNALS_DIR = SILVER_SENTIMENT_DIR / "signals"
_SILVER_ENRICHED_DIR = SILVER_SENTIMENT_DIR / "signals_enriched"
_BRONZE_SENTIMENT_DIR = BRONZE_SENTIMENT_DIR


# ---------------------------------------------------------------------------
# Event vocabulary (Plan 61-05)
# ---------------------------------------------------------------------------
# Mirror of the 12-flag vocabulary locked by Plan 61-02 in
# ``src/sentiment/processing/rule_extractor.py``. This is the single source of
# truth for event-flag -> human-readable label mapping on the API side.

EVENT_LABELS: Dict[str, str] = {
    "is_ruled_out": "Ruled Out",
    "is_inactive": "Inactive",
    "is_questionable": "Questionable",
    "is_suspended": "Suspended",
    "is_returning": "Returning",
    "is_traded": "Traded",
    "is_released": "Released",
    "is_signed": "Signed",
    "is_activated": "Activated",
    "is_usage_boost": "Usage Boost",
    "is_usage_drop": "Usage Drop",
    "is_weather_risk": "Weather Risk",
    # Phase 72 EVT-01: 7 new draft-season flags appended after the existing
    # 12 (preserves category grouping per CONTEXT). All surface ONLY via
    # the event_flags: List[str] field — no new top-level NewsItem bools.
    "is_drafted": "Drafted",
    "is_rumored_destination": "Rumored Destination",
    "is_coaching_change": "Coaching Change",
    "is_trade_buzz": "Trade Buzz",
    "is_holdout": "Holdout",
    "is_cap_cut": "Cap Cut",
    "is_rookie_buzz": "Rookie Buzz",
}

# Discrete sentiment buckets per D-03. NOT a continuous score.
NEGATIVE_FLAGS = frozenset(
    {
        "is_ruled_out",
        "is_inactive",
        "is_suspended",
        "is_usage_drop",
        "is_weather_risk",
        "is_released",
        # Phase 72: cap cut + holdout are bearish.
        "is_cap_cut",
        "is_holdout",
    }
)
POSITIVE_FLAGS = frozenset(
    {
        "is_returning",
        "is_activated",
        "is_usage_boost",
        "is_signed",
        # Phase 72: drafted + rookie buzz lean bullish.
        "is_drafted",
        "is_rookie_buzz",
    }
)
NEUTRAL_FLAGS = frozenset(
    {
        "is_traded",
        "is_questionable",
        # Phase 72: rumored destinations + trade buzz + coaching changes
        # are informational — not directional fantasy signals.
        "is_rumored_destination",
        "is_trade_buzz",
        "is_coaching_change",
    }
)

# 32 NFL teams — used to zero-fill /news/team-events.
NFL_TEAM_ABBRS: Tuple[str, ...] = (
    "ARI",
    "ATL",
    "BAL",
    "BUF",
    "CAR",
    "CHI",
    "CIN",
    "CLE",
    "DAL",
    "DEN",
    "DET",
    "GB",
    "HOU",
    "IND",
    "JAX",
    "KC",
    "LA",
    "LAC",
    "LV",
    "MIA",
    "MIN",
    "NE",
    "NO",
    "NYG",
    "NYJ",
    "PHI",
    "PIT",
    "SEA",
    "SF",
    "TB",
    "TEN",
    "WAS",
)


def _extract_event_flags(events: Dict[str, Any]) -> List[str]:
    """Map a Silver ``events`` dict to a list of human-readable labels.

    Args:
        events: The ``events`` sub-dict from a Silver signal record.

    Returns:
        Labels for every True flag, ordered by the canonical ``EVENT_LABELS``
        iteration (stable across runs). Unknown or missing keys are ignored.
    """
    if not isinstance(events, dict):
        return []

    labels: List[str] = []
    for flag, label in EVENT_LABELS.items():
        if bool(events.get(flag, False)):
            labels.append(label)
    return labels


def _bucket_for_flag(flag: str) -> Optional[str]:
    """Return the sentiment bucket for an event flag, or None if unknown."""
    if flag in NEGATIVE_FLAGS:
        return "negative"
    if flag in POSITIVE_FLAGS:
        return "positive"
    if flag in NEUTRAL_FLAGS:
        return "neutral"
    return None


def _classify_sentiment(negative: int, positive: int, neutral: int) -> str:
    """Bucket-classify a team/player given discrete event counts.

    Args:
        negative: Count of bearish events.
        positive: Count of bullish events.
        neutral: Count of neutral events (not used in the comparison).

    Returns:
        One of ``"bearish"``, ``"bullish"``, ``"neutral"``.
    """
    # 1.5x dominance threshold — avoids flipping labels on a single event.
    if negative > positive * 1.5 and negative > 0:
        return "bearish"
    if positive > negative * 1.5 and positive > 0:
        return "bullish"
    return "neutral"


# ---------------------------------------------------------------------------
# Parquet helpers
# ---------------------------------------------------------------------------


def _latest_parquet(directory: Path) -> Optional[Path]:
    """Return the newest Parquet in *directory* by filename timestamp, or None.

    Filenames carry a YYYYMMDD_HHMMSS generation timestamp, so a name sort is
    chronological. Do NOT sort on mtime: the HF Spaces deployment clones the
    repo at build time, giving every file the same mtime.
    """
    if not directory.exists():
        return None
    parquets = sorted(directory.glob("*.parquet"), key=lambda p: p.name)
    return parquets[-1] if parquets else None


def _load_gold_sentiment(season: int, week: int) -> pd.DataFrame:
    """Load Gold aggregated sentiment for a season/week.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        DataFrame with one row per player, or empty DataFrame if unavailable.
    """
    week_dir = _GOLD_SENTIMENT_DIR / f"season={season}" / f"week={week:02d}"
    parquet_path = _latest_parquet(week_dir)
    if parquet_path is None:
        logger.debug(
            "No Gold sentiment parquet found for season=%d week=%d", season, week
        )
        return pd.DataFrame()

    try:
        df = pd.read_parquet(parquet_path)
        logger.debug("Loaded %d Gold sentiment rows from %s", len(df), parquet_path)
        return df
    except Exception as exc:
        logger.warning(
            "Could not read Gold sentiment parquet %s: %s", parquet_path, exc
        )
        return pd.DataFrame()


# ---------------------------------------------------------------------------
# Silver signal helpers
# ---------------------------------------------------------------------------


def _find_silver_files(season: int, week: int) -> List[Path]:
    """Find all Silver signal JSON files for a season/week.

    Args:
        season: NFL season year.
        week: NFL week number.

    Returns:
        List of Path objects sorted by modification time, newest first.
    """
    season_dir = _SILVER_SIGNALS_DIR / f"season={season}"
    week_dir = season_dir / f"week={week:02d}"

    files: List[Path] = []
    if week_dir.exists():
        files.extend(week_dir.glob("*.json"))
    if season_dir.exists():
        files.extend(f for f in season_dir.glob("*.json") if f.is_file())

    return sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)


def _find_silver_files_all_weeks(season: int) -> List[Path]:
    """Find all Silver signal JSON files for every week in a season.

    Args:
        season: NFL season year.

    Returns:
        List of Path objects sorted by modification time, newest first.
    """
    season_dir = _SILVER_SIGNALS_DIR / f"season={season}"
    if not season_dir.exists():
        return []

    files: List[Path] = []
    for week_dir in season_dir.iterdir():
        if week_dir.is_dir() and week_dir.name.startswith("week="):
            files.extend(week_dir.glob("*.json"))
    # Also pick up any JSON files directly in the season dir
    files.extend(f for f in season_dir.glob("*.json") if f.is_file())

    return sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)


def _load_silver_records(files: List[Path]) -> List[Dict[str, Any]]:
    """Load all signal records from a list of Silver JSON files.

    Args:
        files: List of paths to Silver signal JSON files.

    Returns:
        Flat list of signal record dicts.
    """
    records: List[Dict[str, Any]] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read Silver file %s: %s", path, exc)
            continue

        if isinstance(data, dict):
            batch = data.get("records", [])
        elif isinstance(data, list):
            batch = data
        else:
            continue

        records.extend(r for r in batch if isinstance(r, dict))

    return records


def _build_silver_index(
    records: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Build a doc_id -> silver record lookup for enrichment.

    Args:
        records: List of Silver signal record dicts.

    Returns:
        Dict mapping doc_id to the silver record with highest sentiment confidence.
    """
    index: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        doc_id = rec.get("doc_id") or rec.get("external_id")
        if doc_id is None:
            continue
        key = str(doc_id)
        existing = index.get(key)
        if existing is None or (
            rec.get("sentiment_confidence", 0) > existing.get("sentiment_confidence", 0)
        ):
            index[key] = rec
    return index


# ---------------------------------------------------------------------------
# LLM enrichment sidecar (Plan 61-06)
# ---------------------------------------------------------------------------


def _find_enriched_files(season: int, week: int) -> List[Path]:
    """Return sidecar enrichment files for a season/week, newest first.

    Sidecar path shape (from ``src.sentiment.enrichment.llm_enrichment``):
        ``data/silver/sentiment/signals_enriched/season=YYYY/week=WW/enriched_*.json``

    Returns an empty list when the sidecar tree does not exist — the
    news feed silently degrades to un-enriched records.
    """
    week_dir = _SILVER_ENRICHED_DIR / f"season={season}" / f"week={week:02d}"
    if not week_dir.exists():
        return []
    return sorted(
        week_dir.glob("enriched_*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )


def _load_enriched_summary_index(season: int, week: int) -> Dict[str, Dict[str, Any]]:
    """Build a ``doc_id -> {"summary", "refined_category"}`` lookup.

    Safe to call on any season/week — returns an empty dict when no
    sidecar files exist or every sidecar fails to parse. The most recent
    sidecar for a given doc_id wins.

    Args:
        season: NFL season year.
        week: NFL week number.

    Returns:
        Dict keyed by Silver ``doc_id`` with enrichment fields attached.
    """
    files = _find_enriched_files(season, week)
    if not files:
        return {}

    index: Dict[str, Dict[str, Any]] = {}
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read enriched sidecar %s: %s", path, exc)
            continue

        if not isinstance(data, dict):
            continue
        records = data.get("records") or []
        if not isinstance(records, list):
            continue

        for rec in records:
            if not isinstance(rec, dict):
                continue
            doc_id = rec.get("doc_id") or rec.get("signal_id")
            if doc_id is None:
                continue
            summary = rec.get("summary")
            refined_category = rec.get("refined_category")
            if summary is None and refined_category is None:
                continue
            key = str(doc_id)
            # Sidecars iterated newest-first above; keep the first match
            if key not in index:
                index[key] = {
                    "summary": summary,
                    "refined_category": refined_category,
                }
    return index


def _load_enriched_summary_index_all() -> Dict[str, Dict[str, Any]]:
    """Build the doc_id -> enrichment lookup across every sidecar directory.

    The trailing-window feeds (top stories, sentiment rankings) span week
    and season boundaries — offseason docs are enriched under the last
    completed week (e.g. season=2025/week=18) while the API's notion of
    the current season is 2026 — so a single (season, week) lookup misses
    everything. Newer season/week directories win on doc_id collisions.

    This sits on the homepage hot path, so the JSON-parsing scan is cached
    behind an mtime token (same pattern as ``_player_id_team_map_cached``):
    the token is the max mtime across the week directories, which changes
    whenever a new sidecar file lands, so the cache self-invalidates after
    each enrichment run at the cost of a handful of ``stat`` calls.

    Returns:
        Dict keyed by Silver ``doc_id`` with enrichment fields attached;
        empty when no sidecar tree exists.
    """
    if not _SILVER_ENRICHED_DIR.exists():
        return {}
    week_dirs = sorted(_SILVER_ENRICHED_DIR.glob("season=*/week=*"))
    if not week_dirs:
        return {}
    token = max(p.stat().st_mtime for p in week_dirs)
    return _load_enriched_summary_index_all_cached(str(_SILVER_ENRICHED_DIR), token)


@lru_cache(maxsize=2)
def _load_enriched_summary_index_all_cached(
    root_str: str, _mtime_token: float
) -> Dict[str, Dict[str, Any]]:
    index: Dict[str, Dict[str, Any]] = {}
    root = Path(root_str)
    for season_dir in sorted(root.glob("season=*"), reverse=True):
        try:
            season = int(season_dir.name.split("=", 1)[1])
        except ValueError:
            continue
        for week_dir in sorted(season_dir.glob("week=*"), reverse=True):
            try:
                week = int(week_dir.name.split("=", 1)[1])
            except ValueError:
                continue
            for key, entry in _load_enriched_summary_index(season, week).items():
                index.setdefault(key, entry)
    return index


def _apply_enrichment(
    items: List[Dict[str, Any]],
    enriched_index: Dict[str, Dict[str, Any]],
) -> int:
    """Merge enrichment fields into a list of NewsItem dicts in place.

    The ``NewsItem.summary`` field is populated from the enriched sidecar
    when available; absent entries stay ``None`` (the default). Also
    overrides ``category`` with ``refined_category`` when the latter is
    present — the news card displays the sharper LLM category.

    Args:
        items: NewsItem dicts to update in place.
        enriched_index: Lookup keyed by doc_id.

    Returns:
        The number of items that received at least one enrichment field.
    """
    if not enriched_index:
        return 0

    applied = 0
    for item in items:
        doc_id = str(item.get("doc_id") or "")
        if not doc_id:
            continue
        entry = enriched_index.get(doc_id)
        if not entry:
            continue
        summary = entry.get("summary")
        refined = entry.get("refined_category")
        touched = False
        if summary and not item.get("summary"):
            item["summary"] = summary
            touched = True
        if refined:
            # Prefer the LLM-refined category for display; leave the raw
            # rule-extracted category available on downstream processors.
            item["category"] = refined
            touched = True
        if touched:
            applied += 1
    return applied


# ---------------------------------------------------------------------------
# Bronze document helpers
# ---------------------------------------------------------------------------


def _find_bronze_files_for_season(season: int) -> List[Path]:
    """Find all Bronze document JSON files for a season across all sources.

    The bronze directory structure is:
        data/bronze/sentiment/{source}/season=YYYY/{files}.json

    where source is rss, reddit, sleeper, etc.

    Args:
        season: NFL season year.

    Returns:
        List of Path objects, newest first.
    """
    files: List[Path] = []

    if not _BRONZE_SENTIMENT_DIR.exists():
        return files

    # Walk source-level directories: rss/, reddit/, sleeper/
    for source_dir in _BRONZE_SENTIMENT_DIR.iterdir():
        if not source_dir.is_dir():
            continue
        # Check for season subdirectory within each source
        season_dir = source_dir / f"season={season}"
        if season_dir.exists():
            files.extend(season_dir.glob("*.json"))

    return sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)


def _load_bronze_records(files: List[Path]) -> List[Dict[str, Any]]:
    """Load Bronze document records from a list of JSON files.

    Handles both the ``items`` key (current pipeline format) and the legacy
    ``documents`` key.

    Args:
        files: List of paths to Bronze JSON files.

    Returns:
        Flat list of document dicts.
    """
    records: List[Dict[str, Any]] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read Bronze file %s: %s", path, exc)
            continue

        if isinstance(data, list):
            records.extend(r for r in data if isinstance(r, dict))
        elif isinstance(data, dict):
            # Current pipeline uses "items"; legacy uses "documents"
            items = data.get("items") or data.get("documents") or []
            if items:
                records.extend(r for r in items if isinstance(r, dict))
            elif "external_id" in data or "title" in data:
                records.append(data)

    return records


def _build_bronze_index(
    records: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Build a lookup of external_id -> bronze record for enrichment.

    Args:
        records: List of bronze document dicts.

    Returns:
        Dict mapping external_id to the full bronze record.
    """
    index: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        ext_id = rec.get("external_id") or rec.get("id")
        if ext_id:
            index[str(ext_id)] = rec
    return index


@lru_cache(maxsize=1024)
def _bronze_file_links(path_str: str) -> Dict[str, Tuple[str, Any, str]]:
    """external_id -> (http(s) URL, published_at, title) for one Bronze file.

    Cached by path alone: ingestion writes a new timestamped file each run
    and never rewrites an old one.
    """
    links: Dict[str, Tuple[str, Any, str]] = {}
    for rec in _load_bronze_records([Path(path_str)]):
        for url in (rec.get("url"), rec.get("permalink")):
            if str(url).startswith(("http://", "https://")):
                links[str(rec.get("external_id"))] = (
                    url,
                    _parse_published_at(rec.get("published_at")),
                    str(rec.get("title") or "").strip(),
                )
                break
    return links


def _resolve_bronze_urls(records: List[Dict[str, Any]]) -> Dict[str, str]:
    """Article URL per doc_id for Silver *records* that carry none.

    Publishers reuse one id for successive versions of an article (a weekly
    "how to watch" page), each with its own title and URL. The version whose
    title opens the Silver excerpt wins, then the one with the same
    published_at, then the newest.

    A document is ingested after it is published, so files older than the
    oldest story cannot hold it. Recency comes from the filename timestamp
    (mtimes are meaningless on a fresh clone); all season directories are
    searched, newest file first.
    """
    oldest = min(rec["_published_dt"] for rec in records)
    floor = (oldest - timedelta(days=1)).strftime("%Y%m%d_%H%M%S")
    stamped = sorted(
        (
            (path.stem[-15:], str(path))
            for path in _BRONZE_SENTIMENT_DIR.glob("*/season=*/*.json")
        ),
        reverse=True,
    )

    pending = {str(rec.get("doc_id")): rec for rec in records}
    best: Dict[str, Tuple[int, str]] = {}
    for stamp, path_str in stamped:
        if not pending or stamp < floor:
            break
        links = _bronze_file_links(path_str)
        for doc_id in pending.keys() & links.keys():
            url, published, title = links[doc_id]
            rec = pending[doc_id]
            excerpt = (rec.get("raw_excerpt") or "").strip()
            if title and excerpt.startswith(title):
                match = 2
            else:
                match = int(published == rec["_published_dt"])
            if doc_id not in best or match > best[doc_id][0]:
                best[doc_id] = (match, url)
            if match == 2:
                del pending[doc_id]
    return {doc_id: url for doc_id, (_, url) in best.items()}


# ---------------------------------------------------------------------------
# Event attribution (GIQ review P0-2)
# ---------------------------------------------------------------------------
# An article can carry several signals (one per player it names). The feed
# shows ONE player per article, so the item must carry that player's own
# flags, and a status claim ("Ruled Out") must never sit on a name we could
# not resolve to a real player. Signals already stored by an older rule
# extractor could stamp one player's status on every player in the sentence
# ("Ewers will start after Lawrence was ruled out" -> both "Ruled Out"), so
# rule-extracted status flags are re-checked against the current extractor
# at read time. Stored data is never rewritten.

# Player-status flags: claims about one specific player's availability.
_STATUS_FLAGS: Tuple[str, ...] = (
    "is_ruled_out",
    "is_inactive",
    "is_questionable",
    "is_suspended",
    "is_returning",
    "is_activated",
)


def _build_silver_doc_index(
    records: List[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Group Silver signal records by originating document.

    Args:
        records: List of Silver signal record dicts.

    Returns:
        Dict mapping doc_id to every signal extracted from that document,
        in load order.
    """
    index: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        doc_id = rec.get("doc_id") or rec.get("external_id")
        if doc_id is None:
            continue
        index.setdefault(str(doc_id), []).append(rec)
    return index


def _is_rule_extracted(rec: Dict[str, Any]) -> bool:
    """Return True when a Silver record came from the regex RuleExtractor.

    Args:
        rec: Silver signal record.

    Returns:
        Whether the record was written by the rule extractor.
    """
    return rec.get("extractor") == "rule" or rec.get("model_version") == (
        "RuleExtractor"
    )


@lru_cache(maxsize=4096)
def _misattributed_status(text: str) -> Dict[str, frozenset]:
    """Status flags the current rule extractor denies a player in ``text``.

    See ``RuleExtractor.misattributed_status``: a flag whose trigger sits in
    the player's sentence but in another player's clause.

    Args:
        text: Document text (title + blank line + body, or a raw excerpt).

    Returns:
        Dict of player_name -> frozenset of denied status flags. Empty when
        the re-check fails (stored flags are then kept as they are).
    """
    try:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        return RuleExtractor().misattributed_status({"title": text, "body_text": ""})
    except Exception as exc:  # pragma: no cover — defensive, regex only
        logger.warning("Rule re-check failed: %s", exc)
        return {}


def _doc_text(
    bronze_rec: Optional[Dict[str, Any]], silver_rec: Optional[Dict[str, Any]]
) -> str:
    """Text the rule extractor saw for a document, for the status re-check.

    Args:
        bronze_rec: Bronze document (full title + body), if available.
        silver_rec: Silver record (``raw_excerpt`` fallback), if available.

    Returns:
        The combined text, or an empty string when neither is available.
    """
    if bronze_rec:
        title = bronze_rec.get("title") or ""
        body = (
            bronze_rec.get("body_text")
            or bronze_rec.get("body")
            or bronze_rec.get("news_body")
            or ""
        )
        return f"{title}\n\n{body}".strip()
    return ((silver_rec or {}).get("raw_excerpt") or "").strip()


def _attributed_events(silver_rec: Dict[str, Any], doc_text: str) -> Dict[str, Any]:
    """The events a Silver record may display for its own player.

    * No resolved ``player_id`` on a named subject ("Lions' Jahmyr",
      "Jacksonville Jaguars"): every status flag is cleared.
    * A rule-extracted status flag is cleared when the current extractor
      finds its trigger in this player's sentence but in ANOTHER player's
      clause (the pre-fix cross-attribution). Anything else, or a record
      with no text to re-check, is kept as stored.

    Non-status events (usage, transactions, ...) pass through unchanged.

    Args:
        silver_rec: One Silver signal record.
        doc_text: Text of the source document (see ``_doc_text``).

    Returns:
        A copy of the record's ``events`` dict with unsupported status
        flags set to False.
    """
    events = dict(silver_rec.get("events") or {})
    held = [f for f in _STATUS_FLAGS if events.get(f)]
    if not held:
        return events
    if silver_rec.get("player_name") and not silver_rec.get("player_id"):
        for flag in held:
            events[flag] = False
        return events
    if _is_rule_extracted(silver_rec) and doc_text:
        denied = _misattributed_status(doc_text).get(
            silver_rec.get("player_name") or "", frozenset()
        )
        for flag in held:
            if flag in denied:
                events[flag] = False
    return events


def _status_rejected(silver_rec: Dict[str, Any], doc_text: str) -> bool:
    """Return True when a record's status flag was rejected by attribution.

    A rule-extracted record carries the sentiment of the ONE pattern that
    set its flags, so when that status is rejected its sentiment score is
    an artifact too and must not be shown or aggregated.

    Args:
        silver_rec: One Silver signal record.
        doc_text: Text of the source document (see ``_doc_text``).

    Returns:
        Whether any stored status flag was cleared by ``_attributed_events``.
    """
    stored = silver_rec.get("events") or {}
    if not any(stored.get(f) for f in _STATUS_FLAGS):
        return False
    kept = _attributed_events(silver_rec, doc_text)
    return any(stored.get(f) and not kept.get(f) for f in _STATUS_FLAGS)


def _pick_signal(
    signals: List[Dict[str, Any]],
    doc_text: str,
    player_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Choose the one signal a single-player news item is built from.

    Order: only the requested ``player_id``'s signals when one is asked for
    (None if that player has none here, so the caller can build an
    unflagged item for them); otherwise resolved players (or, failing those, subject-less team
    signals), then a player with a supported status flag, then the highest
    confidence (first wins ties). A name that did not resolve to a player
    ("Lions' Jahmyr", "Jacksonville Jaguars") is never chosen: the item
    then falls back to the Bronze record's own resolved player, unflagged.

    Args:
        signals: Every Silver signal for one document.
        doc_text: Document text for the status re-check.
        player_id: Optional player the caller is asking about.

    Returns:
        The chosen record, or None when ``signals`` is empty.
    """
    if not signals:
        return None
    if player_id:
        pool = [r for r in signals if str(r.get("player_id") or "") == player_id]
    else:
        resolved = [r for r in signals if r.get("player_id")]
        pool = resolved or [r for r in signals if not r.get("player_name")]
    if not pool:
        return None

    def _rank(rec: Dict[str, Any]) -> Tuple[bool, float]:
        events = _attributed_events(rec, doc_text)
        has_status = any(events.get(f) for f in _STATUS_FLAGS)
        return has_status, float(rec.get("sentiment_confidence") or 0)

    return max(pool, key=_rank)


# Positions the daily Sleeper live-roster file covers (scripts/refresh_rosters.py).
_LIVE_ROSTER_POSITIONS = frozenset({"QB", "RB", "WR", "TE", "K"})


def _latest_file(pattern: str) -> Optional[Path]:
    """Newest file matching a timestamped-filename glob, or None."""
    import glob as _glob

    matches = sorted(_glob.glob(pattern))
    return Path(matches[-1]) if matches else None


@lru_cache(maxsize=4)
def _roster_rows_cached(
    path_str: str, _mtime: float
) -> Dict[str, Tuple[str, str, str]]:
    """player_id -> (player_name, team, position) from one roster parquet."""
    try:
        df = pd.read_parquet(
            path_str, columns=["player_id", "player_name", "team", "position"]
        )
    except Exception as exc:  # pragma: no cover — corrupted parquet
        logger.warning("Could not read roster parquet %s: %s", path_str, exc)
        return {}
    df = df.dropna(subset=["player_id"]).drop_duplicates("player_id", keep="last")
    return {
        str(r.player_id): (
            str(r.player_name or ""),
            str(r.team or ""),
            str(r.position or ""),
        )
        for r in df.itertuples(index=False)
    }


@lru_cache(maxsize=4)
def _live_teams_cached(path_str: str, _mtime: float) -> Dict[str, Optional[str]]:
    """name_key -> current team from the Sleeper live-roster parquet.

    Active entries win a name collision (same rule as
    ``team_roster_service._apply_live_corrections``); a name that still
    maps to two different teams, or a free agent, maps to None.
    """
    try:
        df = pd.read_parquet(path_str, columns=["name_key", "team", "status"])
    except Exception as exc:  # pragma: no cover — corrupted parquet
        logger.warning("Could not read live roster parquet %s: %s", path_str, exc)
        return {}
    df["_key"] = df["name_key"].astype(str).str.lower().str.strip()
    df["_active"] = df["status"].astype(str).eq("Active")
    out: Dict[str, Optional[str]] = {}
    for key, grp in df.groupby("_key"):
        active = grp[grp["_active"]]
        teams = set((active if len(active) else grp)["team"].dropna().astype(str))
        team = teams.pop() if len(teams) == 1 else None
        out[str(key)] = None if team in (None, "", "FA") else team
    return out


class _RosterLookup:
    """Player name + displayed team, resolved once per request.

    Sources (all committed to git, so the clone-based HF Spaces backend has
    them): the season's nflverse roster partition
    ``data/bronze/players/rosters/season=YYYY/`` (player_id -> name, team,
    position; refreshed rarely, the 2026 file is from April) and the daily
    Sleeper live roster ``data/bronze/players/rosters_live/season=YYYY/``
    (name -> current team, QB/RB/WR/TE/K only, committed by
    daily-sentiment.yml).

    Team rule (a wrong team is worse than none): the live team when the
    live file knows the player; no team when it should (fantasy position)
    but does not; otherwise the season roster's team only if the article's
    team hint does not contradict it.
    """

    def __init__(self, season: Optional[int]) -> None:
        root = _BRONZE_SENTIMENT_DIR.parent / "players"
        roster = None
        if season is not None:
            roster = _latest_file(
                str(root / "rosters" / f"season={season}" / "rosters_*.parquet")
            )
        if roster is None:
            roster = _latest_file(
                str(root / "rosters" / "season=*" / "rosters_*.parquet")
            )
            season = None
            if roster is not None:
                try:
                    season = int(roster.parent.name.split("=", 1)[1])
                except (IndexError, ValueError):
                    season = None
        live = None
        if season is not None:
            live = _latest_file(
                str(
                    root
                    / "rosters_live"
                    / f"season={season}"
                    / "sleeper_rosters_*.parquet"
                )
            )
        self._rows = (
            _roster_rows_cached(str(roster), roster.stat().st_mtime) if roster else {}
        )
        self._live = (
            _live_teams_cached(str(live), live.stat().st_mtime) if live else None
        )

    def name(self, player_id: Optional[str]) -> Optional[str]:
        """Roster name for a player id, or None."""
        row = self._rows.get(str(player_id)) if player_id else None
        return row[0] or None if row else None

    def team(
        self, player_id: Optional[str], article_team: Optional[str]
    ) -> Optional[str]:
        """The player's own team per the rule in the class docstring."""
        from .team_roster_service import canonical_team

        row = self._rows.get(str(player_id)) if player_id else None
        if row is None:
            return None
        name, roster_team, position = row
        if self._live is not None:
            key = name.lower().strip()
            if key in self._live:
                live_team = self._live[key]
                return canonical_team(live_team) if live_team else None
            if position in _LIVE_ROSTER_POSITIONS:
                return None
        if not roster_team:
            return None
        if article_team and canonical_team(str(article_team)) != canonical_team(
            roster_team
        ):
            return None
        return canonical_team(roster_team)


def _display_team(
    player_id: Optional[str],
    player_name: Optional[str],
    article_team: Optional[str],
    roster: Optional["_RosterLookup"] = None,
) -> Optional[str]:
    """Team shown next to a news item.

    A player item shows the player's OWN team (``_RosterLookup.team``); the
    article's team hint is often the opponent ("Lawrence ruled out vs.
    Texans" -> HOU), so it is never shown for a player. A named player we
    cannot place gets no team. Only an item about no player at all keeps the
    article's team hint.

    Args:
        player_id: Resolved player id of the item, if any.
        player_name: Displayed player name, if any.
        article_team: Bronze ``team`` / ``team_hint`` for the article.
        roster: Lookup built once per request; built here when omitted.

    Returns:
        Team abbreviation, or None.
    """
    if player_id:
        return (roster or _RosterLookup(None)).team(player_id, article_team)
    if player_name:
        return None
    return str(article_team).upper() if article_team else None


# ---------------------------------------------------------------------------
# Unified news item builder
# ---------------------------------------------------------------------------


def _build_news_item_from_bronze(
    bronze_rec: Dict[str, Any],
    silver_rec: Optional[Dict[str, Any]] = None,
    roster: Optional[_RosterLookup] = None,
    requested_player_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a unified NewsItem dict from a bronze record, optionally
    enriched with silver signal data (sentiment, events).

    Args:
        bronze_rec: Raw bronze document record.
        silver_rec: Optional matching silver signal record.
        roster: Per-request roster lookup (built here when omitted).
        requested_player_id: Player the caller asked for. When it has no Silver
            signal in this doc but Bronze resolved it, the item is built
            for that player, unflagged.

    Returns:
        Dict matching the NewsItem schema.
    """
    ext_id = bronze_rec.get("external_id") or bronze_rec.get("id")
    source_raw = bronze_rec.get("source", "unknown")

    # Normalize source names for display
    source = source_raw

    # Extract body snippet
    body = (
        bronze_rec.get("body_text")
        or bronze_rec.get("body")
        or bronze_rec.get("news_body")
        or ""
    )
    body_snippet = body[:200] if body else None

    # Get player info from silver first, then bronze
    player_id = None
    player_name = None
    team = None

    if silver_rec:
        player_id = silver_rec.get("player_id")
        player_name = silver_rec.get("player_name")

    if not player_name:
        player_name = bronze_rec.get("player_name")
    roster = roster or _RosterLookup(None)
    requested = requested_player_id
    resolved_ids = [str(p) for p in bronze_rec.get("resolved_player_ids") or []]
    if not player_id and requested and requested in resolved_ids:
        # Asked for this player; Bronze resolved them but no Silver signal
        # names them (e.g. Ewers in the Lawrence-ruled-out article).
        player_id = requested
        player_name = player_name or roster.name(requested)
    if not player_id and not (silver_rec or {}).get("player_name"):
        # Bronze RSS has resolved_player_ids list. Never borrow one for a
        # Silver name that did not resolve: that would put one player's id
        # (and team) under another name.
        if resolved_ids:
            player_id = resolved_ids[0]
        player_id = player_id or bronze_rec.get("resolved_player_id")

    team = _display_team(
        player_id,
        player_name,
        bronze_rec.get("team") or bronze_rec.get("team_hint"),
        roster,
    )

    # Sentiment from silver
    sentiment = None
    category = None
    events: Dict[str, Any] = {}
    if silver_rec:
        text = _doc_text(bronze_rec, silver_rec)
        events = _attributed_events(silver_rec, text)
        if not _status_rejected(silver_rec, text):
            sentiment = silver_rec.get("sentiment_score")
            category = silver_rec.get("category")

    # Published date
    published_at = bronze_rec.get("published_at") or bronze_rec.get("news_date")

    return {
        "doc_id": str(ext_id) if ext_id else None,
        "title": bronze_rec.get("title"),
        "source": source,
        "url": bronze_rec.get("url") or bronze_rec.get("permalink"),
        "published_at": published_at,
        "sentiment": sentiment,
        "category": category,
        "player_id": player_id,
        "player_name": player_name,
        "team": team,
        "is_ruled_out": bool(events.get("is_ruled_out", False)),
        "is_inactive": bool(events.get("is_inactive", False)),
        "is_questionable": bool(events.get("is_questionable", False)),
        "is_suspended": bool(events.get("is_suspended", False)),
        "is_returning": bool(events.get("is_returning", False)),
        "body_snippet": body_snippet,
        "event_flags": _extract_event_flags(events),
        # claude_primary extraction (Plan 71) writes the summary inline on
        # the Silver record (sidecar enrichment is skipped for those
        # envelopes), so honor it here; legacy records fall back to the
        # sidecar merge in _apply_enrichment.
        "summary": (silver_rec or {}).get("summary") or None,
        # Phase 72 EVT-02: subject attribution surface (defaults to "player").
        "subject_type": (silver_rec or {}).get("subject_type", "player"),
        "team_abbr": (silver_rec or {}).get("team_abbr"),
    }


def _build_news_item_from_silver(
    silver_rec: Dict[str, Any],
    roster: Optional[_RosterLookup] = None,
) -> Dict[str, Any]:
    """Build a NewsItem from a silver record when no matching bronze exists.

    Uses the raw_excerpt field as the body snippet.

    Args:
        silver_rec: Silver signal record dict.
        roster: Per-request roster lookup (built here when omitted).

    Returns:
        Dict matching the NewsItem schema.
    """
    text = _doc_text(None, silver_rec)
    events: Dict[str, Any] = _attributed_events(silver_rec, text)
    rejected = _status_rejected(silver_rec, text)
    doc_id = silver_rec.get("doc_id") or silver_rec.get("signal_id")
    raw_excerpt = silver_rec.get("raw_excerpt") or ""

    return {
        "doc_id": str(doc_id) if doc_id else None,
        "title": silver_rec.get("title"),
        "source": silver_rec.get("source", "unknown"),
        "url": None,
        "published_at": silver_rec.get("published_at"),
        "sentiment": None if rejected else silver_rec.get("sentiment_score"),
        "category": None if rejected else silver_rec.get("category"),
        "player_id": silver_rec.get("player_id"),
        "player_name": silver_rec.get("player_name"),
        "team": _display_team(
            silver_rec.get("player_id"), silver_rec.get("player_name"), None, roster
        ),
        "is_ruled_out": bool(events.get("is_ruled_out", False)),
        "is_inactive": bool(events.get("is_inactive", False)),
        "is_questionable": bool(events.get("is_questionable", False)),
        "is_suspended": bool(events.get("is_suspended", False)),
        "is_returning": bool(events.get("is_returning", False)),
        "body_snippet": raw_excerpt[:200] if raw_excerpt else None,
        "event_flags": _extract_event_flags(events),
        # claude_primary extraction (Plan 71) writes the summary inline on
        # the Silver record (sidecar enrichment is skipped for those
        # envelopes); legacy records get it from the sidecar merge instead.
        "summary": silver_rec.get("summary") or None,
        # Phase 72 EVT-02: subject attribution surface (defaults to "player").
        "subject_type": silver_rec.get("subject_type", "player"),
        "team_abbr": silver_rec.get("team_abbr"),
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_player_news(
    player_id: str,
    season: int,
    week: int,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Return recent news items for a specific player.

    Merges Bronze documents (titles, URLs) with Silver signals (sentiment)
    and filters to those referencing *player_id*.

    Args:
        player_id: Canonical player ID.
        season: NFL season year.
        week: NFL week number.
        limit: Maximum number of items to return.

    Returns:
        List of news item dicts ordered newest first.
    """
    # Load silver signals for enrichment
    silver_files = _find_silver_files(season, week)
    silver_records = _load_silver_records(silver_files) if silver_files else []
    silver_index = _build_silver_doc_index(silver_records)

    # Load bronze documents
    bronze_files = _find_bronze_files_for_season(season)
    bronze_records = _load_bronze_records(bronze_files)

    items: List[Dict[str, Any]] = []
    roster = _RosterLookup(season)

    # Build items from bronze, enriched with THIS player's own silver signal
    for bronze_rec in bronze_records:
        ext_id = str(bronze_rec.get("external_id") or bronze_rec.get("id") or "")
        silver_rec = _pick_signal(
            silver_index.get(ext_id, []), _doc_text(bronze_rec, None), player_id
        )
        item = _build_news_item_from_bronze(bronze_rec, silver_rec, roster, player_id)

        if item.get("player_id") == player_id:
            items.append(item)

    # Also add silver-only records that have no bronze match
    bronze_ids = {
        str(r.get("external_id") or r.get("id") or "") for r in bronze_records
    }
    for rec in silver_records:
        doc_id = str(rec.get("doc_id") or "")
        if doc_id not in bronze_ids and rec.get("player_id") == player_id:
            items.append(_build_news_item_from_silver(rec, roster))

    # Optional LLM-enrichment merge (Plan 61-06) — silently no-ops when
    # no sidecar files exist for this season/week.
    enriched_index = _load_enriched_summary_index(season, week)
    applied = _apply_enrichment(items, enriched_index)
    logger.info(
        "get_player_news: enrichment used=%s (%d items updated)",
        bool(enriched_index),
        applied,
    )

    # Sort newest first and paginate
    items.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    return items[:limit]


def _silver_status_support(season: int, week: int) -> Dict[str, set]:
    """Status flags each player's Silver signals still support this week.

    Applies ``_attributed_events`` (unresolved names and cross-attributed
    rule flags removed) to every Silver signal of the week, re-checking
    against the stored ``raw_excerpt``.

    Args:
        season: NFL season year.
        week: NFL week number.

    Returns:
        Dict of player_id -> set of supported status flags. A player with
        Silver signals but no supported status maps to an empty set; a
        player with no Silver signal is absent.
    """
    support: Dict[str, set] = {}
    files = _find_silver_files(season, week)
    for rec in _load_silver_records(files) if files else []:
        pid = rec.get("player_id")
        if not pid:
            continue
        events = _attributed_events(rec, _doc_text(None, rec))
        support.setdefault(str(pid), set()).update(
            f for f in _STATUS_FLAGS if events.get(f)
        )
    return support


def get_active_alerts(season: int, week: int) -> List[Dict[str, Any]]:
    """Return all active alerts for a season/week from Gold sentiment data.

    An alert is triggered when a player has any of: is_ruled_out, is_inactive,
    is_questionable, is_suspended, or a major sentiment shift
    (sentiment_multiplier < 0.85 or > 1.10).

    Falls back gracefully to empty list when Gold data is unavailable.

    Args:
        season: NFL season year.
        week: NFL week number.

    Returns:
        List of alert dicts ordered by severity (ruled_out first).
    """
    df = _load_gold_sentiment(season, week)
    if df.empty:
        return []

    # Gold OR-aggregates every signal's flags per player, so one wrongly
    # attributed article becomes a player-wide "Ruled Out". Re-check each
    # status against the week's Silver signals with the attribution rule.
    support = _silver_status_support(season, week)

    alerts: List[Dict[str, Any]] = []

    for _, row in df.iterrows():
        player_id = str(row.get("player_id", ""))
        player_name = str(row.get("player_name", ""))
        sentiment_mult = float(row.get("sentiment_multiplier", 1.0))
        latest_signal = row.get("latest_signal_at")
        doc_count = int(row.get("doc_count", 0))
        supported = support.get(player_id)

        def _has(flag: str) -> bool:
            # Players with no Silver signal this week keep the Gold value.
            return bool(row.get(flag)) and (supported is None or flag in supported)

        # Gold sets the multiplier to the ruled-out value whenever that flag
        # is on; once the flag is rejected the multiplier is an artifact of
        # another player's status, whatever alert survives.
        override_rejected = bool(
            row.get("is_ruled_out") or row.get("is_inactive")
        ) and not (_has("is_ruled_out") or _has("is_inactive"))
        shown_mult: Optional[float] = None if override_rejected else sentiment_mult

        # Determine alert type (highest severity first)
        alert_type: Optional[str] = None
        if _has("is_ruled_out"):
            alert_type = "ruled_out"
        elif _has("is_inactive"):
            alert_type = "inactive"
        elif _has("is_suspended"):
            alert_type = "suspended"
        elif _has("is_questionable"):
            alert_type = "questionable"
        elif override_rejected:
            alert_type = None  # no real sentiment shift to report
        elif sentiment_mult <= 0.85:
            alert_type = "major_negative"
        elif sentiment_mult >= 1.10:
            alert_type = "major_positive"

        if alert_type is None:
            continue

        alerts.append(
            {
                "player_id": player_id,
                "player_name": player_name,
                "team": str(row.get("team", "")) if "team" in row.index else None,
                "position": (
                    str(row.get("position", "")) if "position" in row.index else None
                ),
                "alert_type": alert_type,
                "sentiment_multiplier": shown_mult,
                "latest_signal_at": str(latest_signal) if latest_signal else None,
                "doc_count": doc_count,
            }
        )

    # Sort: ruled_out / inactive first, then by sentiment extremity
    _severity = {
        "ruled_out": 0,
        "inactive": 1,
        "suspended": 2,
        "major_negative": 3,
        "questionable": 4,
        "major_positive": 5,
    }
    alerts.sort(key=lambda a: _severity.get(a["alert_type"], 99))

    return alerts


def get_news_feed(
    season: int,
    week: Optional[int],
    source: Optional[str],
    team: Optional[str],
    player_id: Optional[str],
    limit: int = 50,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    """Return paginated news items from all sources for a season.

    Builds the feed primarily from Bronze documents (which carry titles and
    URLs) and enriches them with Silver signal data (sentiment scores, event
    flags). This gives the frontend rich, readable news items.

    When no Silver data is available, Bronze items are still returned with
    null sentiment values.

    Args:
        season: NFL season year.
        week: NFL week number (1-18). When None, returns news across all weeks.
        source: Optional source filter (e.g. ``"reddit"``, ``"rss_espn_news"``).
        team: Optional 3-letter team code filter.
        player_id: Optional player ID filter.
        limit: Maximum number of items to return (default 50).
        offset: Number of items to skip for pagination (default 0).

    Returns:
        List of news item dicts ordered newest first.
    """
    # Load silver signals for enrichment
    if week is not None:
        silver_files = _find_silver_files(season, week)
    else:
        silver_files = _find_silver_files_all_weeks(season)

    silver_records = _load_silver_records(silver_files) if silver_files else []
    silver_index = _build_silver_doc_index(silver_records)

    # Load bronze documents (always load full season for richest feed)
    bronze_files = _find_bronze_files_for_season(season)
    bronze_records = _load_bronze_records(bronze_files)

    items: List[Dict[str, Any]] = []
    roster = _RosterLookup(season)  # resolved once per request

    # Deduplicate bronze by external_id (multiple ingestion runs)
    seen_ids: set = set()

    for bronze_rec in bronze_records:
        ext_id = str(bronze_rec.get("external_id") or bronze_rec.get("id") or "")
        if ext_id in seen_ids:
            continue
        seen_ids.add(ext_id)

        # One item per article: built from the signal of the player it
        # names, so it never shows player A with player B's flag.
        silver_rec = _pick_signal(
            silver_index.get(ext_id, []), _doc_text(bronze_rec, None), player_id
        )
        item = _build_news_item_from_bronze(bronze_rec, silver_rec, roster, player_id)
        items.append(item)

    # Also add silver-only records that have no bronze match
    for doc_id, doc_signals in silver_index.items():
        if doc_id and doc_id not in seen_ids:
            seen_ids.add(doc_id)
            rec = _pick_signal(doc_signals, _doc_text(None, doc_signals[0]), player_id)
            if rec is not None:  # None = only unresolved names: nothing to show
                items.append(_build_news_item_from_silver(rec, roster))

    # Optional LLM-enrichment merge (Plan 61-06). We look in every
    # week subdirectory if week was not specified so sidecars can
    # surface across the season-wide feed.
    enriched_index: Dict[str, Dict[str, Any]] = {}
    if week is not None:
        enriched_index = _load_enriched_summary_index(season, week)
    else:
        # Merge across every week folder that happens to exist.
        season_root = _SILVER_ENRICHED_DIR / f"season={season}"
        if season_root.exists():
            for week_dir in season_root.iterdir():
                if week_dir.is_dir() and week_dir.name.startswith("week="):
                    try:
                        wk = int(week_dir.name.split("=", 1)[1])
                    except ValueError:
                        continue
                    for k, v in _load_enriched_summary_index(season, wk).items():
                        enriched_index.setdefault(k, v)
    applied = _apply_enrichment(items, enriched_index)
    logger.info(
        "get_news_feed: enrichment used=%s (%d items updated)",
        bool(enriched_index),
        applied,
    )

    # Apply filters
    if source:
        items = [r for r in items if source in (r.get("source") or "")]
    if team:
        items = [r for r in items if r.get("team", "") == team]
    if player_id:
        items = [
            r
            for r in items
            if r.get("player_id") == player_id
            or player_id in (r.get("player_name") or "")
        ]

    # Sort newest first
    items.sort(key=lambda r: r.get("published_at") or "", reverse=True)

    # Paginate
    return items[offset : offset + limit]


def get_team_sentiment(season: int, week: int) -> List[Dict[str, Any]]:
    """Return aggregated sentiment summary for all teams in a season/week.

    When the Gold data lacks a ``team`` column, this function falls back to
    building team sentiment from Silver signal records, grouping by player
    team hints derived from bronze data.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        List of team sentiment dicts, one per team, ordered by team abbreviation.
    """
    df = _load_gold_sentiment(season, week)

    # Try Gold data first if it has a team column
    if not df.empty and "team" in df.columns:
        return _team_sentiment_from_gold(df, season, week)

    # Fall back: build team sentiment from Silver signals + Bronze team hints
    return _team_sentiment_from_signals(season, week)


def _team_sentiment_from_gold(
    df: pd.DataFrame, season: int, week: int
) -> List[Dict[str, Any]]:
    """Build team sentiment from Gold data with team column."""
    sentiment_col = (
        "sentiment_score_avg" if "sentiment_score_avg" in df.columns else None
    )
    mult_col = "sentiment_multiplier" if "sentiment_multiplier" in df.columns else None

    results: List[Dict[str, Any]] = []
    for team_name, group in df.groupby("team"):
        avg_score = (
            float(group[sentiment_col].dropna().mean())
            if sentiment_col and not group[sentiment_col].dropna().empty
            else 0.0
        )
        avg_mult = (
            float(group[mult_col].dropna().mean())
            if mult_col and not group[mult_col].dropna().empty
            else 1.0
        )
        signal_count = (
            int(group["doc_count"].sum())
            if "doc_count" in group.columns
            else len(group)
        )

        if avg_score > 0.1:
            label = "positive"
        elif avg_score < -0.1:
            label = "negative"
        else:
            label = "neutral"

        results.append(
            {
                "team": str(team_name),
                "season": season,
                "week": week,
                "sentiment_score": round(avg_score, 4),
                "sentiment_label": label,
                "signal_count": signal_count,
                "sentiment_multiplier": round(avg_mult, 4),
            }
        )

    results.sort(key=lambda r: r["team"])
    return results


def _team_sentiment_from_signals(season: int, week: int) -> List[Dict[str, Any]]:
    """Build team sentiment from Silver signals + Bronze team hints.

    Falls back to this when Gold data lacks a team column. Collects team
    info from bronze Sleeper items (which have team fields) and groups
    sentiment scores from silver signals by team.

    Args:
        season: NFL season year.
        week: NFL week number.

    Returns:
        List of team sentiment dicts.
    """
    # Load bronze to get team mapping (Sleeper items have team field)
    bronze_files = _find_bronze_files_for_season(season)
    bronze_records = _load_bronze_records(bronze_files)

    # Build player_name -> team mapping from bronze
    name_to_team: Dict[str, str] = {}
    for rec in bronze_records:
        name = rec.get("player_name")
        team = rec.get("team") or rec.get("team_hint")
        if name and team:
            name_to_team[name] = team

    # Load silver signals
    silver_files = _find_silver_files(season, week)
    if not silver_files:
        silver_files = _find_silver_files_all_weeks(season)
    silver_records = _load_silver_records(silver_files)

    # Group signals by team
    team_scores: Dict[str, List[float]] = {}
    team_counts: Dict[str, int] = {}

    for rec in silver_records:
        player_name = rec.get("player_name", "")
        team = name_to_team.get(player_name)
        if not team:
            continue

        score = rec.get("sentiment_score")
        if score is not None:
            team_scores.setdefault(team, []).append(float(score))
        team_counts[team] = team_counts.get(team, 0) + 1

    results: List[Dict[str, Any]] = []
    for team in sorted(set(list(team_scores.keys()) + list(team_counts.keys()))):
        scores = team_scores.get(team, [])
        avg_score = sum(scores) / len(scores) if scores else 0.0
        signal_count = team_counts.get(team, 0)

        # Derive multiplier from average score
        if avg_score > 0.1:
            label = "positive"
            mult = 1.0 + min(avg_score * 0.15, 0.15)
        elif avg_score < -0.1:
            label = "negative"
            mult = 1.0 + max(avg_score * 0.15, -0.30)
        else:
            label = "neutral"
            mult = 1.0

        results.append(
            {
                "team": team,
                "season": season,
                "week": week,
                "sentiment_score": round(avg_score, 4),
                "sentiment_label": label,
                "signal_count": signal_count,
                "sentiment_multiplier": round(mult, 4),
            }
        )

    return results


def get_player_sentiment(
    player_id: str,
    season: int,
    week: int,
) -> Optional[Dict[str, Any]]:
    """Return aggregated Gold sentiment for a single player-week.

    Args:
        player_id: Canonical player ID.
        season: NFL season year.
        week: NFL week number.

    Returns:
        Dict of aggregated features, or None if no data found for this player.
    """
    df = _load_gold_sentiment(season, week)
    if df.empty:
        return None

    mask = df["player_id"].astype(str) == player_id
    matching = df[mask]

    if matching.empty:
        return None

    row = matching.iloc[0]

    def _safe_float(val: Any) -> Optional[float]:
        if val is None:
            return None
        try:
            f = float(val)
            return None if f != f else f  # NaN guard
        except (TypeError, ValueError):
            return None

    def _safe_int(val: Any) -> int:
        try:
            return int(float(val))
        except (TypeError, ValueError):
            return 0

    staleness = row.get("signal_staleness_hours")

    return {
        "player_id": player_id,
        "player_name": str(row.get("player_name", "")),
        "season": season,
        "week": week,
        "sentiment_multiplier": float(row.get("sentiment_multiplier", 1.0)),
        "sentiment_score_avg": _safe_float(row.get("sentiment_score_avg")),
        "doc_count": _safe_int(row.get("doc_count", 0)),
        "is_ruled_out": bool(row.get("is_ruled_out", False)),
        "is_inactive": bool(row.get("is_inactive", False)),
        "is_questionable": bool(row.get("is_questionable", False)),
        "is_suspended": bool(row.get("is_suspended", False)),
        "is_returning": bool(row.get("is_returning", False)),
        "latest_signal_at": (
            str(row.get("latest_signal_at")) if row.get("latest_signal_at") else None
        ),
        "signal_staleness_hours": _safe_float(staleness),
    }


def get_sentiment_summary(season: int, week: int) -> Dict[str, Any]:
    """Return a summary of sentiment data for dashboard display.

    Carries two sets of keys so both the existing news-feed page and the
    AI advisor ``getSentimentSummary`` tool stay happy:

    * Legacy (news-feed.tsx): ``total_docs``, ``total_players``,
      ``top_positive``, ``top_negative``, ``sentiment_distribution``.
    * Advisor (chat/route.ts): ``total_articles``, ``bullish_players``,
      ``bearish_players``, ``average_sentiment``, and ``sources`` as an
      array of ``{source, count}`` objects.

    Both views reflect the same underlying Gold Parquet slice.

    Args:
        season: NFL season year.
        week: NFL week number.

    Returns:
        Dict with the union of legacy + advisor summary fields.
    """
    df = _load_gold_sentiment(season, week)

    summary: Dict[str, Any] = {
        "season": season,
        "week": week,
        # Legacy (kept for news-feed.tsx)
        "total_players": 0,
        "total_docs": 0,
        "top_positive": [],
        "top_negative": [],
        "sentiment_distribution": {"positive": 0, "neutral": 0, "negative": 0},
        # Advisor contract (chat/route.ts)
        "total_articles": 0,
        "sources": [],
        "bullish_players": [],
        "bearish_players": [],
        "average_sentiment": 0.0,
    }

    if df.empty:
        return summary

    total_docs = int(df["doc_count"].sum()) if "doc_count" in df.columns else 0
    summary["total_players"] = len(df)
    summary["total_docs"] = total_docs
    # Advisor alias — articles == documents for the purposes of the chat tool
    summary["total_articles"] = total_docs

    # Source breakdown -- emitted as an array of {source, count} objects so
    # the advisor contract sees a list. news-feed.tsx does not read .sources,
    # so reshaping here is safe.
    sources: List[Dict[str, Any]] = []
    for col in [
        "rss_doc_count",
        "sleeper_doc_count",
        "official_report_count",
        "twitter_doc_count",
    ]:
        if col in df.columns:
            name = col.replace("_doc_count", "").replace("_count", "")
            count = int(df[col].sum())
            if count > 0 or col == "rss_doc_count":
                sources.append({"source": name, "count": count})
    summary["sources"] = sources

    # Sentiment distribution + average
    if "sentiment_score_avg" in df.columns:
        scores = df["sentiment_score_avg"].dropna()
        summary["sentiment_distribution"]["positive"] = int((scores > 0.1).sum())
        summary["sentiment_distribution"]["neutral"] = int(
            ((scores >= -0.1) & (scores <= 0.1)).sum()
        )
        summary["sentiment_distribution"]["negative"] = int((scores < -0.1).sum())
        if not scores.empty:
            summary["average_sentiment"] = round(float(scores.mean()), 4)

    # Top positive and negative players
    if "sentiment_multiplier" in df.columns and "player_name" in df.columns:
        sorted_df = df.sort_values("sentiment_multiplier", ascending=False)
        for _, row in sorted_df.head(5).iterrows():
            mult = float(row.get("sentiment_multiplier", 1.0))
            if mult > 1.0:
                summary["top_positive"].append(
                    {
                        "player_id": str(row.get("player_id", "")),
                        "player_name": str(row.get("player_name", "")),
                        "sentiment_multiplier": mult,
                        "doc_count": int(row.get("doc_count", 0)),
                    }
                )

        sorted_df_neg = df.sort_values("sentiment_multiplier", ascending=True)
        for _, row in sorted_df_neg.head(5).iterrows():
            mult = float(row.get("sentiment_multiplier", 1.0))
            if mult < 1.0:
                summary["top_negative"].append(
                    {
                        "player_id": str(row.get("player_id", "")),
                        "player_name": str(row.get("player_name", "")),
                        "sentiment_multiplier": mult,
                        "doc_count": int(row.get("doc_count", 0)),
                    }
                )

    # Advisor bullish/bearish lists — sorted by sentiment_score (not multiplier)
    # and use the simpler {player_name, team, sentiment_score} shape the
    # chat tool expects.
    if "sentiment_score_avg" in df.columns and "player_name" in df.columns:
        score_df = df.dropna(subset=["sentiment_score_avg"]).copy()
        if not score_df.empty:
            team_col = "team" if "team" in score_df.columns else None

            bullish_sorted = score_df.sort_values(
                "sentiment_score_avg", ascending=False
            ).head(5)
            for _, row in bullish_sorted.iterrows():
                score = float(row["sentiment_score_avg"])
                if score <= 0:
                    continue
                summary["bullish_players"].append(
                    {
                        "player_name": str(row.get("player_name", "")),
                        "team": (
                            str(row.get(team_col, ""))
                            if team_col and pd.notna(row.get(team_col))
                            else ""
                        ),
                        "sentiment_score": round(score, 4),
                    }
                )

            bearish_sorted = score_df.sort_values(
                "sentiment_score_avg", ascending=True
            ).head(5)
            for _, row in bearish_sorted.iterrows():
                score = float(row["sentiment_score_avg"])
                if score >= 0:
                    continue
                summary["bearish_players"].append(
                    {
                        "player_name": str(row.get("player_name", "")),
                        "team": (
                            str(row.get(team_col, ""))
                            if team_col and pd.notna(row.get(team_col))
                            else ""
                        ),
                        "sentiment_score": round(score, 4),
                    }
                )

    return summary


# ---------------------------------------------------------------------------
# Plan 61-05: Team event density + player event badges
# ---------------------------------------------------------------------------


def _build_ext_id_to_team(
    bronze_records: List[Dict[str, Any]],
) -> Dict[str, str]:
    """Map each Bronze ``external_id`` to its team hint (if any).

    Used to assign Silver signal records (which don't carry a team column)
    to a team via their originating Bronze document.
    """
    mapping: Dict[str, str] = {}
    for rec in bronze_records:
        ext_id = rec.get("external_id") or rec.get("id")
        if not ext_id:
            continue
        team = rec.get("team") or rec.get("team_hint")
        if team:
            mapping[str(ext_id)] = str(team).upper()
    return mapping


def _build_player_id_to_team(
    bronze_records: List[Dict[str, Any]],
) -> Dict[str, str]:
    """Map each resolved ``player_id`` to the last-seen team hint.

    Falls back to this when a Silver record has no corresponding Bronze
    doc (rare; most ingestors emit both).
    """
    mapping: Dict[str, str] = {}
    for rec in bronze_records:
        team = rec.get("team") or rec.get("team_hint")
        if not team:
            continue
        for pid in rec.get("resolved_player_ids") or []:
            if pid:
                mapping[str(pid)] = str(team).upper()
        other_pid = rec.get("resolved_player_id")
        if other_pid:
            mapping[str(other_pid)] = str(team).upper()
    return mapping


def _format_top_events(flag_counter: Counter) -> List[str]:
    """Format the 3 most frequent event flags as ``"3x Questionable"`` strings."""
    out: List[str] = []
    for flag, count in flag_counter.most_common(3):
        label = EVENT_LABELS.get(flag, flag)
        out.append(f"{count}x {label}")
    return out


def get_team_event_density(season: int, week: int) -> List[Dict[str, Any]]:
    """Return one ``TeamEvents`` row per NFL team for *season*/*week*.

    Aggregates structured event flags from Silver signal records, joining
    on Bronze documents for the team hint. Missing teams are zero-filled so
    the response is always exactly 32 rows.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        List of 32 dicts matching the :class:`TeamEvents` schema, ordered by
        team abbreviation. Safe to return when no data exists — every row
        will be zero-filled with ``sentiment_label == "neutral"``.
    """
    # Bronze for team hints
    bronze_records = _load_bronze_records(_find_bronze_files_for_season(season))
    ext_to_team = _build_ext_id_to_team(bronze_records)
    pid_to_team = _build_player_id_to_team(bronze_records)

    # Silver for event flags
    silver_records = _load_silver_records(_find_silver_files(season, week))

    # Offseason fallback: articles straddle season partition dirs (e.g. July
    # 2026 stories may still be filed under season=2025 week=18 while the
    # frontend asks for season=2026 week=01), which starves the strictly
    # week-bucketed view. When the requested bucket is nearly empty, fall
    # back to the trailing 30-day window across ALL buckets — the same
    # cross-bucket strategy get_top_stories uses. In-season, the requested
    # bucket is rich and this never fires.
    _FALLBACK_MIN_RECORDS = 10
    if len(silver_records) < _FALLBACK_MIN_RECORDS:
        windowed = _load_recent_signal_records(WINDOW_DAYS["month"])
        if len(windowed) > len(silver_records):
            silver_records = windowed
            # Bronze team hints for the requested season may not cover the
            # straddled records — merge the roster-parquet player→team map
            # as an attribution backstop.
            for pid, team in _player_id_team_map().items():
                pid_to_team.setdefault(pid, team)

    # team -> {"neg": int, "pos": int, "neu": int, "total": int, "flags": Counter}
    by_team: Dict[str, Dict[str, Any]] = {}

    for rec in silver_records:
        events = rec.get("events") or {}
        if not isinstance(events, dict):
            continue

        doc_id = str(rec.get("doc_id") or "")
        player_id = str(rec.get("player_id") or "")
        # Phase 72 subject attribution (team_abbr on the record itself) is the
        # most direct hint — coach/team stories carry it with no player_id.
        rec_team = str(rec.get("team_abbr") or "").upper() or None
        team = rec_team or ext_to_team.get(doc_id) or pid_to_team.get(player_id)
        if not team or team not in NFL_TEAM_ABBRS:
            continue

        entry = by_team.setdefault(
            team,
            {
                "neg": 0,
                "pos": 0,
                "neu": 0,
                "total": 0,
                "flags": Counter(),
            },
        )
        entry["total"] += 1
        for flag, val in events.items():
            if not bool(val):
                continue
            bucket = _bucket_for_flag(flag)
            if bucket == "negative":
                entry["neg"] += 1
            elif bucket == "positive":
                entry["pos"] += 1
            elif bucket == "neutral":
                entry["neu"] += 1
            entry["flags"][flag] += 1

    results: List[Dict[str, Any]] = []
    for team in NFL_TEAM_ABBRS:
        entry = by_team.get(team)
        if entry is None:
            results.append(
                {
                    "team": team,
                    "negative_event_count": 0,
                    "positive_event_count": 0,
                    "neutral_event_count": 0,
                    "total_articles": 0,
                    "sentiment_label": "neutral",
                    "top_events": [],
                }
            )
            continue

        label = _classify_sentiment(entry["neg"], entry["pos"], entry["neu"])
        results.append(
            {
                "team": team,
                "negative_event_count": entry["neg"],
                "positive_event_count": entry["pos"],
                "neutral_event_count": entry["neu"],
                "total_articles": entry["total"],
                "sentiment_label": label,
                "top_events": _format_top_events(entry["flags"]),
            }
        )

    return results


def get_player_event_badges(player_id: str, season: int, week: int) -> Dict[str, Any]:
    """Return deduplicated event badges for a single player-week.

    Aggregates every True event flag across the player's Silver signal
    records, sorts by occurrence count descending, and assigns a discrete
    ``overall_label`` using the same bucket rules as
    :func:`get_team_event_density`.

    Args:
        player_id: Canonical player ID.
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        Dict matching the :class:`PlayerEventBadges` schema. Zero-filled and
        safe to return when no data exists for the player.
    """
    silver_files = _find_silver_files(season, week)
    silver_records = _load_silver_records(silver_files)

    player_records = [
        r
        for r in silver_records
        if str(r.get("player_id") or "") == player_id
        and not _status_rejected(r, _doc_text(None, r))
    ]

    flag_counter: Counter = Counter()
    negative = positive = neutral = 0

    for rec in player_records:
        if not isinstance(rec.get("events") or {}, dict):
            continue
        events = _attributed_events(rec, _doc_text(None, rec))
        for flag, val in events.items():
            if not bool(val):
                continue
            flag_counter[flag] += 1
            bucket = _bucket_for_flag(flag)
            if bucket == "negative":
                negative += 1
            elif bucket == "positive":
                positive += 1
            elif bucket == "neutral":
                neutral += 1

    # Build badge list: dedup (Counter does this) and sort by count desc.
    badges = [
        EVENT_LABELS[flag]
        for flag, _ in flag_counter.most_common()
        if flag in EVENT_LABELS
    ]

    # Most recent article (if we can find a matching bronze doc)
    most_recent: Optional[Dict[str, Any]] = None
    if player_records:
        # Sort by published_at desc
        by_date = sorted(
            player_records,
            key=lambda r: r.get("published_at") or "",
            reverse=True,
        )
        silver_rec = by_date[0]

        bronze_records = _load_bronze_records(_find_bronze_files_for_season(season))
        bronze_index = _build_bronze_index(bronze_records)
        doc_id = str(silver_rec.get("doc_id") or "")
        bronze_rec = bronze_index.get(doc_id)
        if bronze_rec is not None:
            most_recent = _build_news_item_from_bronze(bronze_rec, silver_rec)
        else:
            most_recent = _build_news_item_from_silver(silver_rec)

    return {
        "player_id": player_id,
        "badges": badges,
        "overall_label": _classify_sentiment(negative, positive, neutral),
        "article_count": len(player_records),
        "most_recent_article": most_recent,
    }


# ---------------------------------------------------------------------------
# Trailing-window sentiment pulse (day / week / month) — season-kickoff view
# ---------------------------------------------------------------------------

WINDOW_DAYS = {"day": 1, "week": 7, "month": 30}

# Event flags that make a story important regardless of sentiment magnitude.
_EVENT_STORY_WEIGHTS = {
    "is_ruled_out": 0.5,
    "is_suspended": 0.5,
    "is_traded": 0.45,
    "is_released": 0.45,
    "is_signed": 0.4,
    "is_activated": 0.3,
    "is_returning": 0.3,
    "is_questionable": 0.25,
    "is_usage_boost": 0.2,
    "is_usage_drop": 0.2,
}


def _parse_published_at(value: Any) -> Optional["datetime"]:
    """Parse an ISO published_at string to an aware UTC datetime, or None."""
    from datetime import datetime, timezone

    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _load_recent_signal_records(days: int) -> List[Dict[str, Any]]:
    """All Silver signal records (across every season dir) published within
    the trailing *days* window.

    Offseason stories straddle season partition dirs (June articles live
    under season=2025 week=18, July+ under season=2026 week=01), so window
    queries must scan every season and filter on ``published_at``.
    """
    from datetime import datetime, timedelta, timezone

    if not _SILVER_SIGNALS_DIR.exists():
        return []
    files: List[Path] = []
    for season_dir in _SILVER_SIGNALS_DIR.iterdir():
        if season_dir.is_dir() and season_dir.name.startswith("season="):
            try:
                season = int(season_dir.name.split("=", 1)[1])
            except ValueError:
                continue
            files.extend(_find_silver_files_all_weeks(season))

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    recent: List[Dict[str, Any]] = []
    for rec in _load_silver_records(files):
        published = _parse_published_at(rec.get("published_at"))
        if published is not None and published >= cutoff:
            rec["_published_dt"] = published
            recent.append(rec)
    return recent


def _player_id_team_map() -> Dict[str, str]:
    """player_id → team from the latest Bronze roster parquet (any season).

    Cached per (file, mtime) so daily roster refreshes are picked up
    without a server restart.
    """
    import glob as _glob

    roster_root = _BRONZE_SENTIMENT_DIR.parent / "players" / "rosters"
    matches = sorted(_glob.glob(str(roster_root / "season=*" / "rosters_*.parquet")))
    if not matches:
        return {}
    path = Path(matches[-1])
    return _player_id_team_map_cached(str(path), path.stat().st_mtime)


@lru_cache(maxsize=2)
def _player_id_team_map_cached(path_str: str, _mtime: float) -> Dict[str, str]:
    try:
        df = pd.read_parquet(path_str, columns=["player_id", "team"])
    except Exception as exc:  # pragma: no cover — corrupted parquet
        logger.warning("Could not read roster parquet for team map: %s", exc)
        return {}
    df = df.dropna().drop_duplicates(subset=["player_id"], keep="last")
    return dict(zip(df["player_id"].astype(str), df["team"].astype(str)))


def _story_score(rec: Dict[str, Any], now: "datetime") -> float:
    """Importance score: sentiment magnitude × confidence + event weight,
    decayed by age so today's stories outrank last week's."""
    sentiment = abs(float(rec.get("sentiment_score") or 0.0))
    confidence = float(rec.get("sentiment_confidence") or 0.5)
    events = _attributed_events(rec, _doc_text(None, rec))
    event_weight = max(
        (_EVENT_STORY_WEIGHTS[k] for k in _EVENT_STORY_WEIGHTS if events.get(k)),
        default=0.0,
    )
    base = sentiment * confidence + event_weight
    age_days = max(0.0, (now - rec["_published_dt"]).total_seconds() / 86400.0)
    return base * (0.97**age_days) + 0.001 * (0.97**age_days)


def get_top_stories(window: str = "week", limit: int = 12) -> Dict[str, Any]:
    """Top stories in the trailing day/week/month, ranked by importance.

    Importance = |sentiment| × confidence + event-flag weight, with a mild
    recency decay. One entry per document (highest-scoring signal wins).
    """
    from datetime import datetime, timezone

    days = WINDOW_DAYS.get(window, 7)
    records = _load_recent_signal_records(days)
    now = datetime.now(timezone.utc)

    best_per_doc: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    for rec in records:
        doc_id = str(rec.get("doc_id") or rec.get("signal_id") or "")
        if not doc_id:
            continue
        if rec.get("player_name") and not rec.get("player_id"):
            continue  # unresolved name ("Lions' Jahmyr"): not a player story
        if _status_rejected(rec, _doc_text(None, rec)):
            continue  # its score came from another player's status
        score = _story_score(rec, now)
        existing = best_per_doc.get(doc_id)
        if existing is None or score > existing[0]:
            best_per_doc[doc_id] = (score, rec)

    ranked = sorted(best_per_doc.values(), key=lambda t: t[0], reverse=True)[:limit]
    roster = _RosterLookup(None)

    stories: List[Dict[str, Any]] = []
    for score, rec in ranked:
        item = _build_news_item_from_silver(rec, roster)
        # Silver records carry no title/url — derive both.
        excerpt = (rec.get("raw_excerpt") or "").strip()
        if not item.get("title") and excerpt:
            item["title"] = excerpt.splitlines()[0][:140]
        doc_id = str(rec.get("doc_id") or "")
        if doc_id.startswith("http"):
            item["url"] = doc_id
        item["story_score"] = round(score, 3)
        stories.append(item)

    # Other RSS docs have a UUID doc_id; their URL lives in the Bronze doc.
    unlinked = [
        (item, rec) for item, (_, rec) in zip(stories, ranked) if not item.get("url")
    ]
    if unlinked:
        urls = _resolve_bronze_urls([rec for _, rec in unlinked])
        for item, rec in unlinked:
            item["url"] = urls.get(str(rec.get("doc_id")))

    # LLM-enrichment merge (Plan 61-06). The window spans season/week
    # boundaries, so use the all-directories index — a per-week lookup
    # misses offseason docs enriched under the prior season's last week.
    applied = _apply_enrichment(stories, _load_enriched_summary_index_all())
    logger.info("get_top_stories: enrichment applied to %d stories", applied)

    return {
        "window": window,
        "as_of": now.isoformat(),
        "story_count": len(stories),
        "stories": stories,
    }


def get_most_added(limit: int = 25) -> Dict[str, Any]:
    """Sleeper's most-added players from the newest readable Bronze snapshot.

    Snapshots are ordered by the timestamp in the filename: file modification
    times are meaningless in a freshly cloned deployment.
    """
    paths = sorted(
        _BRONZE_SENTIMENT_DIR.glob("sleeper/season=*/sleeper_news_*.json"),
        key=lambda p: p.name,
        reverse=True,
    )
    result: Dict[str, Any] = {
        "source": "sleeper",
        "lookback_hours": 24,
        "fetched_at": None,
        "players": [],
    }
    for path in paths:
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            players = [
                {
                    "player_id": item.get("resolved_player_id"),
                    "player_name": item["player_name"],
                    "team": item.get("team"),
                    "position": item.get("position"),
                    "adds": int(item["trending_count"]),
                }
                for item in envelope["items"]
                if item.get("player_name") and int(item.get("trending_count") or 0) > 0
            ]
            fetched_at = envelope["fetched_at"]
            # The page shows this as the data's age, so it must be a time.
            datetime.fromisoformat(fetched_at)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Skipping unreadable Sleeper snapshot %s: %s", path, exc)
            continue
        players.sort(key=lambda p: p["adds"], reverse=True)
        result.update(fetched_at=fetched_at, players=players[:limit])
        break
    return result


def get_sentiment_rankings(window: str = "week", limit: int = 10) -> Dict[str, Any]:
    """Per-player aggregated sentiment over the trailing window.

    Returns ``risers`` (most positive average sentiment) and ``fallers``
    (most negative), each with document counts and the latest headline so
    the UI can explain WHY a player ranks.
    """
    from datetime import datetime, timezone

    days = WINDOW_DAYS.get(window, 7)
    records = _load_recent_signal_records(days)
    now = datetime.now(timezone.utc)
    roster = _RosterLookup(None)

    by_player: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        name = rec.get("player_name")
        # Require a resolved player_id: keeps rule-extractor entity noise
        # ("The Lions", "Defensive Player", coaches) out of PLAYER rankings.
        if not name or not rec.get("player_id"):
            continue
        text = _doc_text(None, rec)
        if _status_rejected(rec, text):
            # Its score came from another player's status ("Ewers will
            # start after Lawrence was ruled out"): not Ewers' sentiment.
            continue
        key = str(rec.get("player_id"))
        agg = by_player.setdefault(
            key,
            {
                "player_id": rec.get("player_id"),
                "player_name": name,
                "team": roster.team(str(rec.get("player_id")), None),
                "doc_count": 0,
                "_weighted_sum": 0.0,
                "_weight": 0.0,
                "_latest_dt": None,
                "latest_headline": None,
                "event_flags": [],
            },
        )
        confidence = float(rec.get("sentiment_confidence") or 0.5)
        agg["doc_count"] += 1
        agg["_weighted_sum"] += float(rec.get("sentiment_score") or 0.0) * confidence
        agg["_weight"] += confidence
        for flag in _extract_event_flags(_attributed_events(rec, text)):
            if flag not in agg["event_flags"]:
                agg["event_flags"].append(flag)
        published = rec["_published_dt"]
        if agg["_latest_dt"] is None or published > agg["_latest_dt"]:
            agg["_latest_dt"] = published
            excerpt = (rec.get("raw_excerpt") or "").strip()
            agg["latest_headline"] = excerpt.splitlines()[0][:140] if excerpt else None

    entries: List[Dict[str, Any]] = []
    for agg in by_player.values():
        weight = agg.pop("_weight")
        weighted_sum = agg.pop("_weighted_sum")
        latest_dt = agg.pop("_latest_dt")
        avg = weighted_sum / weight if weight else 0.0
        agg["avg_sentiment"] = round(avg, 3)
        agg["label"] = (
            "bullish" if avg >= 0.1 else "bearish" if avg <= -0.1 else "neutral"
        )
        agg["latest_published_at"] = latest_dt.isoformat() if latest_dt else None
        entries.append(agg)

    risers = sorted(
        (e for e in entries if e["avg_sentiment"] > 0),
        key=lambda e: (e["avg_sentiment"], e["doc_count"]),
        reverse=True,
    )[:limit]
    fallers = sorted(
        (e for e in entries if e["avg_sentiment"] < 0),
        key=lambda e: (e["avg_sentiment"], -e["doc_count"]),
    )[:limit]

    return {
        "window": window,
        "as_of": now.isoformat(),
        "player_count": len(entries),
        "risers": risers,
        "fallers": fallers,
    }
