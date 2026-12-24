"""Research planning, repair plans and result checkpoints."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any, Dict, List, Literal

from smartervote_mcp import app
from smartervote_mcp.app import mcp, path_id
from smartervote_mcp.tools.analytics import load_race_demand
from smartervote_mcp.tools.catalog import list_admin_races
from smartervote_mcp.tools.ratings import closeness_rank, competitiveness_band


@mcp.tool(structured_output=False)
async def get_research_manifest() -> Dict[str, Any]:
    """Return the authoritative 2026 planning manifest and known exclusions."""
    return await app.races_api().get("/api/research/manifest")


@mcp.tool(structured_output=False)
async def get_research_program_status(include_rows: bool = True) -> Dict[str, Any]:
    """Return provenance-safe discovery/issue status for the complete manifest.

    Published and draft artifact health are returned separately; ``latest`` is
    explicitly labelled. The endpoint internalizes manifest coverage and
    pagination, so its summary cannot accidentally count only one catalog page.
    Per-race and program totals distinguish discovery, refresh, issue, targeted,
    and full-run spend.
    """
    return await app.races_api().get("/api/research/status", params={"include_rows": include_rows})


@mcp.tool(structured_output=False)
async def get_research_result_checkpoint(race_id: str) -> Dict[str, Any]:
    """Read the official-result checkpoint for one race without changing state."""
    return await app.races_api().get(f"/api/research/checkpoints/{path_id(race_id)}")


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
    return await app.races_api().put(
        f"/api/research/checkpoints/{path_id(race_id)}",
        json={key: value for key, value in payload.items() if value is not None},
    )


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
    return await app.races_api().post("/api/races/repair-plan", json={"race_ids": race_ids})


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
    catalog_response, demand = await asyncio.gather(list_admin_races(), load_race_demand(traffic_hours))
    catalog_rows = catalog_response.get("races", []) if isinstance(catalog_response, dict) else []
    catalog_by_id = {
        str(row.get("race_id") or row.get("id")): row
        for row in catalog_rows
        if isinstance(row, dict) and (row.get("race_id") or row.get("id"))
    }
    if race_ids:
        requested_ids = list(dict.fromkeys(str(race_id).strip() for race_id in race_ids if str(race_id).strip()))
    else:
        requested_ids = sorted(race_id for race_id in catalog_by_id if race_id != "chamber_forecasts")

    batch_size = max(1, min(int(batch_size), 100))
    plans: List[Dict[str, Any]] = []
    missing_race_ids: List[str] = []
    client = app.races_api()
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
    for plan in plans:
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
                "competitiveness_band": competitiveness_band(forecast_rating),
                "freshness": catalog.get("freshness"),
                "updated_utc": catalog.get("updated_utc"),
                "published": bool(catalog.get("published_exists")),
                "has_unpublished_changes": bool(catalog.get("has_unpublished_changes")),
                "last_run_status": catalog.get("last_run_status"),
                "pageviews": demand.pageviews.get(race_id, 0),
                "api_requests": demand.api_requests.get(race_id, 0),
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

    issue_rows = [row for row in rows if row["issue_research_required"]]
    scheduled_issue_rows = sorted(
        issue_rows,
        key=lambda row: (
            closeness_rank(row["forecast_rating"]),
            -max(row["pageviews"], row["api_requests"]),
            row["race_id"],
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
    for band_name, ranks in (("tossup_tilt", (0, 1)), ("lean", (2,))):
        race_ids_for_band = sorted(row["race_id"] for row in rows if closeness_rank(row["forecast_rating"]) in ranks)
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
            "workstreams": dict(Counter(row["workstream"] for row in rows)),
            "competitiveness": dict(Counter(row["competitiveness_band"] for row in rows)),
            "issue_research_by_competitiveness": dict(Counter(row["competitiveness_band"] for row in issue_rows)),
        },
        "missing_race_ids": list(dict.fromkeys(missing_race_ids)),
        "traffic_hours": traffic_hours,
        "traffic_configured": demand.traffic.get("configured") is True,
        "traffic_error": demand.traffic.get("error"),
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
    return await app.races_api().post(
        "/api/races/asset-audit",
        json={
            "race_ids": race_ids,
            "persist": persist,
            "max_urls_per_race": max_urls_per_race,
        },
    )
