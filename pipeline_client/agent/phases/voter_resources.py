"""Phase 5: verify and compile local voter resources."""

import time

from ..errors import is_control_flow_exception
from ..handlers import _make_editing_handlers
from ..prompts import VOTER_RESOURCES_SYSTEM, VOTER_RESOURCES_USER
from ..tools import READ_PROFILE_TOOL, VOTER_RESOURCE_TOOLS
from ._common import _classify_exception, _record_step_failure
from .context import PhaseContext


async def run_voter_resources_phase(ctx: PhaseContext) -> None:
    """Verify local registration and voting info for the race's jurisdiction."""
    race_json = ctx.race_json
    race_id = ctx.race_id
    small_model = ctx.small_model
    on_log = ctx.on_log
    max_iterations = ctx.max_iterations
    step_enabled = ctx.step_enabled
    track = ctx.track
    is_update = ctx.is_update
    log = ctx.log
    prefix = ctx.prefix
    run_budget = ctx.run_budget
    from . import _agent_loop

    if not step_enabled("voter_resources"):
        track("skip", "voter_resources")
        return

    track("start", "voter_resources")
    resources_t0 = time.perf_counter()
    handlers = _make_editing_handlers(race_json, log)
    log("info", f"{prefix} 5: Verifying voter resources...")
    try:
        await _agent_loop(
            VOTER_RESOURCES_SYSTEM,
            VOTER_RESOURCES_USER.format(
                race_id=race_id,
                office=race_json.get("office") or "",
                jurisdiction=race_json.get("jurisdiction") or "",
                state=race_json.get("state") or "",
            ),
            model=small_model,
            on_log=on_log,
            race_id=race_id,
            max_iterations=min(max_iterations, 8),
            phase_name=f"{'update-' if is_update else ''}voter-resources",
            max_tokens=4096,
            extra_tools=VOTER_RESOURCE_TOOLS + [READ_PROFILE_TOOL],
            extra_tool_handlers=handlers,
            tools_mode=True,
            run_budget=run_budget,
        )
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        log("warning", f"  Voter resources phase failed: {exc}")
        _record_step_failure(race_json, "voter_resources", _classify_exception(exc), str(exc))
    track(
        "complete",
        "voter_resources",
        duration_ms=int((time.perf_counter() - resources_t0) * 1000),
        race_json=race_json,
    )
