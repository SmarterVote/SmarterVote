"""Research on sitting officials."""

from __future__ import annotations

from typing import Any, Dict, List

from shared.official_queue import MAX_OFFICIALS_PER_BATCH
from shared.official_research import normalize_official_steps, validate_official_slug
from smartervote_mcp import app
from smartervote_mcp.app import mcp, require_confirm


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
    return await app.races_api().post("/api/officials/queue", json=body)


@mcp.tool(structured_output=False)
async def get_officials_budget() -> Dict[str, Any]:
    """Spending so far on officials research, and what its total cap leaves."""
    return await app.races_api().get("/api/officials/budget")


@mcp.tool(structured_output=False)
async def list_official_drafts() -> Dict[str, Any]:
    """Slugs of officials with a research draft, and of those published."""
    return await app.races_api().get("/api/officials/drafts")


@mcp.tool(structured_output=False)
async def get_official_draft(slug: str) -> Dict[str, Any]:
    """One official's research draft and what still blocks publishing it."""
    return await app.races_api().get(f"/api/officials/drafts/{validate_official_slug(slug)}")


@mcp.tool(structured_output=False)
async def publish_official(slug: str) -> Dict[str, Any]:
    """Publish one reviewed draft. The API refuses drafts that are incomplete or failed review."""
    return await app.races_api().post(f"/api/officials/{validate_official_slug(slug)}/publish")


@mcp.tool(structured_output=False)
async def unpublish_official(slug: str, confirm: bool = False) -> Dict[str, Any]:
    """Remove an official's published research (the draft stays). Requires confirm=True."""
    require_confirm(confirm, action=f"Unpublishing {slug}")
    return await app.races_api().post(f"/api/officials/{validate_official_slug(slug)}/unpublish")
