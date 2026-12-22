"""SmarterVote MCP server backed by the races-api HTTP surface."""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Dict, List, Literal, Tuple
from urllib.parse import quote, unquote, urlsplit

from mcp.server.mcpserver import MCPServer

from shared.forecast_math import forecast_probability_shift, poll_identity
from shared.model_catalog import DEFAULT_CHAMBER_FORECAST_MODEL, normalize_profile_name
from shared.neutrality import find_loaded_language, iter_site_voice_text
from shared.official_queue import MAX_OFFICIALS_PER_BATCH
from shared.official_research import normalize_official_steps, validate_official_slug
from shared.text_quality import summary_contains_polling
from smartervote_mcp.client import RacesApiClient, compact_options

mcp = MCPServer("SmarterVote Races")


_RACE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}")
_OPAQUE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
_VERSION_FILENAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,194}\.json")


def _path_id(value: Any, kind: Literal["race_id", "run_id", "version"] = "race_id") -> str:
    """Validate a tool argument destined for a URL path segment and percent-encode it.

    httpx resolves ``..`` segments, so an unvalidated ID such as ``x/../../queue/pending``
    would silently retarget a request (e.g. DELETE /api/queue/pending). IDs arrive from
    model output that may be steered by web content, so reject anything outside the
    known ID shapes rather than trying to sanitize it.
    """
    pattern = {"race_id": _RACE_ID_RE, "run_id": _OPAQUE_ID_RE, "version": _VERSION_FILENAME_RE}[kind]
    if not isinstance(value, str) or ".." in value or not pattern.fullmatch(value):
        raise ValueError(f"Invalid {kind} {value!r}: must match {pattern.pattern} with no '/', '..', or whitespace")
    return quote(value, safe="")


def _client() -> RacesApiClient:
    return RacesApiClient.from_env()


def _pipeline_options(**kwargs: Any) -> Dict[str, Any]:
    """Build RunOptions for MCP tools, defaulting to the cheap `default` profile.

    Anything above `default` costs materially more per race, and a profile name
    alone can raise spend without the caller ever saying so. Require an explicit
    ``cheap_mode=False`` as the sign-off. Names are normalized first (case,
    whitespace, retired aliases): ``quality`` maps to `premium` and is guarded;
    ``balanced`` maps to `default` and is not.
    """
    requested_cheap_mode = kwargs.get("cheap_mode")
    # Normalize before comparing: " Premium " or a retired alias must not slip
    # past a literal set check and silently raise spend.
    model_profile = normalize_profile_name(kwargs.get("model_profile"))
    if model_profile is not None:
        kwargs["model_profile"] = model_profile
    if requested_cheap_mode is not False and model_profile not in {None, "default"}:
        raise ValueError(
            "model_profile above 'default' requires explicit cheap_mode=False. "
            "Omit model_profile or use model_profile='default' for the standard cheap run."
        )
    kwargs["cheap_mode"] = False if requested_cheap_mode is False else True
    return compact_options(**kwargs)


#: MCP-side cap on races per queue call. The API accepts far more, but an agent
#: should never be able to fan out dozens of paid runs in a single tool call.
MAX_MCP_QUEUE_BATCH = 10


def _require_enabled_steps(enabled_steps: Any, *, tool: str) -> None:
    """Refuse to queue without an explicit step list.

    The API's fallback when steps are omitted includes finance/refinement, so an
    agent reading "refresh" could otherwise spend on work nobody asked for.
    """
    if not enabled_steps:
        raise ValueError(
            f"{tool} requires an explicit, non-empty enabled_steps list. For a refresh use refresh_race_core; "
            'for targeted work pass e.g. ["discovery"] or ["forecast"]; for full issue research pass '
            '["issues","finance","refinement","polling","forecast","voter_resources","review","iteration"].'
        )


def _require_confirm(confirm: bool, *, action: str) -> None:
    if confirm is not True:
        raise ValueError(f"{action} is destructive; call again with confirm=True once the user has approved it.")


@mcp.tool(structured_output=False)
async def health() -> Dict[str, Any]:
    """Check whether the configured races-api is reachable."""
    return await _client().get("/health")


@mcp.tool(structured_output=False)
async def list_published_races() -> List[str]:
    """List public published race IDs."""
    return await _client().get("/races")


@mcp.tool(structured_output=False)
async def list_race_summaries() -> List[Dict[str, Any]]:
    """List public published race summaries for browsing and search."""
    return await _client().get("/races/summaries")


@mcp.tool(structured_output=False)
async def get_published_race(race_id: str) -> Dict[str, Any]:
    """Fetch full public RaceJSON for a published race ID."""
    return await _client().get(f"/races/{_path_id(race_id)}")


@mcp.tool(structured_output=False)
async def list_admin_races() -> Dict[str, Any]:
    """List admin race records, including status and storage metadata."""
    return await _client().get("/api/races")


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


async def _optional_api_get(path: str, *, params: Dict[str, Any]) -> Dict[str, Any]:
    """Return an optional analytics payload without making catalog scans brittle.

    A failed fetch (rate limit, timeout, auth) must not abort the scan, but it must
    not look like "no traffic" either: the error is returned so callers can surface
    it instead of silently reporting zero pageviews for every race.
    """
    try:
        response = await _client().get(path, params=params)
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
    response, traffic, api_analytics = await asyncio.gather(
        list_admin_races(),
        _optional_api_get("/analytics/traffic", params={"hours": traffic_hours}),
        _optional_api_get("/analytics/races", params={"hours": traffic_hours}),
    )
    races = response.get("races", []) if isinstance(response, dict) else []
    pageviews_by_race = _race_pageviews(traffic)
    requests_by_race = {
        str(item.get("race_id")): _race_request_count(item)
        for item in api_analytics.get("races", [])
        if isinstance(item, dict) and item.get("race_id")
    }
    rows: List[Dict[str, Any]] = []
    competitive_ratings = {"tossup", "tilt_d", "tilt_r", "lean_d", "lean_r"}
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
        competitive = rating in competitive_ratings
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
        pageviews = pageviews_by_race.get(race_id, 0)
        api_requests = requests_by_race.get(race_id, 0)
        demand = max(pageviews, api_requests)
        if demand >= 1000:
            priority_score += 5
        elif demand >= 100:
            priority_score += 4
        elif demand >= 10:
            priority_score += 3
        elif demand:
            priority_score += 2
        if demand:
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
            "validated": sum(row["research_tier"] == "validated" for row in rows),
            "graded_low": sum(row["research_tier"] == "graded_low" for row in rows),
            "discovery_only": sum(row["research_tier"] == "discovery_only" for row in rows),
            "partial_research": sum(row["research_tier"] == "partial_research" for row in rows),
            "full_unreviewed": sum(row["research_tier"] == "full_unreviewed" for row in rows),
            "empty": sum(row["research_tier"] == "empty" for row in rows),
            "competitive": sum(bool(row["competitive"]) for row in rows),
            "with_missing_images": sum(int(row["missing_image_count"]) > 0 for row in rows),
            "traffic_hours": traffic_hours,
            "traffic_configured": bool(traffic.get("configured")),
            "traffic_error": traffic.get("error"),
            "api_analytics_error": api_analytics.get("error"),
        },
    }


@mcp.tool(structured_output=False)
async def get_race_record(race_id: str) -> Dict[str, Any]:
    """Fetch one admin race record from races-api."""
    return await _client().get(f"/api/races/{_path_id(race_id)}")


@mcp.tool(structured_output=False)
async def list_draft_races() -> Dict[str, Any]:
    """List draft race summaries."""
    return await _client().get("/api/races/drafts")


@mcp.tool(structured_output=False)
async def list_pipeline_steps() -> Dict[str, Any]:
    """List supported pipeline step IDs and labels."""
    return await _client().get("/steps")


@mcp.tool(structured_output=False)
async def get_race_data(race_id: str, draft: bool = False) -> Dict[str, Any]:
    """Fetch full RaceJSON from published data or drafts."""
    return await _client().get(f"/api/races/{_path_id(race_id)}/data", params={"draft": draft})


@mcp.tool(structured_output=False)
async def get_research_manifest() -> Dict[str, Any]:
    """Return the authoritative 2026 planning manifest and known exclusions."""
    return await _client().get("/api/research/manifest")


@mcp.tool(structured_output=False)
async def get_research_program_status(include_rows: bool = True) -> Dict[str, Any]:
    """Return provenance-safe discovery/issue status for the complete manifest.

    Published and draft artifact health are returned separately; ``latest`` is
    explicitly labelled. The endpoint internalizes manifest coverage and
    pagination, so its summary cannot accidentally count only one catalog page.
    Per-race and program totals distinguish discovery, refresh, issue, targeted,
    and full-run spend.
    """
    return await _client().get("/api/research/status", params={"include_rows": include_rows})


@mcp.tool(structured_output=False)
async def get_research_result_checkpoint(race_id: str) -> Dict[str, Any]:
    """Read the official-result checkpoint for one race without changing state."""
    return await _client().get(f"/api/research/checkpoints/{_path_id(race_id)}")


@mcp.tool(structured_output=False)
async def record_research_result_checkpoint(
    race_id: str,
    result_state: Literal["waiting", "stabilizing", "stable", "runoff_pending", "manual_review"],
    operator: str,
    official_result_url: str | None = None,
    first_checked_at: str | None = None,
    second_checked_at: str | None = None,
    advancing_names: List[str] | None = None,
    event_type: str | None = None,
    event_date: str | None = None,
    blocker: str | None = None,
    program_id: str | None = None,
    cohort_id: str | None = None,
    last_reviewed_discovery_fingerprint: str | None = None,
    coverage_override_source_url: str | None = None,
    coverage_override_reason: str | None = None,
    coverage_override_approved_by: str | None = None,
) -> Dict[str, Any]:
    """Persist official result evidence; this never queues or publishes work.

    ``stable`` requires an official URL, event/date, advancing names, and two
    checks at least six hours apart. An out-of-manifest special election also
    requires all three coverage-override fields.
    """
    override_values = [coverage_override_source_url, coverage_override_reason, coverage_override_approved_by]
    if any(override_values) and not all(override_values):
        raise ValueError("coverage override requires source URL, reason, and approved_by")
    payload: Dict[str, Any] = {
        "result_state": result_state,
        "operator": operator,
        "official_result_url": official_result_url,
        "first_checked_at": first_checked_at,
        "second_checked_at": second_checked_at,
        "advancing_names": advancing_names or [],
        "event_type": event_type,
        "event_date": event_date,
        "blocker": blocker,
        "program_id": program_id,
        "cohort_id": cohort_id,
        "last_reviewed_discovery_fingerprint": last_reviewed_discovery_fingerprint,
    }
    if all(override_values):
        payload["coverage_override"] = {
            "official_source_url": coverage_override_source_url,
            "reason": coverage_override_reason,
            "approved_by": coverage_override_approved_by,
            "active": True,
        }
    return await _client().put(
        f"/api/research/checkpoints/{_path_id(race_id)}",
        json={key: value for key, value in payload.items() if value is not None},
    )


def _candidate_names(data: Any) -> List[str]:
    """Extract candidate names from a RaceJSON-shaped payload, tolerating missing data."""
    if not isinstance(data, dict):
        return []
    candidates = data.get("candidates")
    if not isinstance(candidates, list):
        return []
    return [c.get("name") for c in candidates if isinstance(c, dict) and c.get("name")]


def _roster_completeness_unproven(data: Any) -> bool:
    """Report whether the run said outright that it could not establish the full field.

    Discovery records ``roster_completeness_unproven`` when no authoritative ballot or
    qualified-candidate list was retrievable. The run is still useful — the candidates
    it did evidence are real — but it has disclaimed knowing who else belongs.
    """
    if not isinstance(data, dict):
        return False
    health = data.get("run_health") if isinstance(data.get("run_health"), dict) else {}
    if "roster_completeness_unproven" in {str(r) for r in health.get("reasons") or []}:
        return True
    roster = data.get("pipeline_state", {}) if isinstance(data.get("pipeline_state"), dict) else {}
    research = roster.get("roster_research") if isinstance(roster.get("roster_research"), dict) else {}
    return research.get("completeness_status") == "unproven"


@mcp.tool(structured_output=False)
async def audit_draft_vs_published(race_ids: List[str]) -> Dict[str, Any]:
    """Compare draft vs. published candidate rosters and validation grade for many races at once.

    For each race ID, fetches the current draft (get_race_data with draft=True) and the
    currently published race (get_published_race), then reports candidate name/count
    differences plus the draft's validation_grade and pipeline_state.complete. Missing
    drafts or missing published races are reported (not raised) so one bad race ID doesn't
    abort the whole batch.

    This single comparison serves two purposes depending on when you call it: run it before
    publish_races on the same race_ids to preview what will change (a "publish plan"), and
    again afterward to confirm the live data matches what was planned (publish verification).
    Replaces hand-rolling this comparison race-by-race and saving the results to a scratch
    JSON file.
    """
    client = _client()
    rows: List[Dict[str, Any]] = []
    for race_id in race_ids:
        try:
            draft = await client.get(f"/api/races/{_path_id(race_id)}/data", params={"draft": True})
        except Exception:
            draft = None
        try:
            published = await client.get(f"/races/{_path_id(race_id)}")
        except Exception:
            published = None

        draft_names = _candidate_names(draft)
        published_names = _candidate_names(published)

        grade = None
        passed = None
        if isinstance(draft, dict):
            validation_grade = draft.get("validation_grade")
            if isinstance(validation_grade, dict):
                grade = validation_grade.get("grade")
                passed = validation_grade.get("passed")

        full = False
        if isinstance(draft, dict):
            pipeline_state = draft.get("pipeline_state")
            if isinstance(pipeline_state, dict):
                full = bool(pipeline_state.get("complete"))

        rows.append(
            {
                "race_id": race_id,
                "draft_exists": draft is not None,
                "published_exists": published is not None,
                "full": full,
                "draft_count": len(draft_names),
                "published_count": len(published_names),
                "draft_names": draft_names,
                "published_names": published_names,
                "names_match": sorted(draft_names) == sorted(published_names),
                "grade": grade,
                "passed": passed,
            }
        )

    mismatched = [row["race_id"] for row in rows if not row["names_match"]]
    return {"rows": rows, "mismatched_race_ids": mismatched, "race_count": len(race_ids)}


@mcp.tool(structured_output=False)
async def plan_repairs(race_ids: List[str]) -> Dict[str, Any]:
    """Return deterministic repair groups and cost ceilings without queueing work.

    repair_groups are returned in the order they must be queued, tagged by
    ``stage``: ``roster`` settles the candidate list first, ``candidate`` groups
    research one candidate each and may run in any order among themselves, and
    ``finalization`` runs the race-wide validation tail once, last. Queue each
    group as its own run and let it finish before starting the next stage.

    The combined recommended_steps and candidate_names fields are summaries and
    are not a safe queue payload. estimated_max_cost_usd is a ceiling, not an
    expectation, unless estimate_kind reports observed calibration.
    """
    return await _client().post("/api/races/repair-plan", json={"race_ids": race_ids})


@mcp.tool(structured_output=False)
async def audit_issue_research_readiness(
    race_ids: List[str] | None = None,
    include_rows: bool = True,
    include_schedule: bool = False,
    traffic_hours: int = 720,
    batch_size: int = 50,
) -> Dict[str, Any]:
    """Summarize stored roster evidence and issue gaps before post-primary work.

    This is a compact, read-only view over the deterministic repair planner. It
    does not decide that a primary result is final: operators must still verify
    the result from an official election source before queueing nominee-level
    research. Use the returned workstream to distinguish races that need roster
    verification first from races whose stored roster evidence is complete.
    With include_schedule, issue_queue is ordered by rating and recent demand,
    and refresh_groups provides deterministic groups of at most five current
    tossup/tilt and lean races. Analytics are optional and never block the
    underlying repair audit.
    """
    traffic_hours = max(1, min(int(traffic_hours), 720))
    catalog_response, traffic, api_analytics = await asyncio.gather(
        list_admin_races(),
        _optional_api_get("/analytics/traffic", params={"hours": traffic_hours}),
        _optional_api_get("/analytics/races", params={"hours": traffic_hours}),
    )
    catalog_rows = catalog_response.get("races", []) if isinstance(catalog_response, dict) else []
    catalog_by_id = {
        str(row.get("race_id") or row.get("id")): row
        for row in catalog_rows
        if isinstance(row, dict) and (row.get("race_id") or row.get("id"))
    }
    pageviews_by_race = _race_pageviews(traffic)
    requests_by_race = {
        str(item.get("race_id")): _race_request_count(item)
        for item in api_analytics.get("races", [])
        if isinstance(item, dict) and item.get("race_id")
    }
    if race_ids:
        requested_ids = list(dict.fromkeys(str(race_id).strip() for race_id in race_ids if str(race_id).strip()))
    else:
        requested_ids = sorted(race_id for race_id in catalog_by_id if race_id != "chamber_forecasts")

    batch_size = max(1, min(int(batch_size), 100))
    plans: List[Dict[str, Any]] = []
    missing_race_ids: List[str] = []
    client = _client()
    batches = [requested_ids[start : start + batch_size] for start in range(0, len(requested_ids), batch_size)]
    # The repair planner is read-only. Fetch independent bounded batches in
    # parallel so a whole-catalog tracker remains usable at catalog scale.
    responses = await asyncio.gather(*(client.post("/api/races/repair-plan", json={"race_ids": batch}) for batch in batches))
    for response in responses:
        if not isinstance(response, dict):
            continue
        plans.extend(plan for plan in response.get("plans", []) if isinstance(plan, dict))
        missing_race_ids.extend(str(race_id) for race_id in response.get("missing_race_ids") or [])

    rows: List[Dict[str, Any]] = []
    competitive_ratings = {"tossup", "tilt_d", "tilt_r", "lean_d", "lean_r"}
    likely_ratings = {"likely_d", "likely_r"}
    safe_ratings = {"safe_d", "safe_r"}

    for plan in plans:
        if not isinstance(plan, dict):
            continue
        health = plan.get("health") if isinstance(plan.get("health"), dict) else {}
        candidate_count = int(health.get("candidate_count") or 0)
        strong_roster_count = int(health.get("roster_strong_evidence_candidates") or 0)
        missing_issue_count = int(health.get("missing_issue_count") or 0)
        issue_slot_count = int(health.get("issue_slot_count") or 0)
        terminal_issue_count = int(health.get("terminal_issue_count") or 0)
        stored_roster_evidence_complete = candidate_count > 0 and strong_roster_count == candidate_count
        race_id = str(plan.get("race_id") or "")
        catalog = catalog_by_id.get(race_id, {})
        forecast = catalog.get("forecast") if isinstance(catalog.get("forecast"), dict) else {}
        forecast_rating = str(forecast.get("rating") or "").strip().lower()
        if forecast_rating in competitive_ratings:
            competitiveness_band = "competitive"
        elif forecast_rating in likely_ratings:
            competitiveness_band = "likely"
        elif forecast_rating in safe_ratings:
            competitiveness_band = "safe"
        else:
            competitiveness_band = "unrated"
        issue_candidate_names = [
            str(name)
            for group in plan.get("repair_groups") or []
            if isinstance(group, dict) and group.get("stage") == "candidate" and "issues" in (group.get("enabled_steps") or [])
            for name in (group.get("candidate_names") or [])
            if name
        ]

        if missing_issue_count and not stored_roster_evidence_complete:
            workstream = "roster_then_issue_research"
        elif missing_issue_count:
            workstream = "issue_research_after_result_check"
        elif plan.get("needs_repair") and not stored_roster_evidence_complete:
            workstream = "roster_then_non_issue_repair"
        elif plan.get("needs_repair"):
            workstream = "non_issue_repair_or_review"
        else:
            workstream = "no_repair"

        rows.append(
            {
                "race_id": race_id,
                "research_tier": plan.get("research_tier"),
                "forecast_rating": forecast_rating or None,
                "competitiveness_band": competitiveness_band,
                "freshness": catalog.get("freshness"),
                "updated_utc": catalog.get("updated_utc"),
                "published": bool(catalog.get("published_exists")),
                "has_unpublished_changes": bool(catalog.get("has_unpublished_changes")),
                "last_run_status": catalog.get("last_run_status"),
                "pageviews": pageviews_by_race.get(race_id, 0),
                "api_requests": requests_by_race.get(race_id, 0),
                "traffic_hours": traffic_hours,
                "candidate_count": candidate_count,
                "stored_strong_roster_evidence_candidates": strong_roster_count,
                "stored_roster_evidence_complete": stored_roster_evidence_complete,
                "issue_slot_count": issue_slot_count,
                "terminal_issue_count": terminal_issue_count,
                "missing_issue_count": missing_issue_count,
                "issue_coverage_percent": (
                    round(100 * terminal_issue_count / issue_slot_count, 1) if issue_slot_count else 0.0
                ),
                "issue_research_required": missing_issue_count > 0,
                "issue_candidate_names": list(dict.fromkeys(issue_candidate_names)),
                "validation_passed": health.get("validation_passed") is True,
                "workstream": workstream,
                "estimated_max_cost_usd": float(plan.get("estimated_max_cost_usd") or 0),
                "estimated_max_search_calls": int(plan.get("estimated_max_search_calls") or 0),
                "budget_warnings": plan.get("budget_warnings") or [],
            }
        )

    workstream_counts: Dict[str, int] = {}
    competitiveness_counts: Dict[str, int] = {}
    issue_research_by_competitiveness: Dict[str, int] = {}
    for row in rows:
        workstream = str(row["workstream"])
        workstream_counts[workstream] = workstream_counts.get(workstream, 0) + 1
        band = str(row["competitiveness_band"])
        competitiveness_counts[band] = competitiveness_counts.get(band, 0) + 1
        if row["issue_research_required"]:
            issue_research_by_competitiveness[band] = issue_research_by_competitiveness.get(band, 0) + 1

    rating_order = {
        "tossup": 0,
        "tilt_d": 1,
        "tilt_r": 1,
        "lean_d": 2,
        "lean_r": 2,
        "likely_d": 3,
        "likely_r": 3,
        "safe_d": 4,
        "safe_r": 4,
    }
    scheduled_issue_rows = sorted(
        (row for row in rows if row["issue_research_required"]),
        key=lambda row: (
            rating_order.get(str(row.get("forecast_rating") or ""), 5),
            -max(int(row.get("pageviews") or 0), int(row.get("api_requests") or 0)),
            str(row.get("race_id") or ""),
        ),
    )
    issue_queue = [
        {
            "position": position,
            "race_id": row["race_id"],
            "forecast_rating": row["forecast_rating"],
            "competitiveness_band": row["competitiveness_band"],
            "missing_issue_count": row["missing_issue_count"],
            "stored_roster_evidence_complete": row["stored_roster_evidence_complete"],
            "pageviews": row["pageviews"],
            "api_requests": row["api_requests"],
            "estimated_max_cost_usd": row["estimated_max_cost_usd"],
        }
        for position, row in enumerate(scheduled_issue_rows, start=1)
    ]
    refresh_groups: List[Dict[str, Any]] = []
    refresh_bands = [
        ("tossup_tilt", {"tossup", "tilt_d", "tilt_r"}),
        ("lean", {"lean_d", "lean_r"}),
    ]
    for band_name, ratings in refresh_bands:
        race_ids_for_band = sorted(str(row["race_id"]) for row in rows if str(row.get("forecast_rating") or "") in ratings)
        for start in range(0, len(race_ids_for_band), 5):
            refresh_groups.append(
                {
                    "band": band_name,
                    "group": start // 5 + 1,
                    "race_ids": race_ids_for_band[start : start + 5],
                }
            )

    return {
        "rows": rows if include_rows else [],
        "issue_queue": issue_queue if include_schedule else [],
        "refresh_groups": refresh_groups if include_schedule else [],
        "summary": {
            "requested_race_count": len(requested_ids),
            "planned_race_count": len(rows),
            "missing_race_count": len(missing_race_ids),
            "candidate_count": sum(int(row["candidate_count"]) for row in rows),
            "issue_slot_count": sum(int(row["issue_slot_count"]) for row in rows),
            "terminal_issue_count": sum(int(row["terminal_issue_count"]) for row in rows),
            "missing_issue_count": sum(int(row["missing_issue_count"]) for row in rows),
            "issue_research_race_count": sum(bool(row["issue_research_required"]) for row in rows),
            "stored_roster_evidence_incomplete_race_count": sum(
                not bool(row["stored_roster_evidence_complete"]) for row in rows
            ),
            "validation_passed_race_count": sum(bool(row["validation_passed"]) for row in rows),
            "estimated_max_cost_usd": round(sum(float(row["estimated_max_cost_usd"]) for row in rows), 2),
            "estimated_max_search_calls": sum(int(row["estimated_max_search_calls"]) for row in rows),
            "workstreams": workstream_counts,
            "competitiveness": competitiveness_counts,
            "issue_research_by_competitiveness": issue_research_by_competitiveness,
        },
        "missing_race_ids": list(dict.fromkeys(missing_race_ids)),
        "traffic_hours": traffic_hours,
        "traffic_configured": traffic.get("configured") is True,
        "traffic_error": traffic.get("error"),
        "primary_result_verified": False,
        "primary_result_note": (
            "This audit measures stored data only. Verify official primary results and the complete advancing roster "
            "before queueing post-primary research."
        ),
    }


@mcp.tool(structured_output=False)
async def audit_race_assets(
    race_ids: List[str],
    persist: bool = False,
    max_urls_per_race: int = 100,
) -> Dict[str, Any]:
    """Probe source/photo reachability and image content types for selected races."""
    return await _client().post(
        "/api/races/asset-audit",
        json={
            "race_ids": race_ids,
            "persist": persist,
            "max_urls_per_race": max_urls_per_race,
        },
    )


#: Literal junk a model sometimes leaves behind, matched exactly.
#:
#: Narrower than ``shared.run_health.PLACEHOLDER_JUNK_MARKERS`` on purpose, and
#: the difference is the scan, not the judgement: run_health tests one stance
#: string, while this walks every string in a whole draft. Markers that are junk
#: as a stance but plausible as some other field's value — "none", "na", "test" —
#: would block publication over a legitimate district or party here, so they stay
#: out. Everything below is junk wherever it appears.
_PLACEHOLDER_VALUES = frozenset(
    {
        "DRAFT",
        "TODO",
        "TBD",
        "PLACEHOLDER",
        "WIP",
        "FIXME",
        "XXX",
        "DUMMY",
        "LOREM IPSUM",
    }
)


def _contains_placeholder(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().upper() in _PLACEHOLDER_VALUES
    if isinstance(value, list):
        return any(_contains_placeholder(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_placeholder(item) for item in value.values())
    return False


def _is_not_found(exc: BaseException) -> bool:
    """True only when a races-api call failed because the resource does not exist."""
    status = getattr(exc, "status_code", None)
    if status is not None:
        return status == 404
    return bool(re.match(r"races-api 404\b", str(exc)))


#: Placeholder tokens that, appearing *inside* a stance, mean the text was never
#: finished. Upper-case tokens match case-sensitively so ordinary prose ("a draft
#: bill") is not flagged; lorem ipsum matches in any case.
_STANCE_PLACEHOLDER_RE = re.compile(r"\b(?:DRAFT|TODO|TBD|FIXME|PLACEHOLDER)\b|(?i:lorem ipsum)")
_NO_POSITION_PREFIX = "no public position found"


def _stance_quality(draft: Dict[str, Any]) -> Dict[str, Any]:
    """Summarize stance placeholders, the no-position ratio, and empty finance fields.

    Finance can fail silently and leave every candidate's donor/voting summary
    blank, and a stance can carry placeholder text embedded in a sentence that the
    whole-value placeholder check cannot see. None of these block — the API does
    not reject them — but an operator must look before publishing.
    """
    candidates = [c for c in draft.get("candidates") or [] if isinstance(c, dict)]
    placeholder_stances: List[str] = []
    stance_count = 0
    no_position_count = 0
    finance_missing: List[str] = []
    summary_polling: List[str] = []
    for candidate in candidates:
        name = str(candidate.get("name") or "?")
        if summary_contains_polling(candidate.get("summary")):
            summary_polling.append(name)
        issues = candidate.get("issues") if isinstance(candidate.get("issues"), dict) else {}
        for issue, stance_obj in issues.items():
            stance = stance_obj.get("stance") if isinstance(stance_obj, dict) else stance_obj
            if not isinstance(stance, str):
                continue
            stance_count += 1
            if stance.strip().lower().startswith(_NO_POSITION_PREFIX):
                no_position_count += 1
            elif _STANCE_PLACEHOLDER_RE.search(stance):
                placeholder_stances.append(f"{name}:{issue}")
        if not str(candidate.get("donor_summary") or "").strip() or not str(candidate.get("voting_summary") or "").strip():
            finance_missing.append(name)
    # There is no per-step completion record on the draft, so infer that finance
    # was expected: it runs in every issue-research run, and any candidate with a
    # finance summary proves it ran. A discovery-only draft for a new race has
    # neither and is not flagged.
    finance_expected = stance_count > 0 or len(finance_missing) < len(candidates)
    if not finance_expected:
        finance_missing = []
    # The review step grades loaded wording, but forecast- and polling-only runs
    # skip review, so check the site's own voice again before publishing.
    loaded_wording = [field for field, text in iter_site_voice_text(draft) if find_loaded_language(text)]
    return {
        "loaded_wording_fields": loaded_wording,
        "placeholder_stances": placeholder_stances,
        "stance_count": stance_count,
        "no_position_count": no_position_count,
        "no_position_ratio": round(no_position_count / stance_count, 3) if stance_count else None,
        "finance_missing_candidates": finance_missing,
        "summary_polling_candidates": summary_polling,
    }


#: A draft forecast that moves more than this from the published one on an
#: identical poll set is re-reasoning, not new evidence (AR-02 went 58% -> 66%).
_FORECAST_SHIFT_WARNING = 0.05


def _forecast_shift_without_new_polls(draft: Dict[str, Any], published: Dict[str, Any]) -> float | None:
    """The probability shift between published and draft forecasts when their poll sets match, if it is large."""
    if poll_identity(draft.get("polling")) != poll_identity(published.get("polling")):
        return None
    shift = forecast_probability_shift(published.get("forecast"), draft.get("forecast"))
    if shift is None or shift <= _FORECAST_SHIFT_WARNING:
        return None
    return round(shift, 4)


_SINGLE_POLL_SHIFT_WARNING = 0.10


def _forecast_shift_on_one_new_poll(draft: Dict[str, Any], published: Dict[str, Any]) -> float | None:
    """The probability shift when exactly one poll is new since publication and the move is large.

    One added survey (often a near-tie) rarely justifies a double-digit swing; a large move
    then usually means the forecast panel drifted, so the draft deserves a human look.
    """
    new_polls = poll_identity(draft.get("polling")) - poll_identity(published.get("polling"))
    if len(new_polls) != 1:
        return None
    shift = forecast_probability_shift(published.get("forecast"), draft.get("forecast"))
    if shift is None or shift <= _SINGLE_POLL_SHIFT_WARNING:
        return None
    return round(shift, 4)


@mcp.tool(structured_output=False)
async def assess_publish_readiness(race_ids: List[str]) -> Dict[str, Any]:
    """Build a conservative batch publish plan without changing production data.

    Checks draft presence, candidate roster, explicit validation pass, run health,
    pipeline completion, literal placeholder content, and draft-vs-published roster
    changes — including blocking a draft that drops a published candidate without
    being able to evidence the roster it kept. A race is ``ready`` only when it has
    no blockers. Warnings still require human review but do not claim the API would
    reject publication. Among them: ``summary_contains_polling`` (candidate
    summaries quoting polls; see ``summary_polling_candidates``),
    ``loaded_wording_in_site_voice`` (loaded or party-aligned labels; see
    ``loaded_wording_fields``) and
    ``forecast_moved_without_new_polls`` (the draft forecast moved more than five
    points from the published one on an identical poll set) and
    ``forecast_large_move_on_one_new_poll`` (more than ten points on a single new poll).
    """
    client = _client()
    rows: List[Dict[str, Any]] = []
    for race_id in race_ids:
        blockers: List[str] = []
        warnings: List[str] = []
        try:
            draft = await client.get(f"/api/races/{_path_id(race_id)}/data", params={"draft": True})
        except Exception as exc:
            draft = None
            if not _is_not_found(exc):
                blockers.append("draft_lookup_failed")
        published_lookup_failed = False
        try:
            published = await client.get(f"/races/{_path_id(race_id)}")
        except Exception as exc:
            # Only a 404 means "never published". A 500, auth failure, or timeout
            # says nothing about whether a published page exists, so treating it
            # as a first publication would skip every roster-change check.
            published = None
            if not _is_not_found(exc):
                published_lookup_failed = True
                blockers.append("published_lookup_failed")

        stance_quality: Dict[str, Any] = {}
        names = _candidate_names(draft)
        if not isinstance(draft, dict):
            blockers.append("draft_missing")
        else:
            if not names:
                blockers.append("candidate_roster_empty")
            # Mirror the races-api gate (gcs_helpers._assert_publishable_race): a
            # *failed* grade blocks, but an absent one does not. A run that never
            # enabled `review` — discovery/polling/forecast maintenance work — can
            # never produce a grade, so treating absence as a blocker made every
            # such draft look unpublishable when the API would accept it.
            validation = draft.get("validation_grade") if isinstance(draft.get("validation_grade"), dict) else None
            if validation is None:
                warnings.append("validation_absent_unreviewed")
            elif validation.get("passed") is not True:
                blockers.append("validation_not_passed")
            # A flag marked `stale` was written against a roster the race no
            # longer has, so it addresses `candidates[N]` slots now holding
            # different people. It is kept for the audit trail but must not
            # block: otherwise a refresh that corrects a roster inherits the
            # previous run's flags and can never be published.
            error_flags = [
                flag
                for review in draft.get("reviews") or []
                if isinstance(review, dict)
                for flag in review.get("flags") or []
                if isinstance(flag, dict) and flag.get("severity") == "error" and not flag.get("stale")
            ]
            if error_flags:
                blockers.append("unresolved_error_flags")
            if any(isinstance(review, dict) and review.get("stale") for review in draft.get("reviews") or []):
                # Not a blocker, but the operator should know the stored grade
                # reflects a superseded roster and a re-review would refresh it.
                warnings.append("reviews_stale_roster_changed")
            health = draft.get("run_health") if isinstance(draft.get("run_health"), dict) else {}
            verdict = str(health.get("status") or health.get("verdict") or "unknown")
            if verdict == "failed":
                blockers.append("run_health_failed")
            elif verdict in {"degraded", "unknown"}:
                warnings.append(f"run_health_{verdict}")
            pipeline_state = draft.get("pipeline_state") if isinstance(draft.get("pipeline_state"), dict) else {}
            if not pipeline_state.get("complete"):
                # The API allows an incomplete pipeline only when nothing but
                # `review` is outstanding; anything else is a hard rejection.
                remaining = {str(step) for step in pipeline_state.get("remaining_steps") or []}
                if remaining - {"review"}:
                    blockers.append("pipeline_incomplete_beyond_review")
                else:
                    warnings.append("pipeline_not_complete")
            if _contains_placeholder(draft):
                blockers.append("literal_placeholder_content")
            stance_quality = _stance_quality(draft)
            if stance_quality["placeholder_stances"]:
                warnings.append("stance_placeholder_text")
            if stance_quality["finance_missing_candidates"]:
                warnings.append("finance_summaries_missing")
            if stance_quality["no_position_ratio"] is not None and stance_quality["no_position_ratio"] >= 0.5:
                warnings.append("mostly_no_public_position")
            if stance_quality["summary_polling_candidates"]:
                # Summaries are biographies; poll numbers there go stale within days.
                warnings.append("summary_contains_polling")
            if stance_quality["loaded_wording_fields"]:
                # "far-right", "Trump-aligned" and the like in the site's voice.
                warnings.append("loaded_wording_in_site_voice")
            step_failures = pipeline_state.get("step_failures") or []
            if any(
                isinstance(failure, dict) and failure.get("reason") == "roster_verification_failed"
                for failure in step_failures
            ):
                blockers.append("roster_verification_failed")

        published_names = _candidate_names(published)
        if isinstance(draft, dict) and isinstance(published, dict):
            forecast_shift = _forecast_shift_without_new_polls(draft, published)
            if forecast_shift is not None:
                stance_quality["forecast_probability_shift"] = forecast_shift
                warnings.append("forecast_moved_without_new_polls")
            single_poll_shift = _forecast_shift_on_one_new_poll(draft, published)
            if single_poll_shift is not None:
                stance_quality["forecast_probability_shift"] = single_poll_shift
                warnings.append("forecast_large_move_on_one_new_poll")
        if published_lookup_failed:
            pass  # already a blocker; roster comparison is impossible
        elif published is None:
            warnings.append("first_publication")
        elif sorted(names) != sorted(published_names):
            warnings.append("candidate_roster_changes")
            # Dropping a published candidate asserts they are not in this contest,
            # and a run that could not establish the complete field has disclaimed
            # exactly the knowledge that assertion needs.
            #
            # Softened 2026-08-15: this was a hard blocker, which made every
            # post-primary narrowing need either a manual verification pass or a
            # repeat discovery run to clear. That cost more than it caught — a
            # 12-race audit against published primary results found *every* removal
            # correct, including two pre-primary drops that turned out to be a
            # failed ballot-signature bid and a suspended campaign. So an unproven
            # field now warns rather than blocks.
            #
            # Collapsing to a *single* candidate — the fl-house-11-2026 shape — was
            # briefly kept as a hard stop on the theory that a one-candidate page
            # asserts an uncontested seat. That theory does not survive contact with
            # the ballot: seats genuinely go uncontested all the time when a party
            # fields nobody, so one candidate is an ordinary result rather than a
            # suspicious one. Nor is blocking the safe default it looks like — it
            # leaves the *previous* roster live, so a seat that really did go
            # uncontested keeps showing a candidate who is not running. Both
            # outcomes can be wrong; only one of them is fresh.
            #
            # So this path no longer blocks at all. A roster that empties completely
            # is still caught above by `candidate_roster_empty`, which is the case
            # where there is nothing to show rather than something surprising.
            if set(published_names) - set(names) and _roster_completeness_unproven(draft):
                warnings.append("roster_removal_on_unproven_field")
                if len(names) < 2:
                    warnings.append("roster_removal_leaves_single_candidate")
        rows.append(
            {
                "race_id": race_id,
                "ready": not blockers,
                "blockers": blockers,
                "warnings": warnings,
                "draft_candidates": names,
                "published_candidates": published_names,
                "published_exists": published is not None,
                **stance_quality,
            }
        )
    return {
        "rows": rows,
        "ready_race_ids": [row["race_id"] for row in rows if row["ready"]],
        "blocked_race_ids": [row["race_id"] for row in rows if not row["ready"]],
        "all_ready": all(row["ready"] for row in rows),
        "race_count": len(rows),
    }


@mcp.tool(structured_output=False)
async def queue_races(
    race_ids: List[str],
    enabled_steps: List[str],
    cheap_mode: bool | None = True,
    force_fresh: bool | None = None,
    allow_fast_no_change: bool | None = None,
    baseline_source: Literal["latest", "published"] | None = None,
    resume_partial: bool | None = None,
    save_artifact: bool | None = None,
    research_model: str | None = None,
    claude_model: str | None = None,
    gemini_model: str | None = None,
    grok_model: str | None = None,
    minimax_model: str | None = None,
    model_profile: str | None = None,
    model_overrides: Dict[str, str] | None = None,
    review_providers: List[str] | None = None,
    max_candidates: int | None = None,
    candidate_names: List[str] | None = None,
    target_no_info: bool | None = None,
    debug_mode: bool | None = None,
    note: str | None = None,
    goal: str | None = None,
    runner: str | None = "local",
    confirm_large_batch: bool = False,
) -> Dict[str, Any]:
    """Queue one or more races for pipeline processing.

    ``enabled_steps`` is required: there is no implicit step set, because the
    API's fallback includes paid finance/refinement work. For a routine refresh
    use ``refresh_race_core`` instead. For real issue research pass the combined
    set ["issues","finance","refinement","polling","forecast","voter_resources",
    "review","iteration"] — ``issues`` is rejected without ``review``.

    At most 10 races (MAX_MCP_QUEUE_BATCH) per call unless ``confirm_large_batch=True``; queue
    a small batch and verify its results before queuing more.

    Defaults to the cheap `default` profile, routed to the long-lived local Docker
    worker (runner="local"), which is what production uses by design. Pass
    runner="cloud_run" to dispatch the optional one-shot Cloud Run Job instead.
    The expensive `premium` and `custom` model profiles require explicitly passing
    cheap_mode=False. Set baseline_source="published" for a targeted repair
    that must ignore any existing draft; the default "latest" behavior prefers
    a draft and falls back to published data. Set resume_partial=True only when
    the latest draft is a trusted pipeline checkpoint whose completed work-unit
    markers should be preserved instead of deliberately refreshed.
    allow_fast_no_change is an explicit optimization for maintenance workflows;
    it defaults off here so a targeted discovery repair always rechecks roster.
    """
    _require_enabled_steps(enabled_steps, tool="queue_races")
    if len(race_ids) > MAX_MCP_QUEUE_BATCH and not confirm_large_batch:
        raise ValueError(
            f"queue_races received {len(race_ids)} races; the MCP cap is {MAX_MCP_QUEUE_BATCH} per call. "
            "Pipeline runs cost money per candidate — queue a small batch, verify the drafts, then continue. "
            "Pass confirm_large_batch=True only with explicit user sign-off for a larger batch."
        )
    options = _pipeline_options(
        cheap_mode=cheap_mode,
        force_fresh=force_fresh,
        allow_fast_no_change=allow_fast_no_change,
        baseline_source=baseline_source,
        resume_partial=resume_partial,
        save_artifact=save_artifact,
        enabled_steps=enabled_steps,
        research_model=research_model,
        claude_model=claude_model,
        gemini_model=gemini_model,
        grok_model=grok_model,
        minimax_model=minimax_model,
        model_profile=model_profile,
        model_overrides=model_overrides,
        review_providers=review_providers,
        max_candidates=max_candidates,
        candidate_names=candidate_names,
        target_no_info=target_no_info,
        debug_mode=debug_mode,
        note=note,
        goal=goal,
        runner=runner,
    )
    return await _client().post("/api/races/queue", json={"race_ids": race_ids, "options": options})


@mcp.tool(structured_output=False)
async def refresh_race_results(race_ids: List[str], note: str | None = None) -> Dict[str, Any]:
    """Queue the bounded results check on the published baseline. Never publishes."""
    return await queue_races(
        race_ids,
        cheap_mode=True,
        baseline_source="published",
        enabled_steps=["results"],
        note=note or "Election results check.",
    )


@mcp.tool(structured_output=False)
async def publish_race_results(race_ids: List[str]) -> Dict[str, Any]:
    """Publish only the checked result block from each draft; failed races are listed, not published."""
    return await _client().post("/api/results/publish", json={"race_ids": race_ids})


@mcp.tool(structured_output=False)
async def set_race_result(
    race_id: str,
    status: Literal[
        "not_yet_reported", "counting", "too_close", "called", "runoff_required", "rcv_pending", "certified", "unopposed"
    ],
    candidates: List[Dict[str, Any]],
    sources: List[Dict[str, Any]],
    set_by: str,
    pct_reporting: float | None = None,
    winner_name: str | None = None,
    called_by: str | None = None,
    called_at: str | None = None,
    runoff_date: str | None = None,
    correction_note: str | None = None,
    note: str | None = None,
) -> Dict[str, Any]:
    """Set a published race's DRAFT result by hand, when the results step cannot. Never publishes.

    ``candidates`` rows are {name, party?, pct?, votes?} with roster names; ``sources``
    are {url, type: "news"|"government", title?, published_at?}. Copy every count
    exactly from a named source. The same checks as the results step run (roster,
    call needs called_by/called_at and two independent domains, regressions need
    a correction_note), except the unread-counts check. ``set_by`` and the source
    URLs are kept as an audit note on the result. Follow with
    ``publish_race_results`` and ``clear_races_api_cache``.
    """
    payload = {
        "status": status,
        "candidates": candidates,
        "sources": sources,
        "set_by": set_by,
        "pct_reporting": pct_reporting,
        "winner_name": winner_name,
        "called_by": called_by,
        "called_at": called_at,
        "runoff_date": runoff_date,
        "correction_note": correction_note,
        "note": note,
    }
    return await _client().put(f"/api/races/{_path_id(race_id, 'race_id')}/result", json=payload)


@mcp.tool(structured_output=False)
async def get_public_results() -> Dict[str, Any]:
    """Read the published results file that the site shows."""
    return await _client().get("/public/results")


@mcp.tool(structured_output=False)
async def refresh_race_core(
    race_ids: List[str],
    baseline_source: Literal["latest", "published"] = "latest",
    include_images: bool = True,
    include_voter_resources: bool = True,
    cheap_mode: bool = True,
    force_fresh: bool = False,
    debug_mode: bool = True,
    save_artifact: bool = True,
    runner: str = "local",
    note: str | None = None,
    goal: str | None = None,
    confirm_large_batch: bool = False,
) -> Dict[str, Any]:
    """Queue the standard roster-and-race core refresh workflow.

    This is the preferred MCP operation for correcting a suspect roster without
    hand-editing RaceJSON. Discovery verifies the exact-contest roster and
    refreshes candidate summaries/race metadata; optional images then run before
    polling, forecast, and voter-resource refreshes. Debug evidence and artifacts
    default on so roster decisions remain auditable.
    """
    steps = ["discovery"]
    if include_images:
        steps.append("images")
    steps.extend(["polling", "forecast"])
    if include_voter_resources:
        steps.append("voter_resources")
    result = await queue_races(
        race_ids,
        cheap_mode=cheap_mode,
        force_fresh=force_fresh,
        allow_fast_no_change=not force_fresh,
        baseline_source=baseline_source,
        save_artifact=save_artifact,
        enabled_steps=steps,
        debug_mode=debug_mode,
        note=note or "Pipeline-driven core refresh: roster, summaries, polling, forecast, and resources.",
        goal=goal
        or (
            "Verify the exact office/district roster from current-cycle evidence, remove wrong-contest contamination, "
            "refresh candidate summaries, then update polling and the evidence-backed forecast."
        ),
        runner=runner,
        confirm_large_batch=confirm_large_batch,
    )
    return {**result, "mode": "core_refresh", "enabled_steps": steps}


@mcp.tool(structured_output=False)
async def run_race(
    race_id: str,
    enabled_steps: List[str],
    cheap_mode: bool | None = True,
    force_fresh: bool | None = None,
    baseline_source: Literal["latest", "published"] | None = None,
    debug_mode: bool | None = None,
    note: str | None = None,
    goal: str | None = None,
    runner: str | None = "local",
) -> Dict[str, Any]:
    """Queue a single race for pipeline processing.

    ``enabled_steps`` is required (see ``queue_races``); use ``refresh_race_core``
    for a routine refresh. Defaults to the cheap `default` profile, routed to the
    long-lived local Docker worker (runner="local"), which is what production uses
    by design. Pass runner="cloud_run" to dispatch the optional one-shot Cloud Run
    Job instead. Set baseline_source="published" to ignore an existing draft when
    performing a targeted repair.
    """
    _require_enabled_steps(enabled_steps, tool="run_race")
    options = _pipeline_options(
        cheap_mode=cheap_mode,
        force_fresh=force_fresh,
        baseline_source=baseline_source,
        enabled_steps=enabled_steps,
        debug_mode=debug_mode,
        note=note,
        goal=goal,
        runner=runner,
    )
    return await _client().post(f"/api/races/{_path_id(race_id)}/run", json=options)


@mcp.tool(structured_output=False)
async def publish_race(race_id: str) -> Dict[str, Any]:
    """Publish one draft only after the conservative readiness check passes."""
    readiness = await assess_publish_readiness([race_id])
    if not readiness.get("all_ready"):
        return {
            "published": [],
            "errors": [{"race_id": race_id, "error": "Publish-readiness blockers remain"}],
            "readiness": readiness,
        }
    result = await _client().post(f"/api/races/{_path_id(race_id)}/publish")
    return {**result, "readiness": readiness}


@mcp.tool(structured_output=False)
async def publish_races(race_ids: List[str]) -> Dict[str, Any]:
    """Publish a batch only when every requested draft passes readiness checks."""
    readiness = await assess_publish_readiness(race_ids)
    if not readiness.get("all_ready"):
        return {
            "published": [],
            "errors": [
                {"race_id": race_id, "error": "Publish-readiness blockers remain"}
                for race_id in readiness.get("blocked_race_ids") or []
            ],
            "readiness": readiness,
        }
    result = await _client().post("/api/races/publish", json={"race_ids": race_ids})
    return {**result, "readiness": readiness}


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


# NOTE: trigger_web_deploy was removed. The Cloudflare Pages deploy already
# fires automatically on every push to main (cloudflare-deploy.yaml runs on
# workflow_run after CI), and the agent permission layer auto-denied the manual
# tool, so it was redundant and uninvokable in practice. Trigger a deploy with a
# normal git push, or `gh workflow run cloudflare-deploy.yaml` if a manual run is
# needed.


@mcp.tool(structured_output=False)
async def unpublish_race(race_id: str, confirm: bool = False) -> Dict[str, Any]:
    """Remove a race from public published data while keeping its draft. Requires confirm=True."""
    _require_confirm(confirm, action="unpublish_race")
    return await _client().post(f"/api/races/{_path_id(race_id)}/unpublish")


@mcp.tool(structured_output=False)
async def recheck_race(race_id: str) -> Dict[str, Any]:
    """Reconcile one race status from storage and Firestore state."""
    return await _client().post(f"/api/races/{_path_id(race_id)}/recheck")


@mcp.tool(structured_output=False)
async def recheck_all_races() -> Dict[str, Any]:
    """Reconcile all race statuses through bounded cursor pages."""
    client = _client()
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


_US_STATES: Dict[str, str] = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
    "DC": "District of Columbia",
}
_STATE_NAME_TO_ABBR: Dict[str, str] = {v.lower(): k for k, v in _US_STATES.items()}


def _normalize_state(query: str) -> Tuple[str, str]:
    """Return (abbreviation, full_name) for a state query string."""
    q = query.strip()
    upper = q.upper()
    if upper in _US_STATES:
        return upper, _US_STATES[upper]
    lower = q.lower()
    if lower in _STATE_NAME_TO_ABBR:
        abbr = _STATE_NAME_TO_ABBR[lower]
        return abbr, _US_STATES[abbr]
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


@mcp.tool(structured_output=False)
async def delete_race(race_id: str, confirm: bool = False) -> Dict[str, Any]:
    """Delete active race data and its Firestore record after archival. Requires confirm=True.

    Existing draft/published artifacts are copied to retired version storage
    first; the API refuses deletion if archival fails. Use ``unpublish_race``
    instead if you only want to hide a race from public view.
    """
    _require_confirm(confirm, action="delete_race")
    return await _client().delete(f"/api/races/{_path_id(race_id)}")


@mcp.tool(structured_output=False)
async def delete_draft(race_id: str, confirm: bool = False) -> Dict[str, Any]:
    """Delete only the draft version of a race from GCS, keeping the published page and Firestore record.

    Requires confirm=True.
    """
    _require_confirm(confirm, action="delete_draft")
    return await _client().delete(f"/api/races/{_path_id(race_id)}/draft")


@mcp.tool(structured_output=False)
async def sleep(seconds: float) -> Dict[str, Any]:
    """Pause execution for the given number of seconds (max 300).

    Useful for waiting between polling operations, rate-limiting retries, or giving the pipeline
    time to process before checking results.
    """
    import asyncio

    clamped = min(max(0, seconds), 300)
    await asyncio.sleep(clamped)
    return {"slept_seconds": clamped}


@mcp.tool(structured_output=False)
async def cancel_race(race_id: str) -> Dict[str, Any]:
    """Cancel a queued or running race."""
    return await _client().post(f"/api/races/{_path_id(race_id)}/cancel")


@mcp.tool(structured_output=False)
async def get_queue(active_only: bool = False, limit: int = 200) -> Dict[str, Any]:
    """List queue items."""
    return await _client().get("/api/queue", params={"active_only": active_only, "limit": limit})


@mcp.tool(structured_output=False)
async def list_runs(limit: int = 50) -> Dict[str, Any]:
    """List recent pipeline runs."""
    return await _client().get("/runs", params={"limit": limit})


@mcp.tool(structured_output=False)
async def list_active_runs() -> Dict[str, Any]:
    """List currently pending or running pipeline runs."""
    return await _client().get("/runs/active")


@mcp.tool(structured_output=False)
async def get_run(run_id: str) -> Dict[str, Any]:
    """Fetch a pipeline run record."""
    return await _client().get(f"/runs/{_path_id(run_id, 'run_id')}")


@mcp.tool(structured_output=False)
async def get_run_logs(
    run_id: str,
    cursor: str | None = None,
    limit: int = 1000,
    since: int | None = None,
) -> Dict[str, Any]:
    """Fetch a bounded page of logs using the prior response's opaque cursor.

    ``since`` remains available for legacy callers, but cursor polling avoids
    repeatedly reading and billing the complete Firestore log collection.
    """
    params: Dict[str, Any] = {"limit": max(1, min(limit, 5000))}
    if cursor is not None:
        params["cursor"] = cursor
    elif since is not None:
        params["since"] = max(0, since)
    return await _client().get(f"/runs/{_path_id(run_id, 'run_id')}/logs", params=params)


@mcp.tool(structured_output=False)
async def get_run_diagnostics(run_id: str) -> Dict[str, Any]:
    """Return normalized diagnostics and health evidence for one pipeline run."""
    return await _client().get(f"/runs/{_path_id(run_id, 'run_id')}/diagnostics")


@mcp.tool(structured_output=False)
async def list_race_runs(race_id: str) -> Dict[str, Any]:
    """List stored run history for one race."""
    return await _client().get(f"/api/races/{_path_id(race_id)}/runs")


@mcp.tool(structured_output=False)
async def get_race_run(race_id: str, run_id: str) -> Dict[str, Any]:
    """Return one race-scoped run record."""
    return await _client().get(f"/api/races/{_path_id(race_id)}/runs/{_path_id(run_id, 'run_id')}")


@mcp.tool(structured_output=False)
async def list_race_versions(race_id: str) -> Dict[str, Any]:
    """List restorable historical RaceJSON versions for one race."""
    return await _client().get(f"/api/races/{_path_id(race_id)}/versions")


@mcp.tool(structured_output=False)
async def get_race_version(race_id: str, filename: str) -> Dict[str, Any]:
    """Read one historical RaceJSON version without restoring it."""
    return await _client().get(f"/api/races/{_path_id(race_id)}/versions/{_path_id(filename, 'version')}")


@mcp.tool(structured_output=False)
async def restore_race_version(race_id: str, filename: str, confirm: bool = False) -> Dict[str, Any]:
    """Restore one historical version as the current draft. This mutates draft state; requires confirm=True."""
    _require_confirm(confirm, action="restore_race_version")
    return await _client().post(f"/api/races/{_path_id(race_id)}/versions/{_path_id(filename, 'version')}/restore")


@mcp.tool(structured_output=False)
async def cancel_run(run_id: str) -> Dict[str, Any]:
    """Cancel an active pipeline run. Never deletes anything.

    Uses POST /runs/{run_id}/cancel, which returns 409 when the run already
    finished, so a stale cancel can never destroy a completed run's history.
    """
    return await _client().post(f"/runs/{_path_id(run_id, 'run_id')}/cancel")


@mcp.tool(structured_output=False)
async def delete_finished_run(run_id: str) -> Dict[str, Any]:
    """Permanently delete a FINISHED run record and its logs (destructive).

    Refuses active runs; use `cancel_run` for those. Deleted run history and
    logs cannot be recovered.
    """
    run = await _client().get(f"/runs/{_path_id(run_id, 'run_id')}")
    status = str((run or {}).get("status") or "")
    if status in {"pending", "running"}:
        raise ValueError(f"Run {run_id} is still {status}; use cancel_run instead of deleting it")
    return await _client().delete(f"/runs/{_path_id(run_id, 'run_id')}")


@mcp.tool(structured_output=False)
async def get_pipeline_metrics(limit: int = 50) -> Dict[str, Any]:
    """Return recent pipeline cost/token records."""
    return await _client().get("/pipeline/metrics", params={"limit": limit})


@mcp.tool(structured_output=False)
async def get_pipeline_metrics_summary() -> Dict[str, Any]:
    """Return aggregate pipeline cost stats."""
    return await _client().get("/pipeline/metrics/summary")


@mcp.tool(structured_output=False)
async def get_gcp_pipeline_costs(days: int = 30) -> Dict[str, Any]:
    """Return infrastructure-side GCP pipeline costs for the requested lookback."""
    return await _client().get("/pipeline/gcp-costs", params={"days": days})


@mcp.tool(structured_output=False)
async def summarize_run_costs(run_ids: List[str]) -> Dict[str, Any]:
    """Aggregate cost, token, and status data across many pipeline run IDs in one call.

    Prefers normalized provider-backed pipeline metric records, then falls back
    to raw run fields or nested payload.agent_metrics estimates. Returns one row
    per run plus rolled-up status counts, failed/active IDs, and batch totals.

    Useful for auditing a batch of pipeline runs (e.g. tracking progress and spend across a
    multi-race repair effort) without manually calling get_run once per run and hand-
    aggregating the JSON into a scratch file. A run ID that no longer exists is reported
    with status "missing" rather than raising, so one bad ID doesn't abort the whole batch.
    """
    client = _client()
    rows: List[Dict[str, Any]] = []
    status_counts: Dict[str, int] = {}
    total_cost = 0.0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    metric_records: Dict[str, Dict[str, Any]] = {}
    try:
        metrics_response = await client.get("/pipeline/metrics", params={"limit": 500})
        if isinstance(metrics_response, dict):
            metric_records = {
                str(record.get("run_id")): record
                for record in metrics_response.get("records", [])
                if isinstance(record, dict) and record.get("run_id")
            }
    except Exception:
        metric_records = {}

    for run_id in run_ids:
        try:
            raw = await client.get(f"/runs/{_path_id(run_id, 'run_id')}")
        except Exception:
            raw = None

        if not isinstance(raw, dict):
            rows.append({"run_id": run_id, "status": "missing"})
            status_counts["missing"] = status_counts.get("missing", 0) + 1
            continue

        metric = metric_records.get(run_id, {})
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        agent_metrics = raw.get("agent_metrics") if isinstance(raw.get("agent_metrics"), dict) else {}
        if not agent_metrics and isinstance(payload.get("agent_metrics"), dict):
            agent_metrics = payload["agent_metrics"]

        status = raw.get("status") or "unknown"
        race_id = raw.get("race_id") or payload.get("race_id") or metric.get("race_id") or ""

        model_breakdown = metric.get("model_breakdown")
        if not isinstance(model_breakdown, dict):
            model_breakdown = raw.get("model_breakdown")
        if not isinstance(model_breakdown, dict):
            model_breakdown = agent_metrics.get("model_breakdown")
        if not isinstance(model_breakdown, dict):
            model_breakdown = {}

        exact_cost = metric.get("cost_usd")
        if exact_cost is None:
            exact_cost = raw.get("cost_usd")
        if exact_cost is None:
            exact_cost = agent_metrics.get("cost_usd")
        cost_raw = exact_cost
        if cost_raw is None:
            cost_raw = metric.get("estimated_usd")
        if cost_raw is None:
            cost_raw = raw.get("estimated_usd")
        if cost_raw is None:
            cost_raw = agent_metrics.get("estimated_usd")
        try:
            cost = float(cost_raw) if cost_raw is not None else 0.0
        except (TypeError, ValueError):
            cost = 0.0

        prompt_raw = metric.get("prompt_tokens")
        if prompt_raw is None:
            prompt_raw = raw.get("prompt_tokens")
        if prompt_raw is None:
            prompt_raw = agent_metrics.get("prompt_tokens")
        completion_raw = metric.get("completion_tokens")
        if completion_raw is None:
            completion_raw = raw.get("completion_tokens")
        if completion_raw is None:
            completion_raw = agent_metrics.get("completion_tokens")
        try:
            prompt_tokens = int(prompt_raw) if prompt_raw is not None else 0
        except (TypeError, ValueError):
            prompt_tokens = 0
        try:
            completion_tokens = int(completion_raw) if completion_raw is not None else 0
        except (TypeError, ValueError):
            completion_tokens = 0
        if prompt_raw is None or completion_raw is None:
            model_prompt_tokens = 0
            model_completion_tokens = 0
            for model_stats in model_breakdown.values():
                if not isinstance(model_stats, dict):
                    continue
                try:
                    model_prompt_tokens += int(model_stats.get("prompt_tokens") or 0)
                except (TypeError, ValueError):
                    pass
                try:
                    model_completion_tokens += int(model_stats.get("completion_tokens") or 0)
                except (TypeError, ValueError):
                    pass
            if prompt_raw is None:
                prompt_tokens = model_prompt_tokens
            if completion_raw is None:
                completion_tokens = model_completion_tokens

        cost_source = metric.get("cost_source") or raw.get("cost_source") or agent_metrics.get("cost_source")
        if not cost_source:
            cost_source = "provider" if exact_cost is not None else "estimated"

        rows.append(
            {
                "run_id": run_id,
                "race_id": race_id,
                "status": status,
                "cost": cost,
                "has_cost": cost > 0,
                "cost_source": cost_source,
                "model_breakdown": model_breakdown,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "duration_s": metric.get("duration_s") or raw.get("duration_s") or agent_metrics.get("duration_s"),
                "continuation_count": raw.get("continuation_count") or 0,
                "search_calls": metric.get("search_calls")
                or raw.get("search_calls")
                or agent_metrics.get("search_calls")
                or metric.get("serper_calls")
                or raw.get("serper_calls")
                or agent_metrics.get("serper_calls")
                or 0,
                "search_budget_blocked": metric.get("search_budget_blocked")
                or raw.get("search_budget_blocked")
                or agent_metrics.get("search_budget_blocked")
                or 0,
                "token_budget_nudges": metric.get("token_budget_nudges")
                or raw.get("token_budget_nudges")
                or agent_metrics.get("token_budget_nudges")
                or 0,
            }
        )
        status_counts[status] = status_counts.get(status, 0) + 1
        total_cost += cost
        total_prompt_tokens += prompt_tokens
        total_completion_tokens += completion_tokens

    failed_run_ids = [row["run_id"] for row in rows if row.get("status") == "failed"]
    active_run_ids = [row["run_id"] for row in rows if row.get("status") in ("pending", "running")]

    return {
        "rows": rows,
        "status_counts": status_counts,
        "failed_run_ids": failed_run_ids,
        "active_run_ids": active_run_ids,
        "totals": {
            "cost": total_cost,
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "run_count": len(run_ids),
        },
    }


@mcp.tool(structured_output=False)
async def clear_races_api_cache() -> Dict[str, Any]:
    """Clear the races-api in-memory response cache."""
    return await _client().post("/cache/clear")


@mcp.tool(structured_output=False)
async def get_analytics_overview(hours: int = 24) -> Dict[str, Any]:
    """Fetch request analytics overview for the last N hours."""
    return await _client().get("/analytics/overview", params={"hours": hours})


@mcp.tool(structured_output=False)
async def get_race_analytics(hours: int = 24) -> Dict[str, Any]:
    """Fetch per-race request analytics for the last N hours."""
    return await _client().get("/analytics/races", params={"hours": hours})


@mcp.tool(structured_output=False)
async def get_analytics_timeseries(hours: int = 24, bucket_minutes: int = 60) -> Dict[str, Any]:
    """Fetch bucketed request analytics for charting."""
    return await _client().get("/analytics/timeseries", params={"hours": hours, "bucket": bucket_minutes})


@mcp.tool(structured_output=False)
async def get_traffic_analytics(hours: int = 24) -> Dict[str, Any]:
    """Fetch static-site page views, visits, pages, referrers, countries, and devices."""
    return await _client().get("/analytics/traffic", params={"hours": hours})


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


@mcp.tool(structured_output=False)
async def publish_chamber_forecasts() -> Dict[str, Any]:
    """Publish the remotely saved draft chamber forecasts (copy draft -> published)."""
    res = await _client().post("/api/races/chamber_forecasts/publish")
    return {"success": True, "api_response": res}


@mcp.tool(structured_output=False)
async def review_chamber_forecast_drafts() -> Dict[str, Any]:
    """Compare the draft chamber forecasts against the published ones to highlight changes."""
    client = _client()
    try:
        draft = await client.get("/api/races/chamber_forecasts/draft")
    except Exception as e:
        return {"success": False, "error": f"Failed to load draft forecasts: {e}"}

    try:
        published = await client.get("/races/chamber_forecasts")
    except Exception:
        published = None

    if not published:
        return {"draft": draft, "message": "No published forecasts found. Draft represents first-time narrative."}

    # Build comparisons
    changes = {}
    for chamber_id in ["house", "senate", "governors"]:
        draft_ch = draft.get("chambers", {}).get(chamber_id, {})
        pub_ch = published.get("chambers", {}).get(chamber_id, {})

        changes[chamber_id] = {
            "control_party": {
                "before": pub_ch.get("control_party"),
                "after": draft_ch.get("control_party"),
            },
            "control_probability": {
                "before": pub_ch.get("control_probability"),
                "after": draft_ch.get("control_probability"),
            },
            "expected_seats": {
                "before": pub_ch.get("expected_seats"),
                "after": draft_ch.get("expected_seats"),
            },
            "narrative_changed": pub_ch.get("narrative") != draft_ch.get("narrative"),
        }

    return {"changes": changes, "draft": draft, "published": published}


@mcp.tool(structured_output=False)
async def generate_chamber_forecasts(
    model: str = DEFAULT_CHAMBER_FORECAST_MODEL,
    review: bool = False,
    goal: str | None = None,
    panel: bool = True,
    chambers: List[str] | None = None,
) -> Dict[str, Any]:
    """Automatically generate chamber-level forecast narratives using an LLM on the remote races-api backend.

    By default (``panel=True``) each chamber note is drafted independently by the chamber panel of flagship models
    and merged by the synthesis model, which holds every claim to the computed numbers; the response lists who
    drafted and merged each chamber under ``panel``. Pass ``panel=False`` to have ``model`` write each note alone.

    Set ``review=True`` to run a second pass that re-reads each drafted narrative against the same forecast data
    and rewrites claims that contradict it — for instance describing a seat as defended by the party that does not
    hold it. It costs one extra LLM call per chamber and reports what it changed under ``review_corrections``.

    ``goal`` is an optional editorial steer for that pass, e.g. "lead with the tipping-point races". Factual
    corrections always take precedence over it. It requires ``review=True``.

    ``chambers`` (any of "house", "senate", "governors") regenerates only those notes; the others keep the
    current draft's text. Use it to redo one chamber whose note came out wrong without re-rolling the rest.
    """
    client = _client()
    payload: Dict[str, Any] = {"model": model, "review": review, "panel": panel}
    if goal:
        payload["goal"] = goal
    if chambers:
        payload["chambers"] = chambers
    res = await client.post("/api/races/chamber_forecasts/generate", json=payload)
    return {"success": True, "api_response": res}


def _validate_chamber_forecast_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    schema_version = data.get("schema_version")
    if schema_version != "chamber_forecasts.v2":
        return {"success": False, "error": f"Expected schema_version chamber_forecasts.v2, got {schema_version}"}

    chambers = data.get("chambers", {})
    expected_totals = {"house": 435, "senate": 100, "governors": 50}
    required_fields = [
        "seat_distribution",
        "bottom_line",
        "why_party_favored",
        "opposing_party_path",
        "key_uncertainty",
    ]

    summary: Dict[str, Any] = {}
    for chamber_id, expected_total in expected_totals.items():
        chamber = chambers.get(chamber_id, {})
        if not chamber:
            return {"success": False, "error": f"{chamber_id} chamber forecast missing"}

        projected = chamber.get("projected_seats", {})
        total_projected = sum(projected.values())
        if total_projected != expected_total:
            return {
                "success": False,
                "error": f"{chamber_id} projected seats must sum to {expected_total}, got {total_projected}",
            }

        for field in required_fields:
            if field not in chamber:
                return {"success": False, "error": f"{chamber_id} chamber forecast missing required field: {field}"}
        if not chamber.get("seat_distribution"):
            return {"success": False, "error": f"{chamber_id} chamber forecast must include seat_distribution data"}

        summary[chamber_id] = {
            "control_party": chamber.get("control_party"),
            "projected_seats": projected,
            "expected_seats": chamber.get("expected_seats"),
            "seat_distribution_count": len(chamber.get("seat_distribution") or {}),
        }

    senate = chambers["senate"]
    if senate.get("vp_tiebreak_party") != "Republican":
        return {"success": False, "error": "Senate chamber forecast missing Republican VP tie-break assumption"}
    senate_projected = senate.get("projected_seats", {})
    if senate_projected.get("Democratic") == 50 and senate_projected.get("Republican") == 50:
        if senate.get("control_party") != "Republican":
            return {"success": False, "error": "Senate 50-50 projected split must result in Republican control"}

    return {"success": True, "message": "Chamber forecasts validation passed successfully.", "chambers": summary}


@mcp.tool(structured_output=False)
async def sync_kalshi_markets(dry_run: bool = False) -> Dict[str, Any]:
    """Synchronize Kalshi election betting market catalog mapping data."""
    from scripts.sync_kalshi_catalog import sync_kalshi_catalog

    return sync_kalshi_catalog(dry_run=dry_run)


@mcp.tool(structured_output=False)
async def verify_live_forecast_page_data() -> Dict[str, Any]:
    """Check deployed or local live static endpoints and verify forecast bundle properties."""
    try:
        data = await _client().get("/races/chamber_forecasts")
        validation = _validate_chamber_forecast_payload(data)
        if not validation.get("success"):
            return validation
        return {
            "success": True,
            "schema_version": data.get("schema_version"),
            "updated_at": data.get("updated_at"),
            "chambers": validation.get("chambers"),
        }
    except Exception as e:
        return {"success": False, "error": f"Failed to connect to API: {e}"}


@mcp.tool(structured_output=False)
async def queue_officials(
    slugs: List[str],
    steps: List[str],
    max_usd: float,
    execute: bool = False,
    max_usd_per_official: float | None = None,
    baselines: Dict[str, str] | None = None,
    fresh: bool = False,
) -> Dict[str, Any]:
    """Estimate research on sitting officials, and queue it only with execute=True. Costs money when executed.

    Ask the user before execute=True, and show them the estimate first. steps is
    explicit: ["summary","actions","issues","review","iteration"] is a full run,
    and "issues" needs "review". max_usd is a hard cap for the whole batch; the
    total budget (get_officials_budget) applies on top. At most 10 officials per
    call: check the drafts before queuing more. baselines maps a slug to a
    published race whose research on the same person may be reused. Runs need the
    local Docker worker. Nothing is published automatically.
    """
    if not isinstance(slugs, list) or not 1 <= len(slugs) <= MAX_OFFICIALS_PER_BATCH:
        raise ValueError(f"queue_officials takes 1 to {MAX_OFFICIALS_PER_BATCH} slugs per call")
    if isinstance(max_usd, bool) or not isinstance(max_usd, (int, float)) or not 0 < max_usd < float("inf"):
        raise ValueError("queue_officials requires max_usd, a positive dollar cap for the whole batch")
    body: Dict[str, Any] = {
        "slugs": [validate_official_slug(slug) for slug in slugs],
        "steps": normalize_official_steps(steps),
        "max_usd": max_usd,
        "dry_run": execute is not True,
        "fresh": fresh,
        "baselines": baselines or {},
    }
    if max_usd_per_official is not None:
        body["max_usd_per_official"] = max_usd_per_official
    return await _client().post("/api/officials/queue", json=body)


@mcp.tool(structured_output=False)
async def get_officials_budget() -> Dict[str, Any]:
    """Spending so far on officials research, and what its total cap leaves."""
    return await _client().get("/api/officials/budget")


@mcp.tool(structured_output=False)
async def list_official_drafts() -> Dict[str, Any]:
    """Slugs of officials with a research draft, and of those published."""
    return await _client().get("/api/officials/drafts")


@mcp.tool(structured_output=False)
async def get_official_draft(slug: str) -> Dict[str, Any]:
    """One official's research draft and what still blocks publishing it."""
    return await _client().get(f"/api/officials/drafts/{validate_official_slug(slug)}")


@mcp.tool(structured_output=False)
async def publish_official(slug: str) -> Dict[str, Any]:
    """Publish one reviewed draft. The API refuses drafts that are incomplete or failed review."""
    return await _client().post(f"/api/officials/{validate_official_slug(slug)}/publish")


@mcp.tool(structured_output=False)
async def unpublish_official(slug: str, confirm: bool = False) -> Dict[str, Any]:
    """Remove an official's published research (the draft stays). Requires confirm=True."""
    _require_confirm(confirm, action=f"Unpublishing {slug}")
    return await _client().post(f"/api/officials/{validate_official_slug(slug)}/unpublish")


def main() -> None:
    """Run the MCP server."""
    transport = os.getenv("SMARTERVOTE_MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)


if __name__ == "__main__":
    main()
