"""
FastAPI service for accessing published race data.

This service exposes race-data reads, analytics, and admin management endpoints
for the SmarterVote pipeline.

Note that the ``/races*`` read endpoints are *not* anonymous despite serving
published data: they carry ``Depends(verify_token)`` and require an Auth0 bearer
token or ``X-Admin-Key``. The genuinely public read path is the published JSON
bundled into the Cloudflare Pages build; an optional ``VITE_PUBLIC_DATA_URL``
can point at a dedicated static origin in the future. These endpoints exist for
the admin UI, the MCP tools, and operators.

Admin endpoints are split into routers:
    routers/queue.py         - queue management
    routers/runs.py          - run details and logs
    routers/races_admin/     - race record CRUD, drafts, publish, run history,
                               chamber forecasts (further split by concern; see
                               that package's docstring)
    routers/race_versions.py - archived race-version read/restore
    routers/pipeline.py      - pipeline and infrastructure cost metrics
"""

import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from typing import List

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

import sys
from pathlib import Path

from dotenv import load_dotenv

# Load local environment variables from root .env
if "pytest" not in sys.modules:
    for p in Path(__file__).resolve().parents:
        env_path = p / ".env"
        if env_path.exists():
            load_dotenv(dotenv_path=env_path)
            break

import schemas
from analytics_middleware import AnalyticsMiddleware
from analytics_store import AnalyticsStore
from auth import verify_token
from cloudflare_analytics import CloudflareAnalytics
from config import DATA_DIR, is_production
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from rate_limit import limiter, offload_rate_limit_check
from routers import geocode as geocode_router_module
from routers import officials as officials_router_module
from routers import payments as payments_router_module
from routers import pipeline as pipeline_router_module
from routers import queue as queue_router_module
from routers import race_versions as race_versions_router_module
from routers import races_admin as races_admin_router_module
from routers import research_program as research_program_router_module
from routers import results as results_router_module
from routers import runs as runs_router_module
from simple_publish_service import SimplePublishService
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.concurrency import run_in_threadpool

# Initialize simple publish service
publish_service = SimplePublishService(data_directory=DATA_DIR)


_ADMIN_API_KEY = os.getenv("ADMIN_API_KEY")
_http_bearer = HTTPBearer(auto_error=False)


async def _require_admin_access(
    credentials: HTTPAuthorizationCredentials | None = Depends(_http_bearer),
    x_admin_key: str = Header(default=""),
) -> None:
    """Dependency: authorize with bearer token OR legacy X-Admin-Key."""
    if _ADMIN_API_KEY:
        if x_admin_key:
            if secrets.compare_digest(x_admin_key, _ADMIN_API_KEY):
                return
            # Keep legacy semantics for key-auth callers when bearer token is absent.
            if credentials is None:
                raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Key")
        elif credentials is None:
            raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Key")

    # Fall back to Auth0 bearer auth used by the admin frontend.
    await verify_token(credentials)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.analytics = AnalyticsStore()
    app.state.cloudflare_analytics = CloudflareAnalytics()
    yield


def _is_production() -> bool:
    """True on the deployed service (see ``config.is_production``)."""
    return is_production()


def _env_flag(name: str) -> bool | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return value.strip().lower() in {"1", "true", "yes", "on"}


IS_PRODUCTION = _is_production()
# Interactive docs and the OpenAPI schema enumerate every admin route, so they
# are off in production unless API_DOCS_ENABLED=true opts back in.
_docs_flag = _env_flag("API_DOCS_ENABLED")
API_DOCS_ENABLED = (not IS_PRODUCTION) if _docs_flag is None else _docs_flag

# Initialize FastAPI app
app = FastAPI(
    title="SmarterVote Races API",
    lifespan=lifespan,
    docs_url="/docs" if API_DOCS_ENABLED else None,
    redoc_url="/redoc" if API_DOCS_ENABLED else None,
    openapi_url="/openapi.json" if API_DOCS_ENABLED else None,
)
app.state.limiter = limiter
app.state.publish_service = publish_service
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Analytics middleware - runs before CORS, records every tracked request
app.add_middleware(AnalyticsMiddleware)

# Enable CORS - token-authenticated reads + authenticated admin writes
origins = [
    "https://smarter.vote",
    "https://www.smarter.vote",
]
# Local dev servers may make credentialed calls only to a non-production API;
# any local process can claim these origins, so production never trusts them.
LOCAL_DEV_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
]
if not IS_PRODUCTION:
    origins.extend(LOCAL_DEV_ORIGINS)

# Cloudflare Pages preview deployments for *this* project only.
#
# This used to be `https://.*\.pages\.dev|https://.*\.workers\.dev`, which
# allowed every origin on two shared hosting platforms — anyone can deploy a
# site to pages.dev and get a matching origin. Paired with
# allow_credentials=True that is a standing invitation to make authenticated
# cross-origin calls against the admin API from an attacker-controlled page.
# Neither `workers.dev` nor any pages.dev host other than this project's is
# referenced anywhere in the repo, so the wildcard was never load-bearing.
#
# Pages serves previews at both `<project>.pages.dev` and
# `<branch-or-hash>.<project>.pages.dev`, so the optional leading label is
# required. The project name mirrors the deploy workflow's
# `vars.CLOUDFLARE_PROJECT_NAME || 'smartervote-web'` default and is overridable
# by env so renaming the Pages project does not need a code change.
_PAGES_PROJECT = os.getenv("CLOUDFLARE_PAGES_PROJECT", "smartervote-web").strip() or "smartervote-web"
_PAGES_PREVIEW_ORIGIN_REGEX = rf"https://([a-z0-9-]+\.)?{re.escape(_PAGES_PROJECT)}\.pages\.dev"

CORS_ALLOWED_METHODS = ["GET", "POST", "PUT", "DELETE", "OPTIONS"]
CORS_ALLOWED_HEADERS = ["Authorization", "Content-Type", "Accept"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=_PAGES_PREVIEW_ORIGIN_REGEX,
    allow_credentials=True,
    # Only what the SvelteKit app and admin UI send (web/src): GET/POST/PUT/DELETE
    # with Authorization and JSON bodies. Accept is CORS-safelisted. Non-browser
    # clients (MCP, scripts, Stripe webhooks) never preflight, so they are unaffected.
    allow_methods=CORS_ALLOWED_METHODS,
    allow_headers=CORS_ALLOWED_HEADERS,
)

# ---------------------------------------------------------------------------
# Admin routers
# ---------------------------------------------------------------------------
app.include_router(queue_router_module.router)
app.include_router(runs_router_module.router)
app.include_router(races_admin_router_module.router)
app.include_router(race_versions_router_module.router)
app.include_router(pipeline_router_module.router)
app.include_router(research_program_router_module.router)
app.include_router(results_router_module.router)
app.include_router(officials_router_module.router)

# ---------------------------------------------------------------------------
# Payment routers (public checkout + webhook)
# ---------------------------------------------------------------------------
app.include_router(payments_router_module.router)

# ---------------------------------------------------------------------------
# Public address geocoding proxy (My Ballot)
# ---------------------------------------------------------------------------
app.include_router(geocode_router_module.router)

# Internal pipeline bookkeeping that is never part of the public race record.
# It stays in GCS (the pipeline reads ``pipeline_state`` back from the
# published blob as its baseline) and in the admin ``/api/races/{id}/data``
# view; only public reads strip it.
PUBLIC_RACE_INTERNAL_FIELDS = ("pipeline_state", "agent_metrics", "run_audit")


def public_race_view(race_data: dict) -> dict:
    """Return a shallow copy of a race record without internal pipeline fields."""
    return {key: value for key, value in race_data.items() if key not in PUBLIC_RACE_INTERNAL_FIELDS}


# These race endpoints require Authorization (verify_token), so shared caches
# (CDNs, proxies) must never store or replay their responses.
_AUTHENTICATED_CACHE_CONTROL = "private, no-store"


# ---------------------------------------------------------------------------
# Health endpoints
# ---------------------------------------------------------------------------


# Build identifier of the running image (the deploy's app_version / git SHA),
# so a deploy can assert the new revision is the one serving traffic.
APP_VERSION = os.getenv("APP_VERSION", "").strip() or "unknown"


@app.get("/health", include_in_schema=False)
def health():
    """Liveness probe - always returns OK if the process is up."""
    return {"status": "ok", "version": APP_VERSION}


@app.get("/health/ready", include_in_schema=False)
def readiness():
    """Readiness probe - checks that the publish service can serve data."""
    races = publish_service.get_published_races()
    return {"ready": True, "race_count": len(races)}


@app.get("/races", response_model=List[str], dependencies=[Depends(verify_token)])
@limiter.limit("60/minute")
def list_races(request: Request, response: Response) -> List[str]:
    """List available race IDs."""
    response.headers["Cache-Control"] = _AUTHENTICATED_CACHE_CONTROL
    return publish_service.get_published_races()


@app.get("/races/summaries", response_model=List[schemas.RaceSummary], dependencies=[Depends(verify_token)])
@limiter.limit("30/minute")
def get_race_summaries(request: Request, response: Response) -> List[schemas.RaceSummary]:
    """Get summaries of all races for search and listing."""
    response.headers["Cache-Control"] = _AUTHENTICATED_CACHE_CONTROL
    return publish_service.get_race_summaries()


@app.get("/races/chamber_forecasts", dependencies=[Depends(verify_token)])
@limiter.limit("60/minute")
def get_chamber_forecasts(request: Request, response: Response):
    """Retrieve overall chamber-level forecasts (narratives) from GCS or local file."""
    data = publish_service.get_chamber_forecasts_data()
    if not data:
        raise HTTPException(status_code=404, detail="Chamber forecasts not found")
    response.headers["Cache-Control"] = _AUTHENTICATED_CACHE_CONTROL
    return data


@app.get("/races/{race_id}", dependencies=[Depends(verify_token)])
@limiter.limit("60/minute")
def get_race(request: Request, response: Response, race_id: str):
    """Retrieve race data by ID."""
    from request_models import validate_race_id

    validate_race_id(race_id)
    race_data = publish_service.get_race_data(race_id)
    if not race_data:
        raise HTTPException(status_code=404, detail="Race not found")
    response.headers["Cache-Control"] = _AUTHENTICATED_CACHE_CONTROL
    return public_race_view(race_data)


# ---------------------------------------------------------------------------
# Analytics endpoints (admin-key protected)
# ---------------------------------------------------------------------------


@app.post("/cache/clear")
@limiter.limit("10/minute")
def clear_cache(request: Request, response: Response, _auth: None = Depends(_require_admin_access)):
    """Clear the in-memory GCS response cache so the next request re-fetches fresh data.

    Call this after pushing new race data to GCS so the API reflects the update
    without waiting for the TTL to expire.
    """
    publish_service.clear_cache()
    return {"message": "Cache cleared", "cache_ttl_seconds": publish_service.cache_ttl}


@app.get("/analytics/overview", dependencies=[Depends(offload_rate_limit_check)])
@limiter.limit("20/minute")
async def analytics_overview(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
    _auth: None = Depends(_require_admin_access),
):
    """Summary stats: total requests, unique visitors, avg latency, error rate, timeseries."""
    return await request.app.state.analytics.get_overview(hours=hours)


@app.get("/analytics/traffic", dependencies=[Depends(offload_rate_limit_check)])
@limiter.limit("20/minute")
async def analytics_traffic(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
    _auth: None = Depends(_require_admin_access),
):
    """Static-site page views, visits, and dimensions from Cloudflare Web Analytics."""
    return await request.app.state.cloudflare_analytics.get_summary(hours=hours)


@app.get("/analytics/races", dependencies=[Depends(offload_rate_limit_check)])
@limiter.limit("20/minute")
async def analytics_races(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
    _auth: None = Depends(_require_admin_access),
):
    """Per-race request counts for the last *hours* hours."""
    stats = await request.app.state.analytics.get_race_stats(hours=hours)
    # Batch-load summaries once to avoid N+1 per-race lookups
    summaries = await run_in_threadpool(publish_service.get_race_summaries)
    summary_by_id = {s["id"]: s for s in summaries}
    for item in stats:
        # ``requests`` is the count for the caller-selected window. Keep the
        # legacy name for dashboard clients that still use the default 24h view.
        item["requests_24h"] = item["requests"]
        summary = summary_by_id.get(item["race_id"])
        item["updated_utc"] = summary.get("updated_utc") if summary else None
        item["title"] = summary.get("title") if summary else None
    return {"races": stats, "hours": hours}


@app.get("/analytics/timeseries", dependencies=[Depends(offload_rate_limit_check)])
@limiter.limit("20/minute")
async def analytics_timeseries(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
    bucket: int = Query(default=60, ge=5, le=360),
    _auth: None = Depends(_require_admin_access),
):
    """Bucketed request counts for charting. *bucket* is the bucket size in minutes."""
    return {
        "timeseries": await request.app.state.analytics.get_timeseries(hours=hours, bucket_minutes=bucket),
        "hours": hours,
        "bucket_minutes": bucket,
    }


if __name__ == "__main__":
    import uvicorn

    # Loopback by default for local runs; the container sets its bind address
    # in the Dockerfile CMD, and HOST=0.0.0.0 opts a local run into exposure.
    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8080")))
