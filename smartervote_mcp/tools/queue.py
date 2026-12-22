"""Queueing pipeline runs, with the guardrails on what they may cost."""

from __future__ import annotations

from typing import Any, Dict, List, Literal

from shared.model_catalog import normalize_profile_name
from smartervote_mcp import app
from smartervote_mcp.app import mcp, path_id
from smartervote_mcp.client import compact_options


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


@mcp.tool(structured_output=False)
async def list_pipeline_steps() -> Dict[str, Any]:
    """List supported pipeline step IDs and labels."""
    return await app.races_api().get("/steps")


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
    return await app.races_api().post("/api/races/queue", json={"race_ids": race_ids, "options": options})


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
    return await app.races_api().post(f"/api/races/{path_id(race_id)}/run", json=options)


@mcp.tool(structured_output=False)
async def cancel_race(race_id: str) -> Dict[str, Any]:
    """Cancel a queued or running race."""
    return await app.races_api().post(f"/api/races/{path_id(race_id)}/cancel")


@mcp.tool(structured_output=False)
async def get_queue(active_only: bool = False, limit: int = 200) -> Dict[str, Any]:
    """List queue items."""
    return await app.races_api().get("/api/queue", params={"active_only": active_only, "limit": limit})
