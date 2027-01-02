"""
/api/news endpoints -- player news items and sentiment alerts.

Reads from the Gold/Silver/Bronze sentiment data layers written by the
Phases S1-S3 ingestion and processing pipeline. All endpoints return
empty results gracefully when no sentiment data has been ingested yet.
"""

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query

from ..models.schemas import (
    Alert,
    MostAddedResponse,
    NewsItem,
    PlayerEventBadges,
    PlayerSentiment,
    SentimentRankingsResponse,
    TeamEvents,
    TeamSentiment,
    TopStoriesResponse,
)
from ..services import news_impact_service, news_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/news", tags=["news"])


@router.get("/top-stories", response_model=TopStoriesResponse)
def get_top_stories(
    window: Literal["day", "week", "month"] = Query(
        "week", description="Trailing time window"
    ),
    limit: int = Query(12, ge=1, le=50, description="Max stories to return"),
) -> TopStoriesResponse:
    """Top stories in the trailing day/week/month, ranked by importance.

    Importance = |sentiment| × confidence + event-flag weight (ruled out,
    traded, signed, ...) with a mild recency decay. Scans Silver signals
    across ALL season partitions and filters on ``published_at``, so
    offseason stories that straddle season directories are included.
    """
    return TopStoriesResponse(**news_service.get_top_stories(window, limit))


@router.get("/most-added", response_model=MostAddedResponse)
def get_most_added(
    limit: int = Query(25, ge=1, le=50, description="Max players to return"),
) -> MostAddedResponse:
    """Most-added players on Sleeper over the 24 hours before the snapshot.

    Served from the newest stored snapshot; ``fetched_at`` says how old it is.
    Team defenses and defensive players are not captured.
    """
    return MostAddedResponse(**news_service.get_most_added(limit))


@router.get("/sentiment-rankings", response_model=SentimentRankingsResponse)
def get_sentiment_rankings(
    window: Literal["day", "week", "month"] = Query(
        "week", description="Trailing time window"
    ),
    limit: int = Query(10, ge=1, le=50, description="Max players per list"),
) -> SentimentRankingsResponse:
    """Live per-player sentiment rankings over the trailing window.

    ``risers`` = most positive confidence-weighted average sentiment;
    ``fallers`` = most negative. Each entry carries doc counts, event
    flags, and the latest headline explaining the ranking.
    """
    return SentimentRankingsResponse(
        **news_service.get_sentiment_rankings(window, limit)
    )


@router.get("/player/{player_id}", response_model=List[NewsItem])
def get_player_news(
    player_id: str,
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
    limit: int = Query(10, ge=1, le=50, description="Max results"),
) -> List[NewsItem]:
    """Return recent news items for a specific player.

    Reads Silver signal records filtered to the requested player.
    Returns an empty list when no news has been ingested yet — this is
    the expected state before the sentiment pipeline has run.

    Args:
        player_id: Canonical player ID (e.g. ``"00-0023459"``).
        season: NFL season year.
        week: NFL week number (1-18).
        limit: Maximum number of news items to return (1-50).

    Returns:
        List of :class:`NewsItem` objects ordered newest first.
    """
    try:
        items = news_service.get_player_news(
            player_id=player_id,
            season=season,
            week=week,
            limit=limit,
        )
    except Exception as exc:
        logger.error(
            "Error fetching news for player=%s season=%d week=%d: %s",
            player_id,
            season,
            week,
            exc,
        )
        raise HTTPException(status_code=500, detail="Failed to load player news")

    return [NewsItem(**item) for item in items]


@router.get("/alerts", response_model=List[Alert])
def get_active_alerts(
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
) -> List[Alert]:
    """Return all active alerts for the current week.

    Alerts are triggered when a player is ruled out, inactive, questionable,
    suspended, or has a major positive/negative sentiment shift (multiplier
    outside the 0.85–1.10 neutral band).

    Returns an empty list when Gold sentiment data has not yet been generated.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        List of :class:`Alert` objects ordered by severity (ruled_out first).
    """
    try:
        alerts = news_service.get_active_alerts(season=season, week=week)
    except Exception as exc:
        logger.error(
            "Error fetching alerts for season=%d week=%d: %s", season, week, exc
        )
        raise HTTPException(status_code=500, detail="Failed to load alerts")

    return [Alert(**alert) for alert in alerts]


@router.get("/sentiment/{player_id}", response_model=PlayerSentiment)
def get_player_sentiment(
    player_id: str,
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
) -> PlayerSentiment:
    """Return aggregated weekly sentiment for a single player.

    Reads the Gold sentiment Parquet for the requested season/week and
    returns the pre-computed multiplier and event flags for *player_id*.

    Args:
        player_id: Canonical player ID.
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        :class:`PlayerSentiment` with multiplier, doc count, and event flags.

    Raises:
        HTTPException 404: When no Gold sentiment data exists for this player.
    """
    try:
        data = news_service.get_player_sentiment(
            player_id=player_id,
            season=season,
            week=week,
        )
    except Exception as exc:
        logger.error(
            "Error fetching sentiment for player=%s season=%d week=%d: %s",
            player_id,
            season,
            week,
            exc,
        )
        raise HTTPException(status_code=500, detail="Failed to load player sentiment")

    if data is None:
        raise HTTPException(
            status_code=404,
            detail=f"No sentiment data for player={player_id} season={season} week={week}",
        )

    return PlayerSentiment(**data)


@router.get("/feed", response_model=List[NewsItem])
def get_news_feed(
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: Optional[int] = Query(
        None, ge=1, le=18, description="Week number (omit for all weeks)"
    ),
    source: Optional[str] = Query(
        None, description="Source filter: reddit, rss_espn, sleeper, etc."
    ),
    team: Optional[str] = Query(None, description="3-letter team code filter"),
    player_id: Optional[str] = Query(None, description="Player ID filter"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
) -> List[NewsItem]:
    """Return paginated news items from all sources, most recent first.

    This is the main feed endpoint used by the news page. Supports optional
    filtering by source, team, and player. When *week* is omitted, news from
    all weeks in the season is returned.

    Args:
        season: NFL season year.
        week: NFL week number (1-18). Omit to return all weeks.
        source: Optional source key (``"reddit"``, ``"rss_espn"``, ``"sleeper"``).
        team: Optional 3-letter team abbreviation.
        player_id: Optional canonical player ID.
        limit: Maximum number of items to return (1-200, default 50).
        offset: Pagination offset (default 0).

    Returns:
        List of :class:`NewsItem` objects ordered newest first.
    """
    try:
        items = news_service.get_news_feed(
            season=season,
            week=week,
            source=source,
            team=team,
            player_id=player_id,
            limit=limit,
            offset=offset,
        )
    except Exception as exc:
        logger.error(
            "Error fetching news feed for season=%d week=%s: %s", season, week, exc
        )
        raise HTTPException(status_code=500, detail="Failed to load news feed")

    return [NewsItem(**item) for item in items]


@router.get("/summary")
def get_sentiment_summary(
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
) -> dict:
    """Return a summary of sentiment data for dashboard display.

    Includes total document count, breakdown by source, top positive and
    negative players, and overall sentiment distribution.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        Dict with summary fields.
    """
    try:
        return news_service.get_sentiment_summary(season=season, week=week)
    except Exception as exc:
        logger.error(
            "Error fetching sentiment summary for season=%d week=%d: %s",
            season,
            week,
            exc,
        )
        raise HTTPException(status_code=500, detail="Failed to load sentiment summary")


@router.get("/team-sentiment", response_model=List[TeamSentiment])
def get_team_sentiment(
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
) -> List[TeamSentiment]:
    """Return aggregated sentiment summary for all teams in a season/week.

    Reads the Gold sentiment Parquet and groups player-level signals by team
    to produce per-team scores and labels. Used to render sentiment badges
    on the predictions page.

    Returns an empty list when Gold sentiment data has not yet been generated.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        List of :class:`TeamSentiment` objects ordered by team abbreviation.
    """
    try:
        results = news_service.get_team_sentiment(season=season, week=week)
    except Exception as exc:
        logger.error(
            "Error fetching team sentiment for season=%d week=%d: %s", season, week, exc
        )
        raise HTTPException(status_code=500, detail="Failed to load team sentiment")

    return [TeamSentiment(**r) for r in results]


# ---------------------------------------------------------------------------
# Plan 61-05: event-based endpoints (NEWS-03, NEWS-04)
# ---------------------------------------------------------------------------


@router.get("/team-events", response_model=List[TeamEvents])
def get_team_events(
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
) -> List[TeamEvents]:
    """Return per-team event density for all 32 NFL teams (NEWS-03).

    Aggregates the discrete event flags emitted by the rule-extractor
    (Plan 61-02) and buckets each team into ``bearish``, ``bullish``, or
    ``neutral`` — NEVER a continuous sentiment score per D-03.

    Missing teams are zero-filled so the response is always exactly 32 rows,
    enabling the frontend grid to render a stable layout regardless of
    ingestion state.

    Args:
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        List of :class:`TeamEvents` (always 32 entries) ordered by team
        abbreviation. Returns all-neutral zero-filled rows on empty data
        rather than 404.
    """
    try:
        rows = news_service.get_team_event_density(season=season, week=week)
    except Exception as exc:
        logger.error(
            "Error fetching team events for season=%d week=%d: %s",
            season,
            week,
            exc,
        )
        # Degrade gracefully: 32 neutral rows keep the UI stable.
        rows = [
            {
                "team": team,
                "negative_event_count": 0,
                "positive_event_count": 0,
                "neutral_event_count": 0,
                "total_articles": 0,
                "sentiment_label": "neutral",
                "top_events": [],
            }
            for team in news_service.NFL_TEAM_ABBRS
        ]

    return [TeamEvents(**row) for row in rows]


@router.get("/player-badges/{player_id}", response_model=PlayerEventBadges)
def get_player_badges(
    player_id: str,
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
) -> PlayerEventBadges:
    """Return deduplicated event badges for a single player-week (NEWS-04).

    Badges are derived from rule-extracted event flags (Plan 61-02), unique
    per kind, sorted by occurrence count descending. ``overall_label`` is
    discrete (``bullish``/``bearish``/``neutral``) per D-03 — never a score.

    Args:
        player_id: Canonical player ID.
        season: NFL season year.
        week: NFL week number (1-18).

    Returns:
        :class:`PlayerEventBadges` — returns a zero-filled payload on empty
        data (HTTP 200, empty ``badges`` list) rather than 404, so the
        player page renders a clean zero state.
    """
    try:
        data = news_service.get_player_event_badges(
            player_id=player_id, season=season, week=week
        )
    except Exception as exc:
        logger.error(
            "Error fetching player badges for player=%s season=%d week=%d: %s",
            player_id,
            season,
            week,
            exc,
        )
        data = {
            "player_id": player_id,
            "badges": [],
            "overall_label": "neutral",
            "article_count": 0,
            "most_recent_article": None,
        }

    return PlayerEventBadges(**data)


@router.get("/player-impact/{player_id}", response_model=news_impact_service.PlayerImpact)
def get_player_impact(
    player_id: str,
    season: int = Query(..., ge=1999, le=2030, description="NFL season"),
    week: int = Query(..., ge=1, le=18, description="Week number"),
    scoring: Literal["ppr", "half_ppr", "standard"] = Query("half_ppr"),
    event: Literal[
        "ruled_out", "inactive", "suspended", "questionable", "returning", "other"
    ] = Query("other", description="Event kind the story reports"),
    event_at: Optional[str] = Query(None, description="ISO publish time of the story"),
) -> news_impact_service.PlayerImpact:
    """Before/after projection around one news event (real dated boards only).

    ``impact_status="not_estimated"`` with a ``reason`` when two dated boards
    do not bracket the story -- never a fabricated or zero delta.
    """
    return news_impact_service.get_player_impact(
        player_id=player_id,
        season=season,
        week=week,
        scoring_format=scoring,
        event=event,
        event_at=event_at,
    )
