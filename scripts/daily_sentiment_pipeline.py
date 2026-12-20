#!/usr/bin/env python3
"""
Daily Sentiment Pipeline -- ingest, extract, aggregate.

Orchestrates the full sentiment pipeline (5 sources + 4 processing steps):
1. Ingest from RSS feeds (5 feeds)
2. Ingest from Reddit (r/fantasyfootball, r/nfl, r/DynastyFF)
3. Ingest from Sleeper (trending players)
4. Ingest from RotoWire RSS (NEW in 61-04)
5. Ingest from Pro Football Talk RSS (NEW in 61-04)
6. Extract signals (rule-based ALWAYS runs per D-06; Claude is optional)
6.5. LLM Enrichment (OPTIONAL per D-04; only when ENABLE_LLM_ENRICHMENT=true
     AND CLAUDE_CODE_OAUTH_TOKEN (+ claude CLI) or ANTHROPIC_API_KEY is
     set; writes signals_enriched sidecar files)
7. Aggregate player-level sentiment
8. Aggregate team-level sentiment

The pipeline is idempotent: re-running on the same day skips
already-processed documents (via processed_ids.json tracking).

Per Phase 61 D-06: individual source failures log a warning but do not
abort the pipeline.  The pipeline returns exit code 0 as long as at
least one step succeeded.  The rule-based extractor runs regardless of
``ANTHROPIC_API_KEY`` presence.

Usage
-----
  python scripts/daily_sentiment_pipeline.py --season 2026 --week 1
  python scripts/daily_sentiment_pipeline.py --season 2026 --week 1 --dry-run
  python scripts/daily_sentiment_pipeline.py --season 2026 --week 1 --skip-reddit
  python scripts/daily_sentiment_pipeline.py --skip-rotowire --skip-pft
  python scripts/daily_sentiment_pipeline.py --dry-run --verbose
  ENABLE_LLM_ENRICHMENT=true python scripts/daily_sentiment_pipeline.py  # opt-in enrichment
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

# ---------------------------------------------------------------------------
# Bootstrap: add project root to sys.path so `src.*` imports work.
# ---------------------------------------------------------------------------
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s -- %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("daily_sentiment_pipeline")


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class StepResult:
    """Outcome of a single pipeline step.

    Attributes:
        name: Human-readable step name.
        success: Whether the step completed without error.
        detail: Summary string (e.g. "5 feeds, 42 items").
        elapsed_sec: Wall-clock seconds for the step.
        error: Error message if ``success`` is False.
    """

    name: str
    success: bool = True
    detail: str = ""
    elapsed_sec: float = 0.0
    error: str = ""


@dataclass
class PipelineResult:
    """Aggregate outcome of the full pipeline run.

    Attributes:
        steps: List of individual step results.
        dry_run: Whether this was a dry-run (no files written).
    """

    steps: List[StepResult] = field(default_factory=list)
    dry_run: bool = False

    @property
    def all_success(self) -> bool:
        """True if every step succeeded."""
        return all(s.success for s in self.steps)

    @property
    def any_success(self) -> bool:
        """True if at least one step succeeded."""
        return any(s.success for s in self.steps)


# ---------------------------------------------------------------------------
# NFL week auto-detection
# ---------------------------------------------------------------------------


def detect_nfl_week(today: Optional[datetime.date] = None) -> tuple:
    """Auto-detect the NFL (season, week) this run should write to.

    Delegates to ``scripts.resolve_pipeline_week.resolve_target_week`` so the
    sentiment partitions line up with the projection partitions the weekly
    pipeline publishes: the *upcoming* regular-season week per the committed
    schedule parquet.  The old 7-day calendar rule rolled over on Thursday, so
    Tuesday-Wednesday runs (2026-09-15: ``week=01``) landed one week behind the
    ``week=02`` projections that ``news_service`` and the waiver tooling join on.

    Args:
        today: Override today's date (for testing only).

    Returns:
        Tuple of (season_year, week_number).
    """
    from scripts import resolve_pipeline_week as rpw

    # Read SCHEDULES_ROOT at call time (not as a bound default) so tests can
    # point it at a temp schedule parquet.
    season, week, source = rpw.resolve_target_week(
        today or datetime.date.today(), root=rpw.SCHEDULES_ROOT
    )
    if source == "calendar":
        msg = "no schedule parquet found -- fell back to the calendar rule"
        logger.warning(msg)
        print(f"::warning::{msg}")  # GitHub Actions annotation, like the resolver CLI
    return season, week


# ---------------------------------------------------------------------------
# Pipeline steps
# ---------------------------------------------------------------------------


def _run_rss_ingestion(season: int, dry_run: bool, verbose: bool) -> StepResult:
    """Ingest articles from RSS feeds.

    Args:
        season: NFL season year.
        dry_run: If True, fetches but does not write files.
        verbose: If True, enables debug logging in the sub-script.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="RSS Ingestion")
    t0 = time.monotonic()
    try:
        from scripts.ingest_sentiment_rss import main as rss_main

        argv = ["--season", str(season)]
        if dry_run:
            argv.append("--dry-run")
        if verbose:
            argv.append("--verbose")
        rc = rss_main(argv)
        step.success = rc == 0
        step.detail = "completed" if rc == 0 else f"exit code {rc}"
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.error("RSS ingestion failed: %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


#: Reddit withdrew unauthenticated JSON access: r/fantasyfootball, r/nfl and
#: r/DynastyFF all answer 403 Blocked. The last capture was in 2025 (11 files,
#: none since), while the ingester logged six errors and returned 0 every day,
#: so the cron stayed green over a source that no longer exists. Three futile
#: requests a day also train a reader to skim error lines, which is how the
#: three dead RSS feeds survived months.
#:
#: Disabled rather than left erroring. To revive it, route through the Arctic
#: Shift archive (no login, no key) instead of reddit.com, and flip this flag.
REDDIT_AVAILABLE = False


def _run_reddit_ingestion(season: int, dry_run: bool, verbose: bool) -> StepResult:
    """Ingest posts from Reddit, or report that the source is gone.

    Args:
        season: NFL season year.
        dry_run: If True, fetches but does not write files.
        verbose: If True, enables debug logging in the sub-script.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="Reddit Ingestion")
    t0 = time.monotonic()
    if not REDDIT_AVAILABLE:
        # Reported, not silently skipped: a source we deliberately dropped and
        # a source that broke this morning must not look the same.
        step.detail = "DISABLED — reddit.com returns 403 to unauthenticated reads"
        step.elapsed_sec = time.monotonic() - t0
        return step
    try:
        from scripts.ingest_sentiment_reddit import main as reddit_main

        argv = ["--season", str(season)]
        if dry_run:
            argv.append("--dry-run")
        if verbose:
            argv.append("--verbose")
        rc = reddit_main(argv)
        step.success = rc == 0
        step.detail = "completed" if rc == 0 else f"exit code {rc}"
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.error("Reddit ingestion failed: %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_sleeper_ingestion(season: int, dry_run: bool, verbose: bool) -> StepResult:
    """Ingest trending players from Sleeper API.

    Args:
        season: NFL season year.
        dry_run: If True, fetches but does not write files.
        verbose: If True, enables debug logging in the sub-script.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="Sleeper Ingestion")
    t0 = time.monotonic()
    try:
        from scripts.ingest_sentiment_sleeper import main as sleeper_main

        argv = ["--season", str(season)]
        if dry_run:
            argv.append("--dry-run")
        if verbose:
            argv.append("--verbose")
        rc = sleeper_main(argv)
        step.success = rc == 0
        step.detail = "completed" if rc == 0 else f"exit code {rc}"
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.error("Sleeper ingestion failed: %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_rotowire_ingestion(season: int, dry_run: bool, verbose: bool) -> StepResult:
    """Ingest articles from the RotoWire RSS feed.

    Wraps ``scripts.ingest_sentiment_rotowire.main`` with the same argv
    contract used by the other source wrappers (D-06 graceful exit is
    enforced inside the sub-script; we only surface its return code).

    Args:
        season: NFL season year.
        dry_run: If True, fetches but does not write files.
        verbose: If True, enables debug logging in the sub-script.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="RotoWire Ingestion")
    t0 = time.monotonic()
    try:
        from scripts.ingest_sentiment_rotowire import main as rotowire_main

        argv = ["--season", str(season)]
        if dry_run:
            argv.append("--dry-run")
        if verbose:
            argv.append("--verbose")
        rc = rotowire_main(argv)
        step.success = rc == 0
        step.detail = "completed" if rc == 0 else f"exit code {rc}"
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.warning("RotoWire ingestion failed (non-fatal, D-06): %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_pft_ingestion(season: int, dry_run: bool, verbose: bool) -> StepResult:
    """Ingest articles from the Pro Football Talk RSS feed.

    Wraps ``scripts.ingest_sentiment_pft.main`` with the same argv
    contract used by the other source wrappers (D-06 graceful exit is
    enforced inside the sub-script; we only surface its return code).

    Args:
        season: NFL season year.
        dry_run: If True, fetches but does not write files.
        verbose: If True, enables debug logging in the sub-script.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="PFT Ingestion")
    t0 = time.monotonic()
    try:
        from scripts.ingest_sentiment_pft import main as pft_main

        argv = ["--season", str(season)]
        if dry_run:
            argv.append("--dry-run")
        if verbose:
            argv.append("--verbose")
        rc = pft_main(argv)
        step.success = rc == 0
        step.detail = "completed" if rc == 0 else f"exit code {rc}"
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.warning("PFT ingestion failed (non-fatal, D-06): %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_extraction(season: int, week: int, dry_run: bool, verbose: bool) -> StepResult:
    """Extract sentiment signals from Bronze documents.

    Uses the SentimentPipeline which tracks processed document IDs
    to avoid reprocessing.  Falls back to rule-based extraction when
    ANTHROPIC_API_KEY is not set.  Per D-06 (phase 61 CONTEXT), the
    rule-based path is the primary model-facing signal source and
    MUST run regardless of API-key availability.

    Args:
        season: NFL season year.
        week: NFL week number.
        dry_run: If True, does not write output files.
        verbose: If True, enables debug logging.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="Signal Extraction")
    t0 = time.monotonic()
    try:
        from src.sentiment.processing.pipeline import SentimentPipeline
        from src.sentiment.processing.rule_extractor import RuleExtractor

        pipeline = SentimentPipeline()
        extractor_type = type(pipeline.extractor).__name__
        if isinstance(pipeline.extractor, RuleExtractor):
            logger.info(
                "Event-only path: no LLM backend (CLAUDE_CODE_OAUTH_TOKEN "
                "or ANTHROPIC_API_KEY), using "
                "RuleExtractor (rule-first per D-06)"
            )
        else:
            logger.info("Extractor=%s (Claude enrichment available)", extractor_type)
        result = pipeline.run(season=season, week=week, dry_run=dry_run)
        step.detail = (
            f"{result.processed_count} processed, "
            f"{result.skipped_count} skipped, "
            f"{result.signal_count} signals [extractor={extractor_type}]"
        )
        step.success = True

        # Sentinel: claude_primary requested but every Claude call failed
        # (per-doc soft fallback to RuleExtractor). The pipeline is
        # deliberately fail-open, which let an exhausted API credit
        # balance hide for weeks behind green runs (found 2026-07-08 —
        # every call 400'd "credit balance too low" while daily crons
        # stayed silent). Shout loudly: an ERROR log line plus a GitHub
        # Actions warning annotation (the ::warning:: prefix is inert
        # when run locally).
        # getattr defaults keep duck-typed results (test fakes, older
        # PipelineResult shapes) from breaking the fail-open contract.
        _processed = getattr(result, "processed_count", 0)
        if (
            getattr(result, "is_claude_primary", False)
            and _processed > 0
            and getattr(result, "claude_failed_count", 0) >= _processed
        ):
            sentinel_msg = (
                "claude_primary extraction produced ZERO successful Claude "
                f"calls ({result.claude_failed_count}/{result.processed_count} "
                "docs fell back to rules). Check CLAUDE_CODE_OAUTH_TOKEN / "
                "ANTHROPIC_API_KEY validity and the subscription usage limit "
                "or Anthropic account credit balance — the pipeline is "
                "fail-open and will keep reporting success without this "
                "warning."
            )
            logger.error("SENTINEL: %s", sentinel_msg)
            print(f"::warning title=LLM extraction silently down::{sentinel_msg}")
            step.detail += " [SENTINEL: all Claude calls failed]"
        elif not getattr(result, "is_claude_primary", False) and _processed:
            # The sentinel above only speaks when Claude was ASKED for. Running
            # rule-only is the zero-cost default, but it is also a degraded
            # news layer -- keyword matching on capitalised names, which is
            # why 28 of 102 week-7 signals were coaches, reporters and a
            # stadium. Nothing said so, and a whole audit read the thin
            # coverage as "a quiet news week".
            logger.warning(
                "Extraction ran RULE-ONLY on %d docs: keyword matching, no "
                "language understanding. Set ENABLE_LLM_ENRICHMENT=true with "
                "CLAUDE_CODE_OAUTH_TOKEN (claude CLI) or a funded "
                "ANTHROPIC_API_KEY for comprehension-grade signal.",
                _processed,
            )
            step.detail += " [rule-only: keyword-grade signal]"
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.error("Signal extraction failed: %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_llm_enrichment(
    season: int,
    week: int,
    enabled: bool,
    dry_run: bool,
    verbose: bool,
) -> StepResult:
    """Optionally enrich Silver signal records with Claude Haiku summaries.

    Implements Phase 61 D-04: LLM enrichment is strictly opt-in, gated
    behind BOTH ``ENABLE_LLM_ENRICHMENT=true`` AND ``ANTHROPIC_API_KEY``.
    When disabled, returns a success StepResult with detail
    ``"disabled (ENABLE_LLM_ENRICHMENT=false)"``. When enabled but the
    API key is missing, the inner enrichment call logs a warning and
    returns 0 records — this step still succeeds (D-06 fail-open).

    Any exception raised by the enrichment module is captured into a
    ``success=False`` result but the pipeline continues to aggregation.

    Args:
        season: NFL season year.
        week: NFL week number.
        enabled: Whether enrichment is toggled on via env var / CLI flag.
        dry_run: If True, enrichment runs but no sidecar file is written.
        verbose: Reserved for future debug logging in the module.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="LLM Enrichment")
    t0 = time.monotonic()

    # Never log a credential value — only backend availability (T-61-06-01).
    from src.sentiment.processing.claude_cli_client import llm_backend_available

    backend_present = llm_backend_available()
    logger.info(
        "LLM Enrichment: enabled=%s, LLM backend (subscription token or API "
        "key) present=%s",
        enabled,
        backend_present,
    )

    if not enabled:
        step.success = True
        step.detail = "disabled (ENABLE_LLM_ENRICHMENT=false)"
        step.elapsed_sec = time.monotonic() - t0
        return step

    try:
        # Defer the import so pipelines that never enable enrichment
        # never touch the anthropic SDK machinery at all.
        from src.sentiment.enrichment import enrich_silver_records

        count = enrich_silver_records(season=season, week=week, dry_run=dry_run)
        step.success = True
        step.detail = f"{count} records enriched"
    except Exception as exc:
        # D-06 fail-open: enrichment failure never aborts the pipeline.
        step.success = False
        step.error = str(exc)
        logger.warning(
            "LLM Enrichment failed (non-fatal, D-06): %s",
            exc,
        )
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_player_aggregation(season: int, week: int, dry_run: bool) -> StepResult:
    """Aggregate player-level weekly sentiment.

    Args:
        season: NFL season year.
        week: NFL week number.
        dry_run: If True, does not write output files.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="Player Aggregation")
    t0 = time.monotonic()
    try:
        from src.sentiment.aggregation.weekly import WeeklyAggregator

        aggregator = WeeklyAggregator()
        df = aggregator.aggregate(season=season, week=week, dry_run=dry_run)
        step.detail = f"{len(df)} players"
        step.success = True
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.error("Player aggregation failed: %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


def _run_team_aggregation(season: int, week: int, dry_run: bool) -> StepResult:
    """Aggregate team-level weekly sentiment.

    Args:
        season: NFL season year.
        week: NFL week number.
        dry_run: If True, does not write output files.

    Returns:
        StepResult with outcome details.
    """
    step = StepResult(name="Team Aggregation")
    t0 = time.monotonic()
    try:
        from src.sentiment.aggregation.team_weekly import TeamWeeklyAggregator

        aggregator = TeamWeeklyAggregator()
        df = aggregator.aggregate(season=season, week=week, dry_run=dry_run)
        step.detail = f"{len(df)} teams"
        step.success = True
    except Exception as exc:
        step.success = False
        step.error = str(exc)
        logger.error("Team aggregation failed: %s", exc)
    step.elapsed_sec = time.monotonic() - t0
    return step


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    """Build the argument parser.

    Returns:
        Configured ``argparse.ArgumentParser``.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Daily Sentiment Pipeline: ingest all sources, "
            "extract signals, aggregate player + team sentiment."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--season",
        type=int,
        default=None,
        help="NFL season year (default: auto-detected from the committed schedule (upcoming REG week)).",
    )
    parser.add_argument(
        "--week",
        type=int,
        default=None,
        help="NFL week number 1-18 (default: auto-detected from the committed schedule (upcoming REG week)).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview pipeline steps without writing any files.",
    )
    parser.add_argument(
        "--skip-rss",
        action="store_true",
        help="Skip RSS feed ingestion.",
    )
    parser.add_argument(
        "--skip-reddit",
        action="store_true",
        help="Skip Reddit ingestion.",
    )
    parser.add_argument(
        "--skip-sleeper",
        action="store_true",
        help="Skip Sleeper API ingestion.",
    )
    parser.add_argument(
        "--skip-rotowire",
        action="store_true",
        help="Skip RotoWire RSS ingestion.",
    )
    parser.add_argument(
        "--skip-pft",
        action="store_true",
        help="Skip Pro Football Talk RSS ingestion.",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="Skip all ingestion; only run extraction + aggregation.",
    )
    parser.add_argument(
        "--enable-llm-enrichment",
        action="store_true",
        default=None,
        help=(
            "Opt in to Claude Haiku website-only enrichment (D-04). Also "
            "requires ANTHROPIC_API_KEY. When unset, the env var "
            "ENABLE_LLM_ENRICHMENT='true' enables it; default is off."
        ),
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable DEBUG-level logging.",
    )
    return parser


def run_pipeline(
    season: int,
    week: int,
    dry_run: bool = False,
    skip_rss: bool = False,
    skip_reddit: bool = False,
    skip_sleeper: bool = False,
    skip_rotowire: bool = False,
    skip_pft: bool = False,
    skip_ingest: bool = False,
    enable_llm_enrichment: bool = False,
    verbose: bool = False,
) -> PipelineResult:
    """Execute the full daily sentiment pipeline.

    Each step is independent; failures in one source do not abort
    subsequent steps (D-06 guarantee).  The pipeline returns exit code
    0 as long as at least one step succeeds.  The rule-based extractor
    runs regardless of ``ANTHROPIC_API_KEY`` availability.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).
        dry_run: If True, no files are written.
        skip_rss: If True, skip RSS ingestion.
        skip_reddit: If True, skip Reddit ingestion.
        skip_sleeper: If True, skip Sleeper ingestion.
        skip_rotowire: If True, skip RotoWire RSS ingestion.
        skip_pft: If True, skip Pro Football Talk RSS ingestion.
        skip_ingest: If True, skip all ingestion steps.
        enable_llm_enrichment: Opt in to optional Claude Haiku enrichment
            (D-04). Also requires ANTHROPIC_API_KEY. When False (default)
            the enrichment step runs as a no-op that logs "disabled".
        verbose: If True, enable debug logging.

    Returns:
        PipelineResult with per-step outcomes.
    """
    result = PipelineResult(dry_run=dry_run)

    logger.info("=" * 60)
    logger.info(
        "Daily Sentiment Pipeline | season=%d week=%d | dry_run=%s",
        season,
        week,
        dry_run,
    )
    logger.info("=" * 60)

    # --- Phase 1: Ingestion (5 sources) ---
    if not skip_ingest:
        if not skip_rss:
            logger.info("--- Step 1/8: RSS Ingestion ---")
            result.steps.append(_run_rss_ingestion(season, dry_run, verbose))
        else:
            logger.info("--- Step 1/8: RSS Ingestion [SKIPPED] ---")

        if not skip_reddit:
            logger.info("--- Step 2/8: Reddit Ingestion ---")
            result.steps.append(_run_reddit_ingestion(season, dry_run, verbose))
        else:
            logger.info("--- Step 2/8: Reddit Ingestion [SKIPPED] ---")

        if not skip_sleeper:
            logger.info("--- Step 3/8: Sleeper Ingestion ---")
            result.steps.append(_run_sleeper_ingestion(season, dry_run, verbose))
        else:
            logger.info("--- Step 3/8: Sleeper Ingestion [SKIPPED] ---")

        if not skip_rotowire:
            logger.info("--- Step 4/8: RotoWire Ingestion ---")
            result.steps.append(_run_rotowire_ingestion(season, dry_run, verbose))
        else:
            logger.info("--- Step 4/8: RotoWire Ingestion [SKIPPED] ---")

        if not skip_pft:
            logger.info("--- Step 5/8: PFT Ingestion ---")
            result.steps.append(_run_pft_ingestion(season, dry_run, verbose))
        else:
            logger.info("--- Step 5/8: PFT Ingestion [SKIPPED] ---")
    else:
        logger.info("--- Steps 1-5: All Ingestion [SKIPPED] ---")

    # --- Phase 2: Extraction (rule-first per D-06; ALWAYS runs) ---
    logger.info("--- Step 6/8: Signal Extraction ---")
    result.steps.append(_run_extraction(season, week, dry_run, verbose))

    # --- Phase 2.5: Optional LLM Enrichment (D-04 opt-in, website-only) ---
    # Runs AFTER rule-based extraction and BEFORE aggregation so the
    # sidecar files are available to the news-service on the next API
    # request.  Rule-extracted event flags are never modified.
    logger.info("--- Step 6.5/8: LLM Enrichment ---")
    result.steps.append(
        _run_llm_enrichment(season, week, enable_llm_enrichment, dry_run, verbose)
    )

    # --- Phase 3: Aggregation ---
    logger.info("--- Step 7/8: Player Aggregation ---")
    result.steps.append(_run_player_aggregation(season, week, dry_run))

    logger.info("--- Step 8/8: Team Aggregation ---")
    result.steps.append(_run_team_aggregation(season, week, dry_run))

    return result


def _print_summary(result: PipelineResult) -> None:
    """Print a human-readable summary of pipeline results.

    Args:
        result: Completed PipelineResult.
    """
    logger.info("=" * 60)
    logger.info("PIPELINE SUMMARY%s", " (DRY RUN)" if result.dry_run else "")
    logger.info("=" * 60)

    for step in result.steps:
        status = "OK" if step.success else "FAIL"
        elapsed = f"{step.elapsed_sec:.1f}s"
        detail = step.detail or step.error or ""
        logger.info(
            "  [%4s] %-22s %s  %s",
            status,
            step.name,
            elapsed,
            detail,
        )

    succeeded = sum(1 for s in result.steps if s.success)
    total = len(result.steps)
    logger.info(
        "Result: %d/%d steps succeeded",
        succeeded,
        total,
    )

    # The cron exits 0 whenever ANY step worked, which is deliberate -- one
    # flaky publisher should not stop the day's news. But a failed step was
    # only an INFO line inside a 60-line summary, so a degraded run was
    # indistinguishable from a healthy one on the Actions run page. That is
    # how three dead RSS feeds survived months of green runs. Annotations
    # show at the top of the run without changing the exit code.
    for step in result.steps:
        if not step.success:
            print(
                f"::warning title=Sentiment step degraded::{step.name}: "
                f"{step.detail or step.error or 'failed'}",
                flush=True,
            )


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for the daily sentiment pipeline.

    Args:
        argv: Argument list (uses sys.argv if None).

    Returns:
        Exit code: 0 if at least one step succeeded, 1 if all failed.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    # Auto-detect season and week if not provided
    if args.season is None or args.week is None:
        auto_season, auto_week = detect_nfl_week()
        season = args.season if args.season is not None else auto_season
        week = args.week if args.week is not None else auto_week
        logger.info("Auto-detected: season=%d week=%d", season, week)
    else:
        season = args.season
        week = args.week

    # D-04: resolve --enable-llm-enrichment -> env var -> default False.
    # CLI flag (when supplied as a store_true) wins; otherwise fall back
    # to ENABLE_LLM_ENRICHMENT='true' / '1' / 'yes'.
    if args.enable_llm_enrichment is True:
        enable_llm_enrichment = True
    else:
        env_val = os.environ.get("ENABLE_LLM_ENRICHMENT", "false").strip().lower()
        enable_llm_enrichment = env_val in ("true", "1", "yes")

    result = run_pipeline(
        season=season,
        week=week,
        dry_run=args.dry_run,
        skip_rss=args.skip_rss,
        skip_reddit=args.skip_reddit,
        skip_sleeper=args.skip_sleeper,
        skip_rotowire=args.skip_rotowire,
        skip_pft=args.skip_pft,
        skip_ingest=args.skip_ingest,
        enable_llm_enrichment=enable_llm_enrichment,
        verbose=args.verbose,
    )

    _print_summary(result)

    # Exit 0 if at least one step succeeded, 1 if all failed
    if not result.steps:
        logger.warning("No steps were executed.")
        return 0

    return 0 if result.any_success else 1


if __name__ == "__main__":
    sys.exit(main())
