"""Chamber forecasts and prediction markets."""

from __future__ import annotations

from typing import Any, Dict, List

from shared.model_catalog import DEFAULT_CHAMBER_FORECAST_MODEL
from smartervote_mcp import app
from smartervote_mcp.app import mcp


@mcp.tool(structured_output=False)
async def publish_chamber_forecasts() -> Dict[str, Any]:
    """Publish the remotely saved draft chamber forecasts (copy draft -> published)."""
    res = await app.races_api().post("/api/races/chamber_forecasts/publish")
    return {"success": True, "api_response": res}


@mcp.tool(structured_output=False)
async def review_chamber_forecast_drafts() -> Dict[str, Any]:
    """Compare the draft chamber forecasts against the published ones to highlight changes."""
    client = app.races_api()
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
    client = app.races_api()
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
        data = await app.races_api().get("/races/chamber_forecasts")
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
