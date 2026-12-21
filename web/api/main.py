"""
NFL Data Engineering API -- FastAPI application entry point.

Run locally with:
    uvicorn web.api.main:app --reload --host 0.0.0.0 --port 8000
"""

import hmac
import logging
import os
import traceback

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from .config import API_TITLE, API_VERSION, CORS_ORIGINS
from .db import check_health as db_health, is_db_enabled
from .models.schemas import HealthResponse, VersionResponse
from .routers import (
    draft,
    dynasty,
    espn,
    games,
    health_freshness,
    lineups,
    news,
    ops,
    players,
    predictions,
    projections,
    rankings,
    sleeper_user,
    teams,
    teams_defense,
    tools,
    weekly_report,
    yahoo,
)
from .routers import waiver_review  # P3 waiver review page

app = FastAPI(
    title=API_TITLE,
    version=API_VERSION,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

# ---------------------------------------------------------------------------
# CORS -- allow Next.js dev server and any configured origins
# ---------------------------------------------------------------------------
# Never send allow-credentials. Nothing cross-origin needs it: the browser
# reaches this API same-origin through the Vercel rewrite, and auth is the
# X-API-Key header. The HF Spaces proxy in front of prod echoes ANY Origin
# back as allow-origin on its own -- so a credentials header from us, even
# with an explicit origin list, combines into "any origin, with credentials"
# (seen live 2026-11-21).
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# API Key Authentication Middleware
# ---------------------------------------------------------------------------
API_KEY = os.getenv("API_KEY", "")

# Paths that skip authentication
_AUTH_EXEMPT_PATHS = {
    "/api/health",
    "/api/health/freshness",
    "/api/docs",
    "/api/openapi.json",
    # Read-only pipeline schedule/run-status surface (workflow names,
    # schedules, GH Actions run outcomes/URLs) — no secrets, no mutation.
    # The dashboard's embedded fetch() sends no X-API-Key, so it 401s once
    # API_KEY lockdown is enabled unless these are exempt.
    "/api/ops/dashboard",
    "/api/ops/pipeline-status",
}


@app.middleware("http")
async def api_key_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Validate X-API-Key header when API_KEY env var is set.

    - If API_KEY is not set (empty), all requests pass through (dev mode).
    - Health, docs, and OpenAPI endpoints are always exempt.
    """
    if API_KEY and request.url.path not in _AUTH_EXEMPT_PATHS:
        provided = request.headers.get("X-API-Key", "")
        if not hmac.compare_digest(provided.encode(), API_KEY.encode()):
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid or missing API key"},
            )
    response = await call_next(request)
    return response


# ---------------------------------------------------------------------------
# Global exception handler -- the response body stays generic: exception
# class names and messages can leak internal paths, query structure, and
# service names to clients. The full traceback (class, message, stack) is
# logged server-side; diagnose via the deployment's logs panel.
# ---------------------------------------------------------------------------
@app.exception_handler(Exception)
async def unhandled_exception_handler(  # type: ignore[no-untyped-def]
    request: Request, exc: Exception
):
    tb = traceback.format_exc()
    logger.error(
        "Unhandled exception on %s %s: %s\n%s",
        request.method,
        request.url.path,
        type(exc).__name__,
        tb,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal Server Error",
            "path": request.url.path,
        },
    )


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------
app.include_router(projections.router, prefix="/api")
app.include_router(predictions.router, prefix="/api")
app.include_router(players.router, prefix="/api")
app.include_router(lineups.router, prefix="/api")
app.include_router(games.router, prefix="/api")
app.include_router(news.router, prefix="/api")
app.include_router(draft.router, prefix="/api")
app.include_router(rankings.router, prefix="/api")
app.include_router(sleeper_user.router, prefix="/api")
app.include_router(sleeper_user.league_router, prefix="/api")
app.include_router(teams.router, prefix="/api")
app.include_router(teams_defense.router, prefix="/api")
app.include_router(health_freshness.router, prefix="/api")
app.include_router(ops.router, prefix="/api")
app.include_router(tools.router, prefix="/api")
app.include_router(espn.router, prefix="/api")
app.include_router(yahoo.router, prefix="/api")
app.include_router(dynasty.router, prefix="/api")
app.include_router(weekly_report.router, prefix="/api")
app.include_router(waiver_review.router, prefix="/api")


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.get("/api/health", response_model=HealthResponse, tags=["health"])
def health_check() -> HealthResponse:
    """Liveness probe.  Reports database status when DATABASE_URL is set.

    ``llm_enrichment_ready`` reflects whether ``ANTHROPIC_API_KEY`` is set in
    the runtime environment so the news extractor can run. The value is a
    bool; the key itself is never returned or logged (phase 66 / HOTFIX-01).
    """
    db_status = "connected" if is_db_enabled() and db_health() else "parquet_fallback"
    llm_ready = bool(os.environ.get("ANTHROPIC_API_KEY"))
    return HealthResponse(
        status="ok",
        version=API_VERSION,
        db_status=db_status,
        llm_enrichment_ready=llm_ready,
    )


@app.get("/api/version", response_model=VersionResponse, tags=["health"])
def version_info() -> VersionResponse:
    """Build and git metadata -- proves which code is actually deployed.

    ``git_sha`` is the FULL 40-character RAILWAY_GIT_COMMIT_SHA (no
    truncation) so Phase 84's asymmetry probe can do a clean equality
    check against the 40-char GITHUB_SHA from GitHub Actions
    (Phase 79 D-04).

    ``llm_enrichment_ready`` mirrors /api/health -- True when
    ANTHROPIC_API_KEY is set in the runtime environment. The value is
    a bool; the key itself is never returned or logged
    (Phase 66 / HOTFIX-01, applied here per Phase 79 D-05).

    The two diagnostic route flags
    (``has_team_events_route``, ``has_player_badges_route``) are
    retained from Phase 66 -- they proved their worth catching the
    v7.1 silent-freeze.
    """
    llm_ready = bool(os.environ.get("ANTHROPIC_API_KEY"))
    return VersionResponse(
        version=API_VERSION,
        git_sha=os.environ.get("RAILWAY_GIT_COMMIT_SHA", "unknown"),
        build_id=os.environ.get("RAILWAY_DEPLOYMENT_ID", "unknown"),
        deployed_at=os.environ.get("RAILWAY_GIT_COMMIT_TIMESTAMP", "unknown"),
        llm_enrichment_ready=llm_ready,
        has_team_events_route=any(
            getattr(r, "path", "") == "/team-events" for r in news.router.routes
        ),
        has_player_badges_route=any(
            "player-badges" in getattr(r, "path", "") for r in news.router.routes
        ),
    )
