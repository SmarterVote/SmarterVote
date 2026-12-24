"""Browsing the race catalog."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Literal, Tuple

from shared.us_states import STATE_NAMES
from smartervote_mcp import app
from smartervote_mcp.app import mcp, path_id
from smartervote_mcp.tools.analytics import load_race_demand
from smartervote_mcp.tools.ratings import COMPETITIVE_RATINGS


@mcp.tool(structured_output=False)
async def health() -> Dict[str, Any]:
    """Check whether the configured races-api is reachable."""
    return await app.races_api().get("/health")


@mcp.tool(structured_output=False)
async def list_published_races() -> List[str]:
    """List public published race IDs."""
    return await app.races_api().get("/races")


@mcp.tool(structured_output=False)
async def list_race_summaries() -> List[Dict[str, Any]]:
    """List public published race summaries for browsing and search."""
    return await app.races_api().get("/races/summaries")


@mcp.tool(structured_output=False)
async def get_published_race(race_id: str) -> Dict[str, Any]:
    """Fetch full public RaceJSON for a published race ID."""
    return await app.races_api().get(f"/races/{path_id(race_id)}")


@mcp.tool(structured_output=False)
async def list_admin_races() -> Dict[str, Any]:
    """List admin race records, including status and storage metadata."""
    return await app.races_api().get("/api/races")


def _missing_image_count(race: Dict[str, Any]) -> int:
    candidates = race.get("candidates") if isinstance(race.get("candidates"), list) else []
    return sum(
        1
        for candidate in candidates
        if isinstance(candidate, dict)
        and (not candidate.get("image_url") or "submitphoto-150px" in str(candidate.get("image_url") or "").lower())
    )


def _catalog_research_tier(race: Dict[str, Any]) -> str:
    health = race.get("catalog_health")
    if isinstance(health, dict) and health.get("research_tier"):
        return str(health["research_tier"])
    grade = str(race.get("quality_grade") or "").upper()
    if grade in {"A", "B"}:
        return "validated"
    if grade in {"C", "D", "F"}:
        return "graded_low"
    return "discovery_only"


@mcp.tool(structured_output=False)
async def scan_catalog(
    state: str | None = None,
    office: str | None = None,
    publication: Literal["all", "published", "unpublished"] = "all",
    research_tier: Literal[
        "all",
        "validated",
        "graded_low",
        "discovery_only",
        "partial_research",
        "full_unreviewed",
        "empty",
    ] = "all",
    missing_images_only: bool = False,
    competitive_only: bool = False,
    traffic_hours: int = 720,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Return a compact, ranked catalog-health scan without full RaceJSON payloads.

    This is the preferred inventory tool for deciding which races merit repair.
    It derives explicit research tiers, image gaps, competitiveness, freshness,
    and a deterministic priority score from the admin catalog.
    """
    traffic_hours = max(1, min(traffic_hours, 720))
    response, demand = await asyncio.gather(list_admin_races(), load_race_demand(traffic_hours))
    races = response.get("races", []) if isinstance(response, dict) else []
    rows: List[Dict[str, Any]] = []
    state_query = str(state or "").strip().lower()
    office_query = str(office or "").strip().lower()

    for race in races:
        if not isinstance(race, dict):
            continue
        published = bool(race.get("published_exists"))
        tier = _catalog_research_tier(race)
        health = race.get("catalog_health") if isinstance(race.get("catalog_health"), dict) else {}
        candidates = race.get("candidates") if isinstance(race.get("candidates"), list) else []
        candidate_count = int(health.get("candidate_count") or race.get("candidate_count") or len(candidates))
        missing_images = int(
            health.get("missing_image_count") if health.get("missing_image_count") is not None else _missing_image_count(race)
        )
        forecast = race.get("forecast") if isinstance(race.get("forecast"), dict) else {}
        rating = str(forecast.get("rating") or "").lower()
        competitive = rating in COMPETITIVE_RATINGS
        state_haystack = " ".join(
            [
                str(race.get("state") or ""),
                str(race.get("jurisdiction") or ""),
                str(race.get("race_id") or race.get("id") or ""),
            ]
        ).lower()
        office_haystack = " ".join(
            [
                str(race.get("office") or ""),
                str(race.get("title") or ""),
                str(race.get("race_id") or race.get("id") or ""),
            ]
        ).lower()

        if state_query and state_query not in state_haystack:
            continue
        if office_query and office_query not in office_haystack:
            continue
        if publication == "published" and not published:
            continue
        if publication == "unpublished" and published:
            continue
        if research_tier != "all" and tier != research_tier:
            continue
        if missing_images_only and missing_images == 0:
            continue
        if competitive_only and not competitive:
            continue

        priority_score = 0
        reasons: List[str] = []
        if tier == "discovery_only":
            priority_score += 4
            reasons.append("discovery_only")
        elif tier == "partial_research":
            priority_score += 5
            reasons.append("partial_research")
        elif tier == "full_unreviewed":
            priority_score += 3
            reasons.append("needs_review")
        elif tier == "empty":
            priority_score += 6
            reasons.append("missing_roster")
        elif tier == "graded_low":
            priority_score += 3
            reasons.append("low_grade")
        if competitive:
            priority_score += 3
            reasons.append("competitive")
        if missing_images:
            priority_score += min(3, missing_images)
            reasons.append("missing_images")
        if not forecast:
            priority_score += 3
            reasons.append("missing_forecast")
        freshness = str(race.get("freshness") or "").lower()
        if freshness == "old":
            priority_score += 3
            reasons.append("old")
        elif freshness == "stale":
            priority_score += 2
            reasons.append("stale")
        asset_audit = race.get("asset_audit") if isinstance(race.get("asset_audit"), dict) else {}
        if int(asset_audit.get("broken_count") or 0):
            priority_score += min(3, int(asset_audit["broken_count"]))
            reasons.append("broken_assets")
        if int(asset_audit.get("invalid_image_count") or 0) or int(asset_audit.get("suspicious_image_count") or 0):
            priority_score += 2
            reasons.append("image_quality")

        race_id = str(race.get("race_id") or race.get("id") or "")
        pageviews = demand.pageviews.get(race_id, 0)
        api_requests = demand.api_requests.get(race_id, 0)
        views_or_requests = max(pageviews, api_requests)
        if views_or_requests >= 1000:
            priority_score += 5
        elif views_or_requests >= 100:
            priority_score += 4
        elif views_or_requests >= 10:
            priority_score += 3
        elif views_or_requests:
            priority_score += 2
        if views_or_requests:
            reasons.append("user_demand")

        rows.append(
            {
                "race_id": race_id,
                "title": race.get("title"),
                "state": race.get("state"),
                "office": race.get("office"),
                "status": race.get("status"),
                "published": published,
                "research_tier": tier,
                "quality_grade": race.get("quality_grade"),
                "catalog_health": health or None,
                "freshness": race.get("freshness"),
                "candidate_count": candidate_count,
                "missing_image_count": missing_images,
                "asset_audited_at": race.get("asset_audited_at"),
                "broken_asset_count": asset_audit.get("broken_count"),
                "invalid_image_count": asset_audit.get("invalid_image_count"),
                "suspicious_image_count": asset_audit.get("suspicious_image_count"),
                "forecast_rating": rating or None,
                "competitive": competitive,
                "pageviews": pageviews,
                "api_requests": api_requests,
                "traffic_hours": traffic_hours,
                "updated_utc": race.get("updated_utc"),
                "last_run_status": race.get("last_run_status"),
                "has_unpublished_changes": bool(race.get("has_unpublished_changes")),
                "estimated_previous_run_usd": (race.get("agent_metrics") or {}).get("estimated_usd"),
                "priority_score": priority_score,
                "priority_reasons": reasons,
            }
        )

    rows.sort(
        key=lambda row: (
            -int(row["priority_score"]),
            -int(row["pageviews"]),
            -int(row["api_requests"]),
            str(row["race_id"] or ""),
        )
    )
    offset = max(0, offset)
    limit = max(1, min(limit, 200))
    page = rows[offset : offset + limit]
    return {
        "rows": page,
        "matched": len(rows),
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < len(rows),
        "summary": {
            **{
                tier: sum(row["research_tier"] == tier for row in rows)
                for tier in ("validated", "graded_low", "discovery_only", "partial_research", "full_unreviewed", "empty")
            },
            "competitive": sum(bool(row["competitive"]) for row in rows),
            "with_missing_images": sum(int(row["missing_image_count"]) > 0 for row in rows),
            "traffic_hours": traffic_hours,
            "traffic_configured": bool(demand.traffic.get("configured")),
            "traffic_error": demand.traffic.get("error"),
            "api_analytics_error": demand.api_analytics.get("error"),
        },
    }


@mcp.tool(structured_output=False)
async def get_race_record(race_id: str) -> Dict[str, Any]:
    """Fetch one admin race record from races-api."""
    return await app.races_api().get(f"/api/races/{path_id(race_id)}")


@mcp.tool(structured_output=False)
async def list_draft_races() -> Dict[str, Any]:
    """List draft race summaries."""
    return await app.races_api().get("/api/races/drafts")


@mcp.tool(structured_output=False)
async def get_race_data(race_id: str, draft: bool = False) -> Dict[str, Any]:
    """Fetch full RaceJSON from published data or drafts."""
    return await app.races_api().get(f"/api/races/{path_id(race_id)}/data", params={"draft": draft})


@mcp.tool(structured_output=False)
async def list_unpublished_drafts() -> List[Dict[str, Any]]:
    """List all draft races that are either not published or have unpublished changes."""
    res = await list_admin_races()
    races = res.get("races", [])
    unpublished = []
    for race in races:
        if race.get("draft_exists") and (not race.get("published_exists") or race.get("has_unpublished_changes")):
            unpublished.append(race)
    return unpublished


@mcp.tool(structured_output=False)
async def recheck_race(race_id: str) -> Dict[str, Any]:
    """Reconcile one race status from storage and Firestore state."""
    return await app.races_api().post(f"/api/races/{path_id(race_id)}/recheck")


@mcp.tool(structured_output=False)
async def recheck_all_races() -> Dict[str, Any]:
    """Reconcile all race statuses through bounded cursor pages."""
    client = app.races_api()
    cursor: str | None = None
    checked = 0
    updated = 0
    page_count = 0
    while True:
        result = None
        for attempt in range(3):
            try:
                result = await client.request(
                    "POST",
                    "/api/races/recheck",
                    params={"limit": 10, **({"cursor": cursor} if cursor else {})},
                )
                break
            except RuntimeError:
                if attempt == 2:
                    raise
                await asyncio.sleep(3 * (attempt + 1))
        assert result is not None
        page_count += 1
        checked += int(result.get("checked") or 0)
        updated += int(result.get("updated") or 0)
        cursor = result.get("next_cursor")
        if not result.get("has_more") or not cursor:
            break
        if page_count >= 100:
            raise RuntimeError("Catalog recheck exceeded 100 pages; refusing an unbounded loop.")
    return {
        "message": f"Rechecked {checked} races across {page_count} page(s)",
        "checked": checked,
        "updated": updated,
        "page_count": page_count,
    }


def _normalize_state(query: str) -> Tuple[str, str]:
    """Return (abbreviation, full_name) for a state query string."""
    wanted = query.strip().lower()
    for code, name in STATE_NAMES.items():
        if wanted in (code, name.lower()):
            return code.upper(), name
    raise ValueError(f"Unknown US state: {query!r}")


@mcp.tool(structured_output=False)
async def list_races_by_state(state: str, office: str | None = None) -> List[Dict[str, Any]]:
    """List admin races that belong to a given US state.

    Accepts state abbreviation (e.g. 'ND') or full name (e.g. 'North Dakota').
    """
    abbr, full_name = _normalize_state(state)
    prefix = abbr.lower() + "-"
    res = await list_admin_races()
    races = res.get("races", []) if isinstance(res, dict) else []
    filtered = []
    for race in races:
        race_id = str(race.get("race_id") or race.get("id") or "")
        race_state = str(race.get("state") or "")
        jurisdiction = str(race.get("jurisdiction") or "")
        state_matches = race_id.startswith(prefix) or race_state.upper() == abbr or full_name.lower() in jurisdiction.lower()
        office_query = str(office or "").strip().lower()
        office_haystack = " ".join(
            [
                race_id,
                str(race.get("office") or ""),
                str(race.get("title") or ""),
                str(race.get("race_type") or ""),
            ]
        ).lower()
        if state_matches and (not office_query or office_query in office_haystack):
            filtered.append(race)
    return filtered


@mcp.resource("smartervote://races/summaries")
async def race_summaries_resource():
    """Published race summaries."""
    return await list_race_summaries()


@mcp.resource("smartervote://races/{race_id}")
async def published_race_resource(race_id: str):
    """Published RaceJSON by race ID."""
    return await get_published_race(race_id)


@mcp.prompt()
def review_race_prompt(race_id: str):
    """Prompt for reviewing a SmarterVote race record."""
    return (
        f"Review SmarterVote race `{race_id}`. Load the published race data and, if available, "
        "the draft/admin record. Focus on stale sources, missing candidate data, low-confidence "
        "issue positions, and whether the race should be rerun."
    )
