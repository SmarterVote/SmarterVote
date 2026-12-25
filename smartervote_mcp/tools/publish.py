"""Publishing, unpublishing, deleting and restoring races."""

from __future__ import annotations

from typing import Any, Dict, List, Literal

from smartervote_mcp import app
from smartervote_mcp.app import mcp, path_id, require_confirm
from smartervote_mcp.tools.readiness import assess_publish_readiness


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
    result = await app.races_api().post(f"/api/races/{path_id(race_id)}/publish")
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
    result = await app.races_api().post("/api/races/publish", json={"race_ids": race_ids})
    return {**result, "readiness": readiness}


@mcp.tool(structured_output=False)
async def unpublish_race(race_id: str, confirm: bool = False) -> Dict[str, Any]:
    """Remove a race from public published data while keeping its draft. Requires confirm=True."""
    require_confirm(confirm, action="unpublish_race")
    return await app.races_api().post(f"/api/races/{path_id(race_id)}/unpublish")


@mcp.tool(structured_output=False)
async def delete_race(race_id: str, confirm: bool = False) -> Dict[str, Any]:
    """Delete active race data and its Firestore record after archival. Requires confirm=True.

    Existing draft/published artifacts are copied to retired version storage
    first; the API refuses deletion if archival fails. Use ``unpublish_race``
    instead if you only want to hide a race from public view.
    """
    require_confirm(confirm, action="delete_race")
    return await app.races_api().delete(f"/api/races/{path_id(race_id)}")


@mcp.tool(structured_output=False)
async def delete_draft(race_id: str, confirm: bool = False) -> Dict[str, Any]:
    """Delete only the draft version of a race from GCS, keeping the published page and Firestore record.

    Requires confirm=True.
    """
    require_confirm(confirm, action="delete_draft")
    return await app.races_api().delete(f"/api/races/{path_id(race_id)}/draft")


@mcp.tool(structured_output=False)
async def publish_race_results(race_ids: List[str]) -> Dict[str, Any]:
    """Publish only the checked result block from each draft; failed races are listed, not published."""
    return await app.races_api().post("/api/results/publish", json={"race_ids": race_ids})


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

    ``candidates`` rows are {name, party?, pct?, votes?, unlisted?} with roster names.
    For someone on the ballot whom the race does not list, set ``unlisted`` true and
    give party and votes; the row shows with no profile and cannot win. ``sources``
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
    return await app.races_api().put(f"/api/races/{path_id(race_id, 'race_id')}/result", json=payload)


@mcp.tool(structured_output=False)
async def get_public_results() -> Dict[str, Any]:
    """Read the published results file that the site shows."""
    return await app.races_api().get("/public/results")


@mcp.tool(structured_output=False)
async def list_race_versions(race_id: str) -> Dict[str, Any]:
    """List restorable historical RaceJSON versions for one race."""
    return await app.races_api().get(f"/api/races/{path_id(race_id)}/versions")


@mcp.tool(structured_output=False)
async def get_race_version(race_id: str, filename: str) -> Dict[str, Any]:
    """Read one historical RaceJSON version without restoring it."""
    return await app.races_api().get(f"/api/races/{path_id(race_id)}/versions/{path_id(filename, 'version')}")


@mcp.tool(structured_output=False)
async def restore_race_version(race_id: str, filename: str, confirm: bool = False) -> Dict[str, Any]:
    """Restore one historical version as the current draft. This mutates draft state; requires confirm=True."""
    require_confirm(confirm, action="restore_race_version")
    return await app.races_api().post(f"/api/races/{path_id(race_id)}/versions/{path_id(filename, 'version')}/restore")
