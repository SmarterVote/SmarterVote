"""Reads of published race data.

They need a token although the data is published: they serve the admin UI, the MCP tools and operators.
The public site reads static JSON.
"""

from typing import Any, Dict, List

import gcs_helpers
import schemas
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from rate_limit import limiter
from request_models import validate_race_id


def _no_shared_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(dependencies=[Depends(verify_token)])

# Stripped from these reads only: the pipeline reads ``pipeline_state`` back from the published blob.
_INTERNAL_FIELDS = ("pipeline_state", "agent_metrics", "run_audit")


@router.get("/races", response_model=List[str], dependencies=[Depends(_no_shared_cache)])
@limiter.limit("60/minute")
def list_races(request: Request, response: Response) -> List[str]:
    """List available race IDs."""
    return request.app.state.publish_service.get_published_races()


@router.get("/races/summaries", response_model=List[schemas.RaceSummary], dependencies=[Depends(_no_shared_cache)])
@limiter.limit("30/minute")
def get_race_summaries(request: Request, response: Response) -> List[Dict[str, Any]]:
    """Get summaries of all races for search and listing."""
    return request.app.state.publish_service.get_race_summaries()


@router.get("/races/chamber_forecasts", dependencies=[Depends(_no_shared_cache)])
@limiter.limit("60/minute")
def get_chamber_forecasts(request: Request, response: Response) -> Dict[str, Any]:
    """Get the published chamber-level forecasts."""
    data = gcs_helpers.load_chamber_forecasts()
    if not data:
        raise HTTPException(status_code=404, detail="Chamber forecasts not found")
    return data


@router.get("/races/{race_id}", dependencies=[Depends(_no_shared_cache)])
@limiter.limit("60/minute")
def get_race(request: Request, response: Response, race_id: str) -> Dict[str, Any]:
    """Get one published race without its internal pipeline fields."""
    validate_race_id(race_id)
    race = request.app.state.publish_service.get_race_data(race_id)
    if not race:
        raise HTTPException(status_code=404, detail="Race not found")
    return {key: value for key, value in race.items() if key not in _INTERNAL_FIELDS}


@router.post("/cache/clear")
@limiter.limit("10/minute")
def clear_cache(request: Request, response: Response) -> Dict[str, Any]:
    """Clear the in-memory GCS response cache; call it after writing race data to GCS directly."""
    service = request.app.state.publish_service
    service.clear_cache()
    return {"message": "Cache cleared", "cache_ttl_seconds": service.cache_ttl}
