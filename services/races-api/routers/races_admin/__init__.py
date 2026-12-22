"""Race record, draft, publish, run-history and chamber-forecast endpoints.

Forecast routes are included first: ``/api/races/chamber_forecasts/publish`` must be registered before
``/api/races/{race_id}/publish``, which would otherwise match it.
"""

from fastapi import APIRouter

# `drafts` calls `_assert_publishable_race` through this package so tests can patch it here.
from . import data, drafts, forecasts, race_runs, records
from .helpers import _assert_publishable_race

router = APIRouter()
router.include_router(records.router)
router.include_router(forecasts.router)
router.include_router(drafts.router)
router.include_router(race_runs.router)
router.include_router(data.router)

__all__ = ["router", "_assert_publishable_race"]
