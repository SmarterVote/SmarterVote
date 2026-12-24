"""Race record, draft, publish, run-history and chamber-forecast endpoints."""

from fastapi import APIRouter

from . import data, drafts, forecasts, race_runs, records

router = APIRouter()
router.include_router(records.router)
# Before drafts: "/api/races/{race_id}/publish" would match "/api/races/chamber_forecasts/publish".
router.include_router(forecasts.router)
router.include_router(drafts.router)
router.include_router(race_runs.router)
router.include_router(data.router)
