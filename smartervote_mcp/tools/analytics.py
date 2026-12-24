"""Site traffic and request analytics."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, NamedTuple
from urllib.parse import unquote, urlsplit

from smartervote_mcp import app
from smartervote_mcp.app import mcp


async def _optional_api_get(path: str, *, params: Dict[str, Any]) -> Dict[str, Any]:
    """Return an optional analytics payload without making catalog scans brittle.

    A failed fetch (rate limit, timeout, auth) must not abort the scan, but it must
    not look like "no traffic" either: the error is returned so callers can surface
    it instead of silently reporting zero pageviews for every race.
    """
    try:
        response = await app.races_api().get(path, params=params)
    except Exception as exc:
        return {"error": f"{path} unavailable: {exc}"}
    return response if isinstance(response, dict) else {}


def _race_pageviews(traffic: Dict[str, Any]) -> Dict[str, int]:
    """Sum Cloudflare ``top_pages`` pageviews per race.

    Every path whose first two segments are ``/races/<race_id>`` counts toward that
    race (trailing slash, ``/compare/`` and candidate subpaths included). The race id
    is a whole path segment, so ``fl-senate-2026`` never absorbs
    ``fl-senate-2026-special``. Query strings and fragments are ignored.
    """
    totals: Dict[str, int] = {}
    for page in traffic.get("top_pages") or []:
        if not isinstance(page, dict):
            continue
        raw_path = str(page.get("name") or page.get("path") or "").strip()
        segments = [segment for segment in urlsplit(raw_path).path.split("/") if segment]
        if len(segments) < 2 or segments[0] != "races":
            continue
        race_id = unquote(segments[1]).strip().lower()
        if not race_id:
            continue
        try:
            pageviews = max(0, int(page.get("pageviews") or 0))
        except (TypeError, ValueError):
            pageviews = 0
        totals[race_id] = totals.get(race_id, 0) + pageviews
    return totals


def _race_request_count(item: Dict[str, Any]) -> int:
    """Read the selected-window count, accepting the legacy API field."""
    try:
        return max(0, int(item.get("requests", item.get("requests_24h", 0)) or 0))
    except (TypeError, ValueError):
        return 0


class RaceDemand(NamedTuple):
    traffic: Dict[str, Any]
    api_analytics: Dict[str, Any]
    pageviews: Dict[str, int]
    api_requests: Dict[str, int]


async def load_race_demand(hours: int) -> RaceDemand:
    """Page views and API requests per race over the last ``hours``."""
    traffic, api_analytics = await asyncio.gather(
        _optional_api_get("/analytics/traffic", params={"hours": hours}),
        _optional_api_get("/analytics/races", params={"hours": hours}),
    )
    api_requests = {
        str(item.get("race_id")): _race_request_count(item)
        for item in api_analytics.get("races", [])
        if isinstance(item, dict) and item.get("race_id")
    }
    return RaceDemand(traffic, api_analytics, _race_pageviews(traffic), api_requests)


@mcp.tool(structured_output=False)
async def clear_races_api_cache() -> Dict[str, Any]:
    """Clear the races-api in-memory response cache."""
    return await app.races_api().post("/cache/clear")


@mcp.tool(structured_output=False)
async def get_analytics_overview(hours: int = 24) -> Dict[str, Any]:
    """Fetch request analytics overview for the last N hours."""
    return await app.races_api().get("/analytics/overview", params={"hours": hours})


@mcp.tool(structured_output=False)
async def get_race_analytics(hours: int = 24) -> Dict[str, Any]:
    """Fetch per-race request analytics for the last N hours."""
    return await app.races_api().get("/analytics/races", params={"hours": hours})


@mcp.tool(structured_output=False)
async def get_analytics_timeseries(hours: int = 24, bucket_minutes: int = 60) -> Dict[str, Any]:
    """Fetch bucketed request analytics for charting."""
    return await app.races_api().get("/analytics/timeseries", params={"hours": hours, "bucket": bucket_minutes})


@mcp.tool(structured_output=False)
async def get_traffic_analytics(hours: int = 24) -> Dict[str, Any]:
    """Fetch static-site page views, visits, pages, referrers, countries, and devices."""
    return await app.races_api().get("/analytics/traffic", params={"hours": hours})
