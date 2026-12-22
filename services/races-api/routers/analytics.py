"""Request and traffic analytics for the admin dashboard."""

from typing import Any, Dict

from auth import verify_token
from fastapi import APIRouter, Depends, Query, Request, Response
from rate_limit import limiter, offload_rate_limit_check
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/analytics", dependencies=[Depends(offload_rate_limit_check), Depends(verify_token)])

_Hours = Query(default=24, ge=1, le=720)


@router.get("/overview")
@limiter.limit("20/minute")
async def analytics_overview(request: Request, response: Response, hours: int = _Hours) -> Dict[str, Any]:
    """Summary stats: total requests, unique visitors, avg latency, error rate, timeseries."""
    return await request.app.state.analytics.get_overview(hours=hours)


@router.get("/traffic")
@limiter.limit("20/minute")
async def analytics_traffic(request: Request, response: Response, hours: int = _Hours) -> Dict[str, Any]:
    """Static-site page views, visits, and dimensions from Cloudflare Web Analytics."""
    return await request.app.state.cloudflare_analytics.get_summary(hours=hours)


@router.get("/races")
@limiter.limit("20/minute")
async def analytics_races(request: Request, response: Response, hours: int = _Hours) -> Dict[str, Any]:
    """Per-race request counts for the last *hours* hours."""
    stats = await request.app.state.analytics.get_race_stats(hours=hours)
    summaries = await run_in_threadpool(request.app.state.publish_service.get_race_summaries)
    summary_by_id = {summary["id"]: summary for summary in summaries}
    for item in stats:
        summary = summary_by_id.get(item["race_id"], {})
        # The dashboard still reads this name, whatever window it asked for.
        item["requests_24h"] = item["requests"]
        item["updated_utc"] = summary.get("updated_utc")
        item["title"] = summary.get("title")
    return {"races": stats, "hours": hours}


@router.get("/timeseries")
@limiter.limit("20/minute")
async def analytics_timeseries(
    request: Request, response: Response, hours: int = _Hours, bucket: int = Query(default=60, ge=5, le=360)
) -> Dict[str, Any]:
    """Bucketed request counts for charting. *bucket* is the bucket size in minutes."""
    return {
        "timeseries": await request.app.state.analytics.get_timeseries(hours=hours, bucket_minutes=bucket),
        "hours": hours,
        "bucket_minutes": bucket,
    }
