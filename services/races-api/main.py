"""FastAPI service for published race data, analytics and admin management.

The ``/races*`` reads need an Auth0 bearer token or ``X-Admin-Key`` although the data is published: they
serve the admin UI, the MCP tools and operators. The public site reads static JSON.
"""

import logging
import os
import re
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
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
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

publish_service = SimplePublishService(data_directory=DATA_DIR)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.analytics = AnalyticsStore()
    app.state.cloudflare_analytics = CloudflareAnalytics()
    yield


def _env_flag(name: str) -> bool | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return value.strip().lower() in {"1", "true", "yes", "on"}


IS_PRODUCTION = is_production()
# Interactive docs and the OpenAPI schema enumerate every admin route, so they
# are off in production unless API_DOCS_ENABLED=true opts back in.
_docs_flag = _env_flag("API_DOCS_ENABLED")
API_DOCS_ENABLED = (not IS_PRODUCTION) if _docs_flag is None else _docs_flag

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

# Previews of this project only, at `<project>.pages.dev` and `<branch-or-hash>.<project>.pages.dev`. Never all
# of pages.dev: anyone can deploy there, and allow_credentials=True would let their page call the admin API.
_PAGES_PROJECT = os.getenv("CLOUDFLARE_PAGES_PROJECT", "smartervote-web").strip() or "smartervote-web"
_PAGES_PREVIEW_ORIGIN_REGEX = rf"https://([a-z0-9-]+\.)?{re.escape(_PAGES_PROJECT)}\.pages\.dev"

CORS_ALLOWED_METHODS = ["GET", "POST", "PUT", "DELETE", "OPTIONS"]
CORS_ALLOWED_HEADERS = ["Authorization", "Content-Type", "Accept"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=_PAGES_PREVIEW_ORIGIN_REGEX,
    allow_credentials=True,
    # What the web app sends. The MCP server, scripts and Stripe never preflight.
    allow_methods=CORS_ALLOWED_METHODS,
    allow_headers=CORS_ALLOWED_HEADERS,
)

app.include_router(queue_router_module.router)
app.include_router(runs_router_module.router)
app.include_router(races_admin_router_module.router)
app.include_router(race_versions_router_module.router)
app.include_router(pipeline_router_module.router)
app.include_router(research_program_router_module.router)
app.include_router(results_router_module.router)
app.include_router(officials_router_module.router)

app.include_router(payments_router_module.router)

app.include_router(geocode_router_module.router)

# Stripped from these reads only: the pipeline reads ``pipeline_state`` back from the published blob.
PUBLIC_RACE_INTERNAL_FIELDS = ("pipeline_state", "agent_metrics", "run_audit")


def public_race_view(race_data: dict) -> dict:
    """Return a shallow copy of a race record without internal pipeline fields."""
    return {key: value for key, value in race_data.items() if key not in PUBLIC_RACE_INTERNAL_FIELDS}


# Shared caches must not store responses that require Authorization.
_AUTHENTICATED_CACHE_CONTROL = "private, no-store"


# Set by the deploy, which checks /health to confirm the new revision is serving.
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


@app.post("/cache/clear", dependencies=[Depends(verify_token)])
@limiter.limit("10/minute")
def clear_cache(request: Request, response: Response):
    """Clear the in-memory GCS response cache; call it after writing race data to GCS directly."""
    publish_service.clear_cache()
    return {"message": "Cache cleared", "cache_ttl_seconds": publish_service.cache_ttl}


@app.get("/analytics/overview", dependencies=[Depends(offload_rate_limit_check), Depends(verify_token)])
@limiter.limit("20/minute")
async def analytics_overview(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
):
    """Summary stats: total requests, unique visitors, avg latency, error rate, timeseries."""
    return await request.app.state.analytics.get_overview(hours=hours)


@app.get("/analytics/traffic", dependencies=[Depends(offload_rate_limit_check), Depends(verify_token)])
@limiter.limit("20/minute")
async def analytics_traffic(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
):
    """Static-site page views, visits, and dimensions from Cloudflare Web Analytics."""
    return await request.app.state.cloudflare_analytics.get_summary(hours=hours)


@app.get("/analytics/races", dependencies=[Depends(offload_rate_limit_check), Depends(verify_token)])
@limiter.limit("20/minute")
async def analytics_races(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
):
    """Per-race request counts for the last *hours* hours."""
    stats = await request.app.state.analytics.get_race_stats(hours=hours)
    # Batch-load summaries once to avoid N+1 per-race lookups
    summaries = await run_in_threadpool(publish_service.get_race_summaries)
    summary_by_id = {s["id"]: s for s in summaries}
    for item in stats:
        # The dashboard still reads this name, whatever window it asked for.
        item["requests_24h"] = item["requests"]
        summary = summary_by_id.get(item["race_id"])
        item["updated_utc"] = summary.get("updated_utc") if summary else None
        item["title"] = summary.get("title") if summary else None
    return {"races": stats, "hours": hours}


@app.get("/analytics/timeseries", dependencies=[Depends(offload_rate_limit_check), Depends(verify_token)])
@limiter.limit("20/minute")
async def analytics_timeseries(
    request: Request,
    response: Response,
    hours: int = Query(default=24, ge=1, le=720),
    bucket: int = Query(default=60, ge=5, le=360),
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
