"""
Pydantic response models for the NFL Data Engineering API.

All models use ``Optional`` syntax compatible with Python 3.9.
"""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from .league_decision import DecisionBasis


class PlayerProjection(BaseModel):
    """Fantasy projection for a single player-week."""

    player_id: str
    player_name: str
    team: str
    position: str = Field(..., description="QB / RB / WR / TE / K")
    projected_points: float
    projected_floor: float
    projected_ceiling: float

    # Stat projections (None when not applicable for position)
    proj_pass_yards: Optional[float] = None
    proj_pass_tds: Optional[float] = None
    proj_interceptions: Optional[float] = None
    proj_rush_yards: Optional[float] = None
    proj_rush_tds: Optional[float] = None
    proj_carries: Optional[float] = None
    proj_rec: Optional[float] = None
    proj_rec_yards: Optional[float] = None
    proj_rec_tds: Optional[float] = None
    proj_targets: Optional[float] = None

    # Kicker stats
    proj_fg_makes: Optional[float] = None
    proj_xp_makes: Optional[float] = None

    scoring_format: str
    season: int
    week: int

    # Metadata
    position_rank: Optional[int] = None
    injury_status: Optional[str] = None


class ProjectionComparisonRow(BaseModel):
    """A single row of the multi-source projection comparison (Phase 73-03)."""

    player_id: str
    player_name: str
    position: Optional[str] = None
    team: Optional[str] = None
    ours: Optional[float] = Field(None, description="Our Gold projection")
    espn: Optional[float] = Field(None, description="ESPN projection")
    sleeper: Optional[float] = Field(None, description="Sleeper projection")
    yahoo: Optional[float] = Field(
        None, description="Yahoo (via FantasyPros consensus proxy)"
    )
    delta_vs_ours: Optional[float] = Field(
        None,
        description="Average of external sources minus ours; positive = externals higher",
    )


class ProjectionComparison(BaseModel):
    """Response envelope for /api/projections/comparison."""

    season: int
    week: int
    scoring_format: str
    rows: List[ProjectionComparisonRow]
    source_labels: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Provenance map exposed to UI tooltips, e.g. "
            "{'yahoo': 'Yahoo via FantasyPros consensus'}"
        ),
    )
    data_as_of: Dict[str, str] = Field(
        default_factory=dict,
        description="Per-source ISO 8601 freshness timestamps for the data_as_of chip",
    )
    fallback: bool = Field(
        False,
        description=(
            "True when the requested (season, week) had no external_projections "
            "Silver data and the response was served from the latest available "
            "slice instead (P1 audit 2026-08-01)."
        ),
    )
    fallback_season: Optional[int] = Field(
        None, description="Season actually served when fallback=True"
    )
    fallback_week: Optional[int] = Field(
        None, description="Week actually served when fallback=True"
    )


class SleeperUser(BaseModel):
    """Sleeper user identity (Phase 74 SLEEP-01)."""

    user_id: str
    username: str
    display_name: Optional[str] = None
    avatar: Optional[str] = None


class SleeperLeague(BaseModel):
    """A single Sleeper league the authenticated user is part of."""

    league_id: str
    name: str
    season: str
    total_rosters: Optional[int] = None
    sport: Optional[str] = "nfl"
    status: Optional[str] = None
    settings: Optional[dict] = None


class SleeperUserLoginResponse(BaseModel):
    """Response for /api/sleeper/user/login."""

    user: SleeperUser
    leagues: List[SleeperLeague] = Field(default_factory=list)


class SleeperRosterPlayer(BaseModel):
    """A single player slot on a Sleeper roster."""

    player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    slot: Optional[str] = Field(None, description="QB / RB / WR / TE / FLEX / BENCH")


class SleeperRoster(BaseModel):
    """A Sleeper roster — starters + bench grouped by slot."""

    roster_id: int
    league_id: str
    owner_user_id: Optional[str] = None
    is_user_roster: bool = Field(
        False,
        description="True if this roster belongs to the authenticated user",
    )
    starters: List[SleeperRosterPlayer] = Field(default_factory=list)
    bench: List[SleeperRosterPlayer] = Field(default_factory=list)


class GamePrediction(BaseModel):
    """Model prediction for a single game."""

    game_id: str
    season: int
    week: int
    home_team: str
    away_team: str
    predicted_spread: float
    predicted_total: float
    vegas_spread: Optional[float] = None
    vegas_total: Optional[float] = None
    spread_edge: Optional[float] = None
    total_edge: Optional[float] = None
    confidence_tier: str = Field(
        ...,
        description=(
            "high / medium / low — confidence in the ATS pick (the calibrated "
            "cover probability of the picked side)"
        ),
    )
    ats_pick: str = Field(..., description="home / away team abbreviation")
    pick_cover_prob: Optional[float] = Field(
        None,
        description=(
            "Calibrated probability that the PICKED side covers (NaN-free; "
            "null when no calibrator ran). -110 breaks even at 0.5238, so a "
            "value below that is a pick we do not claim an edge on. Served so "
            "the UI can show it next to the pick: a bare team abbreviation "
            "reads as a betting recommendation, and on 2026 we have no "
            "demonstrated ATS edge (47.1% on 93 games, line capture -1.07)."
        ),
    )
    ou_pick: str = Field(
        "",
        description=(
            "Retired: always empty. The game-totals betting surface was killed "
            "by .planning/TOTALS_VERDICT.md (2026-06-10) — predicted_total, "
            "vegas_total and total_edge are market-tracking content, not a bet "
            "recommendation. The field is kept so the response schema does not "
            "break existing clients."
        ),
    )


class ProjectionMeta(BaseModel):
    """Upstream traceability metadata for a projection response.

    Populated by the Parquet backend so the AI advisor (and humans) can cite
    when the Gold layer was last refreshed. When the PostgreSQL backend is
    active we do not have a filesystem mtime, so ``data_as_of`` and
    ``source_path`` may be ``None``.
    """

    season: int
    week: int
    data_as_of: Optional[str] = Field(
        None, description="ISO 8601 UTC timestamp of the source parquet's mtime"
    )
    source_path: Optional[str] = Field(
        None, description="Relative path to the source parquet (or null for DB)"
    )
    source: str = Field(
        "weekly",
        description=(
            "'weekly' when the Gold weekly parquet was used; "
            "'preseason_fallback' when the weekly file was missing or stale "
            "and the preseason projections were served instead; "
            "'not_published' when the season has started but this week's board "
            "does not exist yet (the projections list is then empty)."
        ),
    )
    latest_available_week: Optional[int] = Field(
        None, description="Highest week with a published weekly board, if any."
    )


class ProjectionResponse(BaseModel):
    """Envelope for a list of player projections."""

    season: int
    week: int
    scoring_format: str
    projections: List[PlayerProjection]
    generated_at: str
    meta: Optional[ProjectionMeta] = Field(
        None,
        description=(
            "Upstream traceability — source parquet mtime. Populated for the "
            "Parquet backend; may be null for PostgreSQL."
        ),
    )
    available: bool = Field(
        True,
        description=(
            "False when the requested week's board is not published yet; "
            "``projections`` is then empty. Never substituted with another "
            "week's or the preseason board."
        ),
    )
    source: Optional[str] = Field(
        None,
        description="'weekly' | 'preseason_fallback' | 'not_published' (mirrors meta.source)",
    )
    is_season_total: bool = Field(
        False,
        description=(
            "True when rows are PRESEASON SEASON TOTALS (source="
            "'preseason_fallback'), not this week's points."
        ),
    )
    message: Optional[str] = Field(
        None,
        description="Human-readable status for the unavailable/season-total cases.",
    )
    latest_available_week: Optional[int] = None


class LatestWeekResponse(BaseModel):
    """Latest-available (season, week) pair for the projections Gold layer.

    Returned by ``GET /api/projections/latest-week``. When no Gold data exists
    for the requested season, ``week`` and ``data_as_of`` are both ``None``
    but the response still carries HTTP 200.
    """

    season: int
    week: Optional[int] = None
    data_as_of: Optional[str] = None


class PredictionResponse(BaseModel):
    """Envelope for a list of game predictions."""

    season: int
    week: int
    predictions: List[GamePrediction]
    generated_at: str
    data_as_of: Optional[str] = Field(
        default=None,
        description=(
            "ISO timestamp of the underlying Gold parquet used for this response. "
            "Populated when the request defaulted to latest-played-week so the "
            "frontend can surface data freshness without a second roundtrip."
        ),
    )
    defaulted: bool = Field(
        default=False,
        description=(
            "True when season/week were not supplied and the service resolved them "
            "from Gold storage. Frontend uses this to avoid overwriting user-selected "
            "filters."
        ),
    )


class PlayerSearchResult(BaseModel):
    """Lightweight result for player search."""

    player_id: str
    player_name: str
    team: str
    position: str


class LineupPlayer(BaseModel):
    """A single player in a team lineup."""

    player_id: str
    player_name: str
    position: str
    position_group: str
    field_position: str = Field(
        ...,
        description=(
            "Layout label: qb, rb, wr_left, wr_right, wr_slot, te, k, "
            "edge_left, edge_right, dt_left, dt_right, lb_left, lb_mid, "
            "lb_right, cb_left, cb_right, s_left, s_right"
        ),
    )
    projected_points: Optional[float] = None
    projected_floor: Optional[float] = None
    projected_ceiling: Optional[float] = None
    snap_pct: Optional[float] = None
    depth_rank: int
    is_starter: bool
    starter_confidence: float


class StackInsight(BaseModel):
    """A correlated player pair inside a lineup or roster (UC3).

    ``insight`` is ``stack_bonus`` for positively correlated pairs (their
    ceilings hit together) or ``shared_ceiling_warning`` for negatively
    correlated pairs (one's spike is the other's dud).
    """

    player_id_a: str
    player_id_b: str
    player_name_a: str
    player_name_b: str
    relation: str
    rho: float
    n_games: int
    insight: str


class PlayerCorrelation(BaseModel):
    """One stable correlation edge from a player's perspective (UC3)."""

    other_player_id: str
    other_player_name: str
    relation: str
    rho: float
    n_games: int


class PlayerCorrelationsResponse(BaseModel):
    """Envelope for /players/{id}/correlations."""

    player_id: str
    correlations: List[PlayerCorrelation]
    generated_at: str


class TeamLineup(BaseModel):
    """Starting lineup for a single team-week."""

    team: str
    season: int
    week: int
    offense: List[LineupPlayer]
    defense: List[LineupPlayer]
    implied_total: Optional[float] = None
    team_projected_total: Optional[float] = None
    stacks: List[StackInsight] = Field(default_factory=list)


class FlatLineupPlayer(BaseModel):
    """Flat lineup entry used by the AI advisor ``getTeamRoster`` tool.

    Mirrors the legacy ``LineupPlayer`` shape but carries the ``team`` code
    and an ``injury_status`` field at the top level so the advisor can render
    a single flat roster list without walking the per-team offense/defense
    nesting.
    """

    player_id: str
    player_name: str
    team: str
    position: str
    projected_points: Optional[float] = None
    projected_floor: Optional[float] = None
    projected_ceiling: Optional[float] = None
    injury_status: Optional[str] = None
    is_starter: bool = False


class LineupResponse(BaseModel):
    """Envelope for lineup endpoint responses.

    Carries two parallel representations so both the website's team-lineup
    widget and the AI advisor ``getTeamRoster`` tool see their expected
    schema:

    * ``lineups`` — legacy nested ``TeamLineup[]`` (offense/defense split).
    * ``lineup`` — advisor-friendly flat ``FlatLineupPlayer[]`` across all
      teams in the response (empty list when no data).
    """

    season: int
    week: int
    lineups: List[TeamLineup]
    lineup: List[FlatLineupPlayer] = Field(default_factory=list)
    generated_at: str
    data_as_of: Optional[str] = Field(
        default=None,
        description=(
            "ISO timestamp of the underlying Gold parquet used for this response. "
            "Populated when the request defaulted to latest-played-week."
        ),
    )
    defaulted: bool = Field(
        default=False,
        description=(
            "True when season/week were not supplied and the service resolved them "
            "from Gold storage."
        ),
    )
    degraded: bool = Field(
        default=False,
        description=(
            "True when a backing data load FAILED (not merely absent) and the "
            "response was served with reduced content, e.g. a lineup without "
            "projected points. Distinguishes system failure from no-data-exists "
            "for monitoring and clients."
        ),
    )


class HealthResponse(BaseModel):
    """Health-check payload."""

    status: str
    version: str
    db_status: Optional[str] = None
    llm_enrichment_ready: bool = Field(
        default=False,
        description=(
            "True when ANTHROPIC_API_KEY is set in the runtime environment, "
            "indicating the news extractor can run. Never leaks the key itself."
        ),
    )


class VersionResponse(BaseModel):
    """Build and git metadata -- proves which code is actually deployed.

    Phase 84 DEPLOY-02 polls this endpoint and asserts ``git_sha`` equals
    the just-pushed commit's GITHUB_SHA. Phase 79 ships the producer
    contract; Phase 84 promotes the smoke check to fail-on-mismatch.
    """

    version: str = Field(description="API_VERSION constant from web.api.config")
    git_sha: str = Field(
        description=(
            "Full 40-character RAILWAY_GIT_COMMIT_SHA, or the literal "
            "string 'unknown' when the env var is unset. Phase 79 D-04 "
            "explicitly drops the prior [:8] truncation so Phase 84's "
            "asymmetry probe can do a clean equality check against the "
            "40-char ${{ github.sha }} from GitHub Actions."
        )
    )
    build_id: str = Field(
        description=(
            "RAILWAY_DEPLOYMENT_ID, or 'unknown' when unset. Useful for "
            "distinguishing two deploys that share the same git_sha "
            "(e.g. Railway env-var-only redeploy)."
        )
    )
    deployed_at: str = Field(
        description=(
            "RAILWAY_GIT_COMMIT_TIMESTAMP (ISO-8601 from Railway), or "
            "'unknown' when unset."
        )
    )
    llm_enrichment_ready: bool = Field(
        default=False,
        description=(
            "True when ANTHROPIC_API_KEY is set in the runtime "
            "environment. Mirrors /api/health logic (Phase 66 / "
            "HOTFIX-01). The key value itself is NEVER returned or "
            "logged -- only its presence as a bool."
        ),
    )
    has_team_events_route: bool = Field(
        description=(
            "True when the news router has the /team-events route "
            "registered. Diagnostic flag retained from Phase 66 -- "
            "proved its worth during v7.1 silent-freeze."
        )
    )
    has_player_badges_route: bool = Field(
        description=(
            "True when the news router has a player-badges route "
            "registered. Diagnostic flag retained from Phase 66."
        )
    )


# ---------------------------------------------------------------------------
# Game Archive models
# ---------------------------------------------------------------------------


class GameResult(BaseModel):
    """Score and result for a single NFL game."""

    game_id: str
    season: int
    week: int
    home_team: str
    away_team: str
    home_score: Optional[int] = None
    away_score: Optional[int] = None
    winner: Optional[str] = None
    point_spread_result: Optional[int] = None
    total_points: Optional[int] = None
    game_date: Optional[str] = None
    game_time: Optional[str] = None


class GamePlayerStat(BaseModel):
    """Fantasy stat line for a single player in a game."""

    player_id: str
    player_name: str
    team: str
    position: str
    fantasy_points: float
    passing_yards: Optional[float] = None
    passing_tds: Optional[float] = None
    rushing_yards: Optional[float] = None
    rushing_tds: Optional[float] = None
    receptions: Optional[float] = None
    receiving_yards: Optional[float] = None
    receiving_tds: Optional[float] = None
    targets: Optional[float] = None
    carries: Optional[float] = None


class GameDetail(BaseModel):
    """Full game detail with both teams' player stats."""

    game_info: GameResult
    home_players: List[GamePlayerStat]
    away_players: List[GamePlayerStat]
    top_performers: List[GamePlayerStat]


class GameListResponse(BaseModel):
    """Envelope for a list of game results."""

    season: int
    week: Optional[int] = None
    games: List[GameResult]
    count: int
    source: Literal["postgres", "parquet", "parquet_fallback"] = Field(
        default="parquet",
        description=(
            "'postgres' when a games DB table served the response, 'parquet' "
            "when the DB backend was never attempted (DATABASE_URL unset), "
            "'parquet_fallback' when the DB was enabled but errored or "
            "returned zero rows for the requested season/week and Parquet "
            "served the request instead."
        ),
    )


class GameDetailResponse(BaseModel):
    """Envelope for a single game detail."""

    game: GameDetail
    scoring_format: str


class SeasonLeader(BaseModel):
    """Season-long fantasy point leader."""

    player_id: str
    player_name: str
    team: str
    position: str
    total_fantasy_points: float
    games_played: int
    ppg: float
    best_week: float
    worst_week: float


class SeasonLeadersResponse(BaseModel):
    """Envelope for season leaders."""

    season: int
    scoring_format: str
    position: Optional[str] = None
    through_week: Optional[int] = None
    leaders: List[SeasonLeader]


class PlayerGameLogEntry(BaseModel):
    """Single week entry in a player's game log."""

    week: int
    opponent: Optional[str] = None
    home_away: str
    fantasy_points: float
    game_result: str
    passing_yards: Optional[float] = None
    passing_tds: Optional[float] = None
    rushing_yards: Optional[float] = None
    rushing_tds: Optional[float] = None
    receptions: Optional[float] = None
    receiving_yards: Optional[float] = None
    receiving_tds: Optional[float] = None
    targets: Optional[float] = None
    carries: Optional[float] = None


class PlayerGameLogResponse(BaseModel):
    """Envelope for a player's game log."""

    player_id: str
    season: int
    scoring_format: str
    game_log: List[PlayerGameLogEntry]


class AvailableSeason(BaseModel):
    """Summary of an available season."""

    season: int
    game_count: int
    has_player_stats: bool


class SeasonsResponse(BaseModel):
    """Envelope for list of available seasons."""

    seasons: List[AvailableSeason]


# ---------------------------------------------------------------------------
# Player projection-history (projected vs actual overlay)
# ---------------------------------------------------------------------------


class PlayerProjectionHistoryWeek(BaseModel):
    """One week's projected vs actual fantasy points for a player.

    Either value may be ``None`` -- a week can have a projection with no
    actual yet (future/unplayed), or an actual with no projection on record
    (e.g. a week our Gold pipeline didn't publish). The frontend decides how
    to render a missing side (e.g. gap in the overlay line).
    """

    week: int
    projected_points: Optional[float] = None
    actual_points: Optional[float] = None
    projected_floor: Optional[float] = None
    projected_ceiling: Optional[float] = None


class PlayerProjectionHistoryResponse(BaseModel):
    """Envelope for GET /api/players/{player_id}/projection-history."""

    player_id: str
    player_name: Optional[str] = None
    team: Optional[str] = None
    position: Optional[str] = None
    season: int
    scoring_format: str
    weeks: List[PlayerProjectionHistoryWeek] = Field(default_factory=list)
    reason: Optional[str] = Field(
        None,
        description=(
            "Set when `weeks` is empty because no archived Gold projections "
            "or Bronze actuals exist for this season at all (e.g. a season "
            "the pipeline hasn't run yet). Null on a normal response."
        ),
    )


# ---------------------------------------------------------------------------
# News / Sentiment models
# ---------------------------------------------------------------------------


class NewsItem(BaseModel):
    """A single news article or report associated with a player."""

    doc_id: Optional[str] = None
    title: Optional[str] = None
    source: str = Field(..., description="rss_espn / sleeper / rss_nfl / etc.")
    url: Optional[str] = None
    published_at: Optional[str] = None
    sentiment: Optional[float] = Field(None, description="Sentiment score in [-1, 1]")
    category: Optional[str] = Field(None, description="injury / usage / trade / etc.")
    player_id: Optional[str] = None
    player_name: Optional[str] = None
    team: Optional[str] = None

    # Event flags extracted from the document
    is_ruled_out: bool = False
    is_inactive: bool = False
    is_questionable: bool = False
    is_suspended: bool = False
    is_returning: bool = False

    body_snippet: Optional[str] = Field(
        None, description="First 200 chars of body text"
    )

    # Plan 61-05: human-readable event labels derived from the Silver events
    # dict. Empty list when the document has no rule-extracted events.
    event_flags: List[str] = Field(
        default_factory=list,
        description="Human-readable event labels (e.g. Questionable, Returning)",
    )

    # Plan 61-06 placeholder: LLM-enriched summary, populated only when the
    # optional Haiku enrichment step is enabled (D-04). Null otherwise.
    summary: Optional[str] = Field(
        None, description="Optional LLM-generated 1-sentence summary"
    )

    # Phase 72 EVT-02: subject attribution surface. Per CONTEXT Phase 72
    # Schema Note, NewsItem adds EXACTLY these two top-level fields. The 7
    # new draft-season flags (is_drafted, is_rumored_destination, etc.)
    # surface ONLY via the existing event_flags: List[str] field — no new
    # top-level boolean fields are introduced.
    subject_type: Optional[Literal["player", "coach", "team", "reporter"]] = Field(
        "player",
        description="Who/what the article is about (default 'player')",
    )
    team_abbr: Optional[str] = Field(
        None,
        description="3-letter team code when subject is a coach/team/reporter",
    )


class TopStory(NewsItem):
    """A NewsItem ranked for the trailing-window Top Stories list.

    ``story_score`` = |sentiment| × confidence + event-flag weight with a
    mild recency decay (see ``news_service._story_score``).
    """

    story_score: float = 0.0


class TopStoriesResponse(BaseModel):
    """Response envelope for GET /api/news/top-stories."""

    window: Literal["day", "week", "month"]
    as_of: str
    story_count: int
    stories: List[TopStory]


class TrendingAdd(BaseModel):
    """One player from Sleeper's trending adds."""

    player_id: Optional[str] = None  # GSIS; None when the name did not resolve
    player_name: str
    team: Optional[str] = None
    position: Optional[str] = None
    adds: int


class MostAddedResponse(BaseModel):
    """Response envelope for GET /api/news/most-added.

    The list is partial: ingestion keeps skill players and kickers only.
    """

    source: Literal["sleeper"] = "sleeper"
    lookback_hours: int = 24
    fetched_at: Optional[str] = None
    players: List[TrendingAdd]


class SentimentRankingEntry(BaseModel):
    """One player's aggregated sentiment over a trailing window."""

    player_id: Optional[str] = None
    player_name: str
    team: Optional[str] = None
    doc_count: int
    avg_sentiment: float = Field(
        ..., description="Confidence-weighted mean sentiment in [-1, 1]"
    )
    label: Literal["bullish", "bearish", "neutral"]
    latest_headline: Optional[str] = None
    latest_published_at: Optional[str] = None
    event_flags: List[str] = Field(default_factory=list)


class SentimentRankingsResponse(BaseModel):
    """Response envelope for GET /api/news/sentiment-rankings."""

    window: Literal["day", "week", "month"]
    as_of: str
    player_count: int
    risers: List[SentimentRankingEntry]
    fallers: List[SentimentRankingEntry]


class TeamEvents(BaseModel):
    """Aggregated per-team event counts used by the NEWS-03 density grid.

    Counts are derived from the structured event flags emitted by the
    rule-extractor (Plan 61-02). ``sentiment_label`` is a discrete bucket
    (``bullish``/``bearish``/``neutral``) — NOT a continuous score per D-03.
    """

    team: str = Field(..., description="3-letter team abbreviation")
    negative_event_count: int = Field(
        0,
        description=(
            "Bearish events: ruled_out, inactive, suspended, usage_drop, "
            "weather_risk, released"
        ),
    )
    positive_event_count: int = Field(
        0,
        description="Bullish events: returning, activated, usage_boost, signed",
    )
    neutral_event_count: int = Field(
        0, description="Neutral events: traded, questionable"
    )
    total_articles: int = Field(
        0, description="Total article/signal count contributing to this team"
    )
    sentiment_label: str = Field("neutral", description="bullish / bearish / neutral")
    top_events: List[str] = Field(
        default_factory=list,
        description="Human-readable summary of the 3 loudest events",
    )

    # Phase 72 EVT-02: non-player rollup counts populated by
    # team_weekly._load_non_player_counts. Reporter items are NEVER counted
    # here — they go to the separate non_player_news Silver channel.
    coach_news_count: int = Field(
        0, description="Coach-related news items rolled up to this team"
    )
    team_news_count: int = Field(
        0, description="Team-level news items (schedule, stadium, ownership)"
    )
    staff_news_count: int = Field(
        0, description="Staff news (placeholder for future GM/exec items)"
    )


class PlayerEventBadges(BaseModel):
    """Rule-extracted event badges for a single player (NEWS-04).

    Badges are deduplicated and sorted by occurrence count descending so
    the UI can render the most-mentioned event first. ``overall_label`` is
    a discrete bucket (D-03) — never a numerical sentiment score.
    """

    player_id: str
    badges: List[str] = Field(
        default_factory=list,
        description="Unique human-readable event labels, most frequent first",
    )
    overall_label: str = Field("neutral", description="bullish / bearish / neutral")
    article_count: int = Field(
        0, description="Number of Silver signal records for this player"
    )
    most_recent_article: Optional[NewsItem] = None


class Alert(BaseModel):
    """Active alert for a player — ruled out, inactive, or major sentiment shift."""

    player_id: str
    player_name: str
    team: Optional[str] = None
    position: Optional[str] = None
    alert_type: str = Field(
        ...,
        description="ruled_out / inactive / questionable / suspended / major_negative / major_positive",
    )
    sentiment_multiplier: Optional[float] = None
    latest_signal_at: Optional[str] = None
    doc_count: Optional[int] = None


class PlayerSentiment(BaseModel):
    """Aggregated weekly sentiment features for a single player."""

    player_id: str
    player_name: str
    season: int
    week: int
    sentiment_multiplier: float
    sentiment_score_avg: Optional[float] = None
    doc_count: int = 0
    is_ruled_out: bool = False
    is_inactive: bool = False
    is_questionable: bool = False
    is_suspended: bool = False
    is_returning: bool = False
    latest_signal_at: Optional[str] = None
    signal_staleness_hours: Optional[float] = None


class TeamSentiment(BaseModel):
    """Aggregated weekly sentiment summary for a single team."""

    team: str
    season: int
    week: int
    sentiment_score: float = 0.0
    sentiment_label: str = Field("neutral", description="positive / neutral / negative")
    signal_count: int = 0
    sentiment_multiplier: float = 1.0


# ---------------------------------------------------------------------------
# Draft models
# ---------------------------------------------------------------------------


class DraftPlayer(BaseModel):
    """A player on the draft board.

    ``projected_points``/``vorp`` are ``None`` (never NaN) for positions our
    model doesn't project — DST is ADP-only today — so the row still appears
    on the board, ranked by ADP, without crashing JSON serialization.
    """

    player_id: str
    player_name: str
    position: str
    team: Optional[str] = None
    projected_points: Optional[float] = None
    model_rank: int
    adp_rank: Optional[float] = None
    adp_diff: Optional[float] = None
    adp_stdev: Optional[float] = Field(
        None,
        description=(
            "Real-ADP standard deviation from the FFC/ESPN source CSV "
            "(src/adp_sources.py); None for the legacy sleeper_rank source"
        ),
    )
    value_tier: str = "fair_value"
    vorp: Optional[float] = None
    tier: Optional[int] = Field(
        None,
        description=(
            "Positional tier (1 = best), split at natural point-value gaps "
            "within the player's position. None when points are unavailable "
            "(e.g. DST) or the board hasn't computed tiers."
        ),
    )
    floor: Optional[float] = Field(
        None,
        description=(
            "Season-points floor. From the projection source's own quantile "
            "bands when present, else a documented in-repo proxy (the same "
            "per-position multiplier band src.projection_engine's "
            "add_floor_ceiling() falls back to when no quantile model is "
            "available), applied to projected_points. None when neither "
            "exists (e.g. DST, which has no projected_points at all)."
        ),
    )
    ceiling: Optional[float] = Field(
        None, description="Season-points ceiling -- see `floor` for provenance."
    )


class DraftBoardEntry(BaseModel):
    """Advisor-facing board entry.

    Simplified view used by the AI chat tool ``getDraftBoard`` (see
    ``web/frontend/src/app/api/chat/route.ts``). Mirrors :class:`DraftPlayer`
    but exposes the advisor-friendly ``adp`` / ``bye_week`` field names.

    ``projected_points``/``vorp`` are ``None`` for positions our model
    doesn't project (e.g. DST) — see :class:`DraftPlayer`.
    """

    player_id: str
    player_name: str
    position: str
    team: Optional[str] = None
    projected_points: Optional[float] = None
    adp: Optional[float] = None
    adp_stdev: Optional[float] = Field(
        None,
        description="Real-ADP standard deviation, when the source CSV carries it",
    )
    vorp: Optional[float] = None
    value_tier: str = "fair_value"
    bye_week: Optional[int] = None
    tier: Optional[int] = None
    floor: Optional[float] = Field(
        None, description="Season-points floor -- see DraftPlayer.floor for provenance"
    )
    ceiling: Optional[float] = Field(None, description="Season-points ceiling")


class RosterRisk(BaseModel):
    """Aggregate floor/ceiling exposure of the user's drafted roster.

    ``volatility_index`` is the mean of ``(ceiling - floor) / projected``
    across rostered players that carry bands -- higher means a boomier,
    riskier roster construction. ``None`` when no rostered player has bands.
    """

    floor_sum: float
    ceiling_sum: float
    projected_sum: float
    volatility_index: Optional[float] = None


class AdpBoardResponse(BaseModel):
    """Stateless ADP rankings board (``GET /api/draft/adp-board``).

    Same per-player schema as the draft board's ``players`` list (our
    model_rank, ADP, adp_diff, VORP, tier) but computed on the full pre-draft
    pool with NO session created — the public ADP page reads it directly.
    """

    players: List[DraftPlayer]
    scoring_format: str
    season: int
    adp_source: Optional[str] = None
    count: int


class DraftBoardResponse(BaseModel):
    """Full draft board state.

    Carries two player views for backward compatibility:

    * ``players`` — legacy full-schema list consumed by the draft page
      (``web/frontend/src/features/draft/components/draft-tool-view.tsx``).
    * ``board`` — simplified list consumed by the AI advisor tool
      (``getDraftBoard`` in ``web/frontend/src/app/api/chat/route.ts``).

    Both lists reference the same available-player set; they only differ in
    field-name aliases (``adp_rank`` vs ``adp``) and the presence of
    ``bye_week``.
    """

    session_id: str
    players: List[DraftPlayer]
    board: List[DraftBoardEntry] = []
    my_roster: List[DraftPlayer]
    picks_taken: int
    my_pick_count: int
    remaining_needs: dict
    scoring_format: str
    roster_format: str
    n_teams: int
    adp_source: Optional[str] = Field(
        None,
        description=(
            "ADP source used for the value-score merge (ffc/espn); None when "
            "no per-source ADP file was requested (adp_latest.csv fallback)."
        ),
    )
    strategy: str = Field(
        "balanced",
        description=(
            "Draft strategy used to order `players`/`board` (floor/balanced/"
            "ceiling), set at session creation via the `strategy` query param. "
            "floor/ceiling only actually re-rank when the pool carries "
            "floor/ceiling bands; balanced is the legacy model_rank order."
        ),
    )
    roster_risk: Optional[RosterRisk] = Field(
        None,
        description=(
            "Aggregate floor/ceiling exposure of the user's drafted roster. "
            "None when the roster is empty or none of its players carry "
            "floor/ceiling bands."
        ),
    )


class DraftPickRequest(BaseModel):
    """Request to record a draft pick."""

    session_id: str
    player_id: str
    by_me: bool = True


class DraftPickResponse(BaseModel):
    """Response after a pick is recorded."""

    success: bool
    player: Optional[DraftPlayer] = None
    message: str = ""


class DraftRecommendation(BaseModel):
    """A recommended draft pick.

    ``projected_points``/``vorp`` are ``None`` for positions our model
    doesn't project (e.g. DST) — see :class:`DraftPlayer`.
    """

    player_id: str
    player_name: str
    position: str
    team: Optional[str] = None
    projected_points: Optional[float] = None
    model_rank: int
    vorp: Optional[float] = None
    recommendation_score: float
    gone_probability: Optional[float] = Field(
        None,
        description=(
            "Probability this player is drafted before the user's next pick "
            "(Phi((next_pick - adp) / sigma)). None when the player has no "
            "ADP or the user's next pick number can't be determined."
        ),
    )
    wait_cost: Optional[float] = Field(
        None,
        description=(
            "This player's position's wait_cost (see PositionWait) -- how "
            "much expected best-available VORP is lost at this position by "
            "waiting one pick. None when it couldn't be computed (no next "
            "pick number, or the position has no vorp/adp-eligible pool)."
        ),
    )


class PositionWait(BaseModel):
    """Cost-of-waiting for one position: expected drop in best-available VORP
    between the current pick and the user's next pick.

    ``expected_best_next_vorp`` is a probability-weighted expectation over
    the position's whole candidate pool (see
    :func:`src.draft_availability.expected_best_vorp_at_pick`), not just the
    single current top player -- it accounts for the chance any given
    candidate is drafted by someone else before the user is back on the
    clock.
    """

    position: str
    best_now_vorp: float
    expected_best_next_vorp: float
    wait_cost: float = Field(
        ..., description="best_now_vorp - expected_best_next_vorp, rounded 1dp"
    )


class DraftRecommendationsResponse(BaseModel):
    """Recommendations for current draft position."""

    recommendations: List[DraftRecommendation]
    reasoning: str
    remaining_needs: dict
    position_wait: List[PositionWait] = Field(
        default_factory=list,
        description=(
            "Per-position cost of waiting one pick, computed at the user's "
            "next pick number. Empty when the next pick number can't be "
            "determined (no user_pick / no mock-draft slot)."
        ),
    )


class LiveDraftRecommendation(DraftRecommendation):
    """A recommendation during a live draft, with roster-fit + stack context.

    Extends :class:`DraftRecommendation` with the "why" a live draft needs:
    the positional need it fills, any correlation-stack note (UC3), and the
    ADP context ("falling to you") that makes a pick feel like a steal.
    """

    fills_need: bool = False
    stack_note: str = ""
    adp_rank: Optional[int] = Field(
        None, description="Consensus ADP rank, when the ADP join matched"
    )
    adp_diff: Optional[int] = Field(
        None,
        description=(
            "adp_rank - model_rank; positive = our board likes this player "
            "more than the market (undervalued / falling)"
        ),
    )


class LiveDraftKeyMoment(BaseModel):
    """A noteworthy draft event the co-pilot surfaces in the ticker.

    Mirrors :class:`live_draft_engine.KeyMoment` — steals, reaches,
    positional runs, value drops, and pick grades.
    """

    kind: str
    pick_no: int
    player: str
    detail: str


class LiveDraftResponse(BaseModel):
    """Live-synced draft state driven by our roster-aware recommendation engine.

    Everything the draft tool needs to render a live draft without the user
    manually mirroring picks: the picks read straight from the platform, the
    user's drafted roster, remaining positional needs, and *our* engine's
    recommendation for the user's next pick.
    """

    draft_id: str
    status: str
    n_teams: int
    picks_made: int
    my_slot: Optional[int] = None
    on_the_clock_slot: Optional[int] = None
    is_my_turn: bool = False
    picks_until_my_turn: Optional[int] = None
    my_next_pick_no: Optional[int] = Field(
        None, description="Overall pick number of the user's next selection"
    )
    my_roster: List[DraftPlayer]
    remaining_needs: dict
    recommendations: List[LiveDraftRecommendation]
    reasoning: str
    key_moments: List[LiveDraftKeyMoment] = Field(
        default_factory=list,
        description="Recent steals / reaches / positional runs, newest first",
    )
    unmatched_count: int = 0
    platform: str = Field(
        "sleeper", description="Draft platform serving the live state"
    )


class DraftSyncLogRequest(BaseModel):
    """Paste-sync: apply a pasted draft-room pick log to a board session.

    The better-than-mirror-mode path for ESPN (no live API): the user copies
    the draft room's pick-history text and pastes it here; every recognized
    pick is applied to the session board in paste order.
    """

    session_id: str
    text: str = Field(..., max_length=100_000, description="Pasted pick log")
    my_slot: Optional[int] = Field(
        None,
        ge=1,
        le=20,
        description=(
            "User's snake-draft slot; when given, applied picks landing on "
            "this slot are recorded as the user's own"
        ),
    )


class DraftSyncLogResponse(BaseModel):
    """Result of a paste-sync application."""

    matched: int = Field(0, description="Lines that resolved to a known player")
    applied: int = Field(0, description="Picks newly applied to the board")
    already_drafted: int = Field(
        0, description="Recognized players that were already off the board"
    )
    my_picks_applied: int = Field(
        0, description="Applied picks attributed to the user's slot"
    )
    unmatched_lines: List[str] = Field(
        default_factory=list,
        description="Sample of lines no known player matched (truncated)",
    )
    unmatched_count: int = Field(
        0, description="True total of unmatched lines, before truncation"
    )
    picks_taken: int = Field(0, description="Total picks on the board after sync")


class MockDraftStartRequest(BaseModel):
    """Request to start a mock draft.

    ``platform`` (espn/sleeper/yahoo/custom, see ``PLATFORM_PRESETS`` in
    ``src/config.py``) supplies defaults for any of ``scoring``/
    ``roster_format`` the caller leaves at their own field default — pass
    the platform's own values explicitly to opt out per-field.
    """

    scoring: Optional[str] = None
    roster_format: Optional[str] = None
    n_teams: int = 12
    user_pick: int = 1
    season: int = 2026
    platform: Optional[str] = Field(
        None, description="espn / sleeper / yahoo / custom — see /draft/platforms"
    )
    adp_source: Optional[str] = Field(
        None,
        description=(
            "ADP source for the value-score merge (ffc/espn); defaults from "
            "the platform preset when platform is set and this is omitted."
        ),
    )
    strategy: Optional[str] = Field(
        None,
        pattern="^(floor|balanced|ceiling)$",
        description=(
            "Draft strategy (floor/balanced/ceiling); defaults to balanced. "
            "See DraftBoardResponse.strategy."
        ),
    )


class MockDraftStartResponse(BaseModel):
    """Response after starting a mock draft."""

    session_id: str
    message: str


class MockDraftPickRequest(BaseModel):
    """Request to advance one pick in mock draft."""

    session_id: str


class MockDraftPickResponse(BaseModel):
    """Response after advancing a mock draft pick."""

    pick_number: int
    round_number: int
    is_user_turn: bool
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    is_complete: bool = False
    draft_grade: Optional[str] = None
    total_pts: Optional[float] = None
    total_vorp: Optional[float] = None


class AdpPlayer(BaseModel):
    """A player's ADP entry."""

    player_name: str
    position: str
    team: Optional[str] = None
    adp_rank: float
    stdev: Optional[float] = Field(
        None,
        description=(
            "ADP standard deviation, when the source CSV carries it "
            "(FFC/ESPN real-ADP sources; absent for legacy sleeper_rank)"
        ),
    )


class AdpResponse(BaseModel):
    """Latest ADP data."""

    players: List[AdpPlayer]
    source: str
    updated_at: Optional[str] = None


# ---------------------------------------------------------------------------
# Platform presets (v8.3 draft-tool upgrade)
# ---------------------------------------------------------------------------


class PlatformPreset(BaseModel):
    """Platform-faithful draft-session defaults for one platform.

    Mirrors one entry of ``src/config.py::PLATFORM_PRESETS``, with
    ``roster_format`` resolved to its ``ROSTER_CONFIGS`` key and
    ``roster_slots`` expanded to the actual slot-count dict so callers don't
    need a second lookup.
    """

    scoring_format: Optional[str] = None
    roster_format: Optional[str] = None
    rounds: Optional[int] = None
    timer_seconds: Optional[int] = None
    adp_source: Optional[str] = None
    roster_slots: Dict[str, int] = Field(default_factory=dict)


class PlatformPresetsResponse(BaseModel):
    """Response for GET /api/draft/platforms."""

    platforms: Dict[str, PlatformPreset]


# ---------------------------------------------------------------------------
# Draft engine: post-draft report with receipts + undo (new)
# ---------------------------------------------------------------------------


class MockDraftReportAlternative(BaseModel):
    """The highest-VORP player still available at the time of a user pick."""

    player_name: str
    vorp: Optional[float] = None


class MockDraftReportPick(BaseModel):
    """One of the user's picks in a completed/in-progress mock draft, with
    receipts: what else was on the board, and how the pick compares to ADP.
    """

    round: int
    overall_pick: int
    player_name: str
    position: str
    projected_points: Optional[float] = None
    vorp: Optional[float] = None
    adp_rank: Optional[float] = None
    adp_delta: Optional[float] = Field(
        None,
        description=(
            "overall_pick - adp_rank. Positive means the player fell past "
            "their ADP (a steal); negative means you reached for them ahead "
            "of ADP. None when the player has no ADP."
        ),
    )
    best_alternative: Optional[MockDraftReportAlternative] = Field(
        None,
        description=(
            "Highest-VORP player still available at the moment of this pick "
            "(per the recorded pick sequence). None if nobody else with a "
            "VORP was available."
        ),
    )
    vorp_delta: Optional[float] = Field(
        None,
        description="This pick's vorp - best_alternative's vorp.",
    )


class MockDraftReportSummary(BaseModel):
    """Whole-draft summary for the user's roster."""

    total_projected: float
    total_vorp: float
    floor_sum: Optional[float] = None
    ceiling_sum: Optional[float] = None
    letter_grade: str = Field(
        ...,
        description="Reuses src.draft_optimizer._pick_grade -- single source of truth",
    )
    grade_notes: List[str] = Field(default_factory=list)


class MockDraftReportResponse(BaseModel):
    """Response for GET /api/draft/mock/report."""

    session_id: str
    picks: List[MockDraftReportPick]
    summary: MockDraftReportSummary


class DraftUndoRequest(BaseModel):
    """Request to undo the most recent pick on a manual board session."""

    session_id: str


class DraftUndoResponse(BaseModel):
    """Response after undoing a manual-board pick."""

    success: bool
    player: Optional[DraftPlayer] = None
    message: str = ""


class MockDraftUndoRequest(BaseModel):
    """Request to undo back to before the user's most recent mock-draft pick."""

    session_id: str


class MockDraftUndoResponse(BaseModel):
    """Response after undoing a mock-draft pick.

    Reverts the user's last pick AND every bot pick made after it, putting
    the user back on the clock at ``pick_number``.
    """

    success: bool
    pick_number: int = Field(..., description="Picks remaining on the board after undo")
    message: str = ""


# ---------------------------------------------------------------------------
# Teams / Roster / Current-Week models (Phase 64)
# ---------------------------------------------------------------------------


class CurrentWeekResponse(BaseModel):
    """Current NFL (season, week) pair derived from today's date and the latest
    local schedule parquet.

    ``source`` values:
      * ``'schedule'`` — today's date falls inside a ``gameday .. gameday + 6 days``
        window on a real schedule row.
      * ``'projections-fallback'`` — offseason path; no live game window matched, so
        the endpoint anchored to the latest (season, week) that has Gold projections
        available, ensuring downstream UIs land on a renderable slice.
      * ``'fallback'`` — last-resort path; returned the max (season, week) found in
        the schedule data lake when no projections exist anywhere.
    """

    season: int = Field(..., ge=2016, le=2030)
    week: int = Field(..., ge=1, le=22)
    source: Literal["schedule", "projections-fallback", "fallback"]


class RosterPlayer(BaseModel):
    """One row in a team's roster/starter response.

    ``slot_hint`` is a display-layer assignment (QB1/RB1/WR1/LT/RT/DE1/CB1/...) computed
    from snap_pct_* descending within the same depth_chart_position group. Entries
    outside the top-N per group carry ``slot_hint=None``.
    """

    player_id: str
    player_name: str
    team: str
    position: str
    depth_chart_position: Optional[str] = None
    jersey_number: Optional[int] = None
    status: str
    snap_pct_offense: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    snap_pct_defense: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    injury_status: Optional[str] = None
    slot_hint: Optional[str] = None
    madden_rating: Optional[int] = Field(
        default=None,
        ge=50,
        le=99,
        description=(
            "Per-player Madden-style rating (50-99) from PFR seasonal defense "
            "stats percentiles (see player_rating_service). None when the "
            "player has no rated production (rookies, offense, specialists)."
        ),
    )
    rating_detail: Optional[str] = Field(
        default=None,
        description="Human-readable stat basis for madden_rating (tooltip copy).",
    )


class TeamRosterResponse(BaseModel):
    """Response envelope for GET /api/teams/{team}/roster."""

    team: str
    season: int
    week: int
    side: Literal["offense", "defense", "all"]
    fallback: bool = False
    fallback_season: Optional[int] = None
    roster: List[RosterPlayer]
    defaulted: bool = Field(
        default=False,
        description=(
            "True when season/week were not supplied and the service resolved them "
            "from the latest schedule/roster parquet. Distinct from ``fallback`` which "
            "indicates a different season's roster was served: an older one when the "
            "requested season had no roster data (walk-back), or — preseason only — "
            "the upcoming season's roster in place of last season's final week "
            "(forward-walk, so the field view shows current teams)."
        ),
    )
    live_source: bool = Field(
        default=False,
        description=(
            "True when Sleeper-sourced live roster corrections (from "
            "``data/bronze/players/rosters_live/``) overrode at least one team or "
            "position in this response. Indicates the refresh_rosters.py daily "
            "cron is doing its job (phase 67 / v7.0)."
        ),
    )


class TeamMatchupResponse(BaseModel):
    """Response envelope for GET /api/teams/{team}/matchup.

    Resolves a team's opponent for a week from the Bronze schedule parquet —
    available as soon as the league publishes the schedule (May), months
    before model predictions exist. ``spread_line``/``total_line`` are the
    schedule's Vegas lines (nflverse convention: positive spread = home team
    favored). ``is_bye=True`` (with ``opponent=None``) when the team has no
    game that week.
    """

    team: str
    season: int
    week: int
    opponent: Optional[str] = None
    is_home: Optional[bool] = None
    home_team: Optional[str] = None
    away_team: Optional[str] = None
    game_id: Optional[str] = None
    gameday: Optional[str] = None
    gametime: Optional[str] = None
    spread_line: Optional[float] = None
    total_line: Optional[float] = None
    is_bye: bool = False
    fallback: bool = False
    fallback_season: Optional[int] = None


# ---------------------------------------------------------------------------
# Defense metrics (phase 64-03)
# ---------------------------------------------------------------------------


class PositionalDefenseRank(BaseModel):
    """Defensive rank against a single offensive position.

    All four positions (QB/RB/WR/TE) are always returned for a team-week. If a
    position is missing from the week's silver data, ``avg_pts_allowed`` and
    ``rank`` are ``None`` and ``rating`` defaults to the league-median 72.
    """

    position: Literal["QB", "RB", "WR", "TE"]
    avg_pts_allowed: Optional[float] = None
    rank: Optional[int] = Field(default=None, ge=1, le=32)
    rating: int = Field(..., ge=50, le=99)


class TeamDefenseMetricsResponse(BaseModel):
    """Response envelope for GET /api/teams/{team}/defense-metrics.

    Every numeric field traces to a silver parquet column — no hardcoded
    placeholders. ``overall_def_rating`` is derived from ``def_sos_rank`` via
    ``round((1 - (rank - 1) / 31) * 49 + 50)`` (rank 1 → 99, rank 32 → 50).
    When ``def_sos_rank`` is NaN (e.g., week 1 before any prior aggregate) the
    rating defaults to the league-median 72 and the rank field is ``None``.
    """

    team: str
    season: int
    requested_week: int
    source_week: int
    fallback: bool = False
    fallback_season: Optional[int] = None
    overall_def_rating: int = Field(..., ge=50, le=99)
    def_sos_score: Optional[float] = None
    def_sos_rank: Optional[int] = Field(default=None, ge=1, le=32)
    adj_def_epa: Optional[float] = None
    positional: List[PositionalDefenseRank]


# ---------------------------------------------------------------------------
# League Sync models (Plan-3 League Sync)
# ---------------------------------------------------------------------------


class LeagueRosterPlayer(BaseModel):
    """A single player on a user's Sleeper roster with projection data."""

    sleeper_player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_season_points: Optional[float] = None
    vorp: Optional[float] = None


class ScoringDeltaBadge(BaseModel):
    """Human-readable description of how a league's scoring differs from standard PPR.

    Lets the UI show chips like '+1 TE premium' without parsing raw
    ``scoring_settings`` dicts.
    """

    key: str = Field(..., description="Sleeper scoring key, e.g. bonus_rec_te")
    label: str = Field(..., description="Human-readable label, e.g. 'TE +1.0 premium'")
    value: float


class LeagueOverviewResponse(BaseModel):
    """Response for GET /api/league/{league_id}/overview."""

    league_id: str
    league_name: str
    season: str
    status: Optional[str] = None
    total_rosters: Optional[int] = None
    roster_positions: List[str] = Field(default_factory=list)
    scoring_format_label: str = Field(
        ..., description="Human-readable scoring label, e.g. 'Full PPR (league)'"
    )
    scoring_deltas: List[ScoringDeltaBadge] = Field(
        default_factory=list,
        description="Key ways this league's scoring differs from standard half-PPR",
    )
    unmodeled_keys: List[str] = Field(
        default_factory=list,
        description="Scoring rules present but not modeled (first downs, fumbles, etc.)",
    )
    user_roster: List[LeagueRosterPlayer] = Field(default_factory=list)
    team_name: Optional[str] = Field(
        None,
        description=(
            "The requesting user's team name in this league "
            "(Sleeper league-users metadata); None when unset or no user_id given"
        ),
    )


class StarterSlot(BaseModel):
    """A single starting slot in the optimal lineup."""

    slot: str = Field(
        ..., description="Slot label, e.g. QB / RB / WR / TE / FLEX / SFLEX"
    )
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_season_points: Optional[float] = None


class RosterReportResponse(BaseModel):
    """Response for GET /api/league/{league_id}/roster-report."""

    league_id: str
    user_id: str
    roster_size: int
    roster_format: str
    starters: List[StarterSlot] = Field(default_factory=list)
    bench: List[LeagueRosterPlayer] = Field(default_factory=list)
    drop_candidates: List[dict] = Field(
        default_factory=list,
        description="Top-5 weakest bench players with player_name, value, and reason",
    )
    unmatched_player_ids: List[str] = Field(
        default_factory=list,
        description="Sleeper player_ids that had no matching projection row",
    )


class WaiverTarget(BaseModel):
    """A single free-agent waiver target ranked by league-scored projection.

    Season-horizon targets fill ``projected_season_points`` / ``vorp``;
    week-horizon targets fill ``projected_points`` / ``floor`` / ``ceiling``
    and the injury/bye flags. The fields of the other horizon stay ``None``.
    """

    sleeper_player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_season_points: Optional[float] = None
    vorp: Optional[float] = None
    projected_points: Optional[float] = Field(
        None, description="League-scored projected points for the week (week horizon)"
    )
    floor: Optional[float] = Field(None, description="Weekly floor (week horizon)")
    ceiling: Optional[float] = Field(None, description="Weekly ceiling (week horizon)")
    injury_status: Optional[str] = None
    is_bye_week: bool = False
    is_out: bool = False
    upgrades_over: Optional[str] = Field(
        None,
        description=(
            "Name of the starter this player beats at their position, "
            "or None when they add depth only"
        ),
    )
    upgrade_slot: Optional[str] = Field(
        None, description="Starting slot the upgrade applies to"
    )


class WaiversResponse(BaseModel):
    """Response for GET /api/league/{league_id}/waivers.

    ``horizon`` is the question answered: ``"week"`` (pick-ups for one NFL
    week, ranked by league-scored weekly projection — the same list My Week
    shows) or ``"season"`` (season-long research, ranked by preseason season
    points). ``mode`` follows My Week's convention: ``"weekly"`` /
    ``"season"`` when ``targets`` answers that horizon, ``"unavailable"`` when
    a weekly answer was asked for but the weekly board for the week is
    missing — then ``targets`` is empty (season numbers are never
    substituted), ``message`` explains why and ``retryable`` says whether
    trying again later may help.
    """

    league_id: str
    user_id: str
    horizon: str = Field("season", description="'week' or 'season'")
    mode: str = Field("season", description="'weekly', 'season' or 'unavailable'")
    season: Optional[int] = None
    week: Optional[int] = Field(
        None, description="NFL week the weekly list answers for (week horizon)"
    )
    position: Optional[str] = Field(
        None, description="Position filter applied before truncation, if any"
    )
    message: Optional[str] = Field(
        None, description="Human-readable explanation when mode == 'unavailable'"
    )
    unavailable_reason: Optional[str] = Field(
        None,
        description=(
            "'no_current_week', 'weekly_board_missing' or 'week_resolution_failed'"
        ),
    )
    retryable: bool = Field(
        False, description="True when retrying later may produce a weekly list"
    )
    roster_positions: List[str] = Field(default_factory=list)
    targets: List[WaiverTarget] = Field(default_factory=list)
    basis: Optional[DecisionBasis] = Field(
        None,
        description=(
            "Identity + provenance of the shared weekly result (week horizon); "
            "None for season research"
        ),
    )


# ---------------------------------------------------------------------------
# My Week models (weekly league command center)
# ---------------------------------------------------------------------------


class MyWeekPlayer(BaseModel):
    """A roster/waiver player scored for a single NFL week under league scoring."""

    sleeper_player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_points: Optional[float] = Field(
        None, description="League-scored projected points for the requested week"
    )
    floor: Optional[float] = Field(
        None, description="Projected floor for the week (scaled to league scoring)"
    )
    ceiling: Optional[float] = Field(
        None, description="Projected ceiling for the week (scaled to league scoring)"
    )
    injury_status: Optional[str] = Field(
        None, description="Injury designation, e.g. Active / Questionable / Out"
    )
    is_bye_week: bool = Field(False, description="True when the player is on bye")
    is_out: bool = Field(
        False,
        description="True for Out-tier designations (Out / IR / PUP / NFI / Sus)",
    )
    roster_slot: Optional[str] = Field(
        None,
        description=(
            "'taxi' or 'reserve' for a roster member on Sleeper's taxi squad or "
            "IR list: listed on the bench, never in a lineup. None when active."
        ),
    )


class MyWeekSlot(MyWeekPlayer):
    """A starting-lineup slot filled by the weekly optimal lineup."""

    slot: str = Field(
        ..., description="Slot label, e.g. QB / RB / WR / TE / FLEX / SFLEX"
    )


class MyWeekWaiverTarget(MyWeekPlayer):
    """A free agent ranked by league-scored weekly projection."""

    upgrades_over: Optional[str] = Field(
        None,
        description=(
            "Name of the starter this player would push out of the best "
            "weekly lineup, or None when nobody is pushed out (depth only, "
            "or he fills an empty starting slot: see upgrade_slot)"
        ),
    )
    upgrade_slot: Optional[str] = Field(
        None,
        description=(
            "Slot this player would start in after the lineup is "
            "re-optimised. Set with upgrades_over=None when he fills a "
            "starting slot the roster leaves empty; None when he would "
            "not start"
        ),
    )


class LineupChanges(BaseModel):
    """Current-vs-optimal lineup delta for the week."""

    to_start: List[MyWeekSlot] = Field(
        default_factory=list,
        description="Players in the optimal lineup not currently started",
    )
    to_bench: List[MyWeekPlayer] = Field(
        default_factory=list,
        description="Currently-started players who should be benched",
    )
    current_points: float = Field(
        ..., description="Projected points of the currently-set Sleeper lineup"
    )
    optimal_points: float = Field(
        ..., description="Projected points of the optimal lineup"
    )
    net_gain: float = Field(
        ..., description="optimal_points - current_points (0 when lineup is optimal)"
    )


class MyWeekResponse(BaseModel):
    """Response for GET /api/league/{league_id}/my-week.

    ``mode`` is ``"weekly"`` when weekly Gold projections exist for the
    resolved (season, week); ``"preseason"`` when they don't (offseason /
    pre-season), in which case ``message`` explains why and all lists are
    empty — the UI should point users at the season-long Roster Report.
    """

    league_id: str
    user_id: str
    season: int
    week: Optional[int] = Field(
        None, description="Resolved NFL week; None when no week could be resolved"
    )
    mode: str = Field(..., description="'weekly' or 'preseason'")
    message: Optional[str] = Field(
        None, description="Human-readable explanation when mode != 'weekly'"
    )
    scoring_format_label: str = ""
    roster_positions: List[str] = Field(default_factory=list)
    optimal_starters: List[MyWeekSlot] = Field(default_factory=list)
    bench: List[MyWeekPlayer] = Field(default_factory=list)
    changes: Optional[LineupChanges] = Field(
        None, description="Start/sit deltas vs the currently-set Sleeper lineup"
    )
    waiver_targets: List[MyWeekWaiverTarget] = Field(
        default_factory=list,
        description="Top unrostered players by league-scored weekly projection",
    )
    unmatched_player_ids: List[str] = Field(
        default_factory=list,
        description="Sleeper player_ids with no matching weekly projection row",
    )
    basis: Optional[DecisionBasis] = Field(
        None, description="Identity + provenance of the shared weekly result"
    )


# ---------------------------------------------------------------------------
# Draft-Prep models (League Sync pre-draft view)
# ---------------------------------------------------------------------------


class DraftInfo(BaseModel):
    """Draft metadata fetched from GET /v1/league/{id}/drafts.

    ``user_slot`` is the user's draft position (1-based) when ``draft_order``
    is set on the draft object — ``None`` when the commissioner hasn't locked
    picks yet (common before draft day).
    """

    draft_id: str
    status: str = Field(..., description="pre_draft / drafting / complete / paused")
    type: str = Field(..., description="snake / linear / auction")
    rounds: int = Field(..., ge=1)
    user_slot: Optional[int] = Field(
        None,
        description="User's draft slot (1-based), or None if draft_order not set",
    )


class KeeperCandidate(BaseModel):
    """A rostered player ranked for keeper-decision analysis.

    ``taxi_eligible`` is True when ``years_exp <= (taxi_years - 1)`` from
    league settings. When ``taxi_years`` is absent or zero, no player is
    taxi-eligible and the field is always ``False``.
    """

    sleeper_player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_season_points: Optional[float] = None
    taxi_eligible: bool = Field(
        False,
        description=(
            "True when years_exp <= taxi_years-1 per league settings "
            "(i.e. player can be placed on the taxi squad)"
        ),
    )


class BestAvailablePlayer(BaseModel):
    """An unrostered skill-position player ranked for draft-prep targeting.

    ``projection_rank`` is 1-based rank by ``projected_season_points`` among
    ALL unrostered skill-position players (regardless of ADP availability).
    ``adp_rank`` is the player's consensus ADP rank from ``data/adp_latest.csv``
    (joined on normalised name); ``None`` when the player has no ADP entry.
    ``value`` is ``adp_rank - projection_rank`` — positive means the market
    undervalues them relative to our model. ``None`` when ``adp_rank`` is absent.
    """

    sleeper_player_id: str
    player_name: Optional[str] = None
    position: Optional[str] = None
    team: Optional[str] = None
    projected_season_points: Optional[float] = None
    adp_rank: Optional[int] = None
    projection_rank: int = Field(..., ge=1)
    value: Optional[int] = Field(
        None,
        description="adp_rank - projection_rank; positive = market undervalues vs our model",
    )
    years_exp: Optional[int] = Field(
        None, description="Years of NFL experience from Sleeper registry (0 = rookie)"
    )


class LeagueDraftPrepResponse(BaseModel):
    """Response for GET /api/league/{league_id}/draft-prep.

    The four sections give a pre-draft league member everything they need:
    keeper decisions, draft info, best available targets, and a rookie-specific
    view (since our projections for rookies are conservative positional
    fallbacks — ADP is a better signal for them).
    """

    league_id: str
    user_id: str
    draft_info: Optional[DraftInfo] = Field(
        None,
        description="Active/upcoming draft metadata; None if no draft found for league",
    )
    keeper_candidates: List[KeeperCandidate] = Field(
        default_factory=list,
        description=(
            "User's current roster sorted by projected_season_points descending "
            "(empty when pre-draft rosters are blank)"
        ),
    )
    best_available: List[BestAvailablePlayer] = Field(
        default_factory=list,
        description="Top-30 unrostered players by league-scored projection + ADP annotation",
    )
    rookies: List[BestAvailablePlayer] = Field(
        default_factory=list,
        description=(
            "Subset of best_available where years_exp==0, re-sorted by adp_rank ascending. "
            "ADP is the right signal for rookies since our projections are positional fallbacks."
        ),
    )
    rookie_note: str = Field(
        "Rookie projections are conservative positional fallbacks — ADP reflects "
        "market consensus on playing time and role, which is more reliable for first-year players.",
        description="Explanation surfaced to the UI explaining why rookies are sorted by ADP",
    )


# ---------------------------------------------------------------------------
# Draft platform rooms: stack hints / sleepers / league draft intel (new)
# ---------------------------------------------------------------------------


class StackHint(BaseModel):
    """One correlation-network stack hint for a still-available player.

    ``kind`` is ``stack_bonus`` when the available player is positively
    correlated with a player already on the user's roster (rho >=
    ``src.draft_stacks.STACK_BONUS_RHO_MIN``), or
    ``shared_ceiling_warning`` when negatively correlated (rho <=
    ``src.draft_stacks.SHARED_CEILING_RHO_MAX``).
    """

    player_name: str
    position: str
    team: Optional[str] = None
    rostered_player_name: str
    rho: float
    n_games: int
    kind: str = Field(..., description="stack_bonus / shared_ceiling_warning")


class DraftStackHintsResponse(BaseModel):
    """Response for GET /api/draft/stack-hints."""

    hints: List[StackHint] = Field(default_factory=list)


class DraftSleeperRow(BaseModel):
    """One sleeper candidate: undervalued vs ADP and/or a UC1
    vacated-opportunity signal (see ``src.draft_sleepers``).
    """

    player_name: str
    position: str
    team: Optional[str] = None
    model_rank: Optional[int] = None
    adp_rank: Optional[float] = None
    adp_gap: Optional[float] = Field(
        None, description="adp_rank - model_rank; positive = model likes them more"
    )
    projected_points: Optional[float] = None
    reason: str = Field(
        ..., description="Human-readable explanation built only from real signals"
    )


class DraftSleepersResponse(BaseModel):
    """Response for GET /api/draft/sleepers."""

    sleepers: List[DraftSleeperRow] = Field(default_factory=list)


class ManagerTendencies(BaseModel):
    """One Sleeper manager's draft tendencies, derived from real pick data
    across their league-history chain (no historical ADP used).
    """

    first_round_by_season: Dict[str, Optional[str]] = Field(default_factory=dict)
    modal_first_round_position: Optional[str] = Field(
        None, description="Most common round-1 position across analyzed seasons"
    )
    opens_rb_rb_seasons: List[str] = Field(
        default_factory=list,
        description="Season labels where round 1 and round 2 were both RB",
    )
    wr_heavy_early_seasons: List[str] = Field(
        default_factory=list,
        description="Season labels with >= 2 WR picks in rounds 1-3",
    )
    position_counts_rounds_1_3: Dict[str, int] = Field(
        default_factory=dict,
        description="Position pick counts in rounds 1-3, summed across seasons",
    )
    early_position_shares: Dict[str, float] = Field(
        default_factory=dict,
        description="Share of rounds-1-3 picks at each position, across seasons",
    )
    qb_by_round_seasons: Dict[str, Optional[int]] = Field(
        default_factory=dict,
        description="Season -> round the manager's first QB was taken, or None",
    )


class DraftIntelManager(BaseModel):
    """One manager's identity + tendencies for GET /api/draft/intel."""

    user_id: str
    display_name: str
    team_name: Optional[str] = None
    tendencies: ManagerTendencies
    summary: List[str] = Field(
        default_factory=list, description="Human-readable tendency sentences"
    )


class DraftIntelResponse(BaseModel):
    """Response for GET /api/draft/intel."""

    league_id: str
    seasons_analyzed: int = 0
    managers: List[DraftIntelManager] = Field(default_factory=list)
