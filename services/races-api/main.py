"""FastAPI service for published race data, analytics and admin management."""

import logging
import os
import re
from contextlib import asynccontextmanager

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

from analytics_middleware import AnalyticsMiddleware
from analytics_store import AnalyticsStore
from cloudflare_analytics import CloudflareAnalytics
from config import DATA_DIR, is_production
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from rate_limit import limiter
from routers import (
    analytics,
    geocode,
    officials,
    payments,
    pipeline,
    published_races,
    queue,
    race_versions,
    races_admin,
    research_program,
    results,
    runs,
)
from simple_publish_service import SimplePublishService
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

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

for module in (
    queue,
    runs,
    races_admin,
    race_versions,
    pipeline,
    research_program,
    results,
    officials,
    payments,
    geocode,
    published_races,
    analytics,
):
    app.include_router(module.router)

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


if __name__ == "__main__":
    import uvicorn

    # Loopback by default for local runs; the container sets its bind address
    # in the Dockerfile CMD, and HOST=0.0.0.0 opts a local run into exposure.
    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8080")))
