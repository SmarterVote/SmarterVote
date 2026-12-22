"""Review iteration — tools-mode pass addressing reviewer flags."""

import copy
import json
from typing import Any, Dict, List, Optional

from ..errors import is_control_flow_exception
from ..handlers import _make_editing_handlers
from ..polling_quality import restore_dropped_baseline_polls
from ..prompts import CANONICAL_ISSUES, ITERATE_META_USER, ITERATE_SYSTEM, ITERATE_USER, cycle_kwargs
from ..review_flags import format_candidate_flags, format_race_flags
from ..run_budget import RunBudget
from ..selection import _scale_iterations
from ..tools import BACKGROUND_TOOLS, CANDIDATE_TOOLS, ISSUE_TOOLS, RACE_TOOLS, READ_PROFILE_TOOL, RECORD_TOOLS, ROSTER_TOOLS
from ..utils import make_logger
from ._common import (
    _await_advisory_with_run_budget,
    _candidate_name,
    _classify_exception,
    _mark_pipeline_unit_complete,
    _pipeline_completed_units,
    _race_identity_context,
    _record_step_failure,
)


def _record_iteration_failure(race_json: Dict[str, Any], working: Dict[str, Any], exc: Exception, detail: str) -> None:
    """Record an iteration failure on both copies: either may become the saved result."""
    reason = _classify_exception(exc)
    for target in (race_json, working):
        _record_step_failure(target, "iteration", reason, detail)


async def _run_iteration_pass(
    race_id: str,
    race_json: Dict[str, Any],
    reviews: List[Dict[str, Any]],
    *,
    model: str,
    on_log: Any | None = None,
    on_progress: Any | None = None,
    max_iterations: int = 20,
    resume_partial: bool = False,
    unit_prefix: str = "iteration:1",
    run_budget: RunBudget | None = None,
) -> Optional[Dict[str, Any]]:
    """Run a single iteration pass addressing review flags (tools mode)."""
    from . import _agent_loop, _candidate_source_hints

    log = make_logger(on_log)

    candidates = race_json.get("candidates", [])
    n = len(candidates)
    iterate_iters = _scale_iterations(max_iterations, n, per_candidate=5, minimum=15)
    iters_per_cand = max(10, iterate_iters // max(n, 1))

    working = copy.deepcopy(race_json)
    baseline_polls = copy.deepcopy(working.get("polling") or [])
    poll_removals: List[Dict[str, Any]] = []
    identity_context = _race_identity_context(working)
    completed_units = _pipeline_completed_units(working)
    if not resume_partial:
        completed_units = {unit for unit in completed_units if not unit.startswith(f"{unit_prefix}:")}
        working["pipeline_state"]["completed_units"] = sorted(completed_units)

    # Only flagged candidates are units: a pass over unflagged data pays for a loop with nothing to fix.
    candidate_units = [
        (candidate, flags, f"{unit_prefix}:{_candidate_name(candidate)}")
        for index, candidate in enumerate(working.get("candidates", []))
        if isinstance(candidate, dict)
        and _candidate_name(candidate)
        and (flags := format_candidate_flags(reviews, index, _candidate_name(candidate)))
    ]
    race_flags = format_race_flags(reviews)
    expected_units = {unit for _, _, unit in candidate_units}
    resumed = bool(expected_units & completed_units)
    log("info", f"  Iteration: addressing review flags for {len(candidate_units)} of {n} candidates (tools mode)")

    def checkpoint_progress(label: str) -> None:
        if on_progress is None:
            return
        completed = len(expected_units & _pipeline_completed_units(working))
        pct = int(completed / max(len(expected_units), 1) * 100)
        on_progress(pct, label, working)

    all_tools = (
        ROSTER_TOOLS + CANDIDATE_TOOLS + ISSUE_TOOLS + RECORD_TOOLS + BACKGROUND_TOOLS + RACE_TOOLS + [READ_PROFILE_TOOL]
    )
    any_success = False

    for candidate, review_flags, unit_id in candidate_units:
        if unit_id in completed_units:
            log("info", f"  Iteration checkpoint already complete for {_candidate_name(candidate)}; skipping")
            continue
        cname = _candidate_name(candidate)
        handlers = _make_editing_handlers(working, log, restrict_to_candidate=cname, poll_removals=poll_removals)
        source_hints = await _await_advisory_with_run_budget(
            _candidate_source_hints(working, cname),
            run_budget=run_budget,
            requested_timeout=20.0,
            operation="candidate source hint crawl",
            log=log,
            continuation="continuing review iteration with the candidate website only",
        )
        if source_hints is None:
            candidate_website, candidate_issue_urls = candidate.get("website") or "(unknown)", []
        else:
            candidate_website, candidate_issue_urls = source_hints
        issue_hint_text = ", ".join(candidate_issue_urls) if candidate_issue_urls else "(none found)"
        log("info", f"  Iterating on {cname}...")
        try:
            await _agent_loop(
                ITERATE_SYSTEM,
                ITERATE_USER.format(
                    race_id=race_id,
                    candidate_name=cname,
                    candidate_website=candidate_website,
                    candidate_issue_urls=issue_hint_text,
                    candidate_json=json.dumps(candidate, indent=2, default=str),
                    race_identity_context=identity_context,
                    review_flags=review_flags,
                    all_issues=", ".join(CANONICAL_ISSUES),
                ),
                model=model,
                on_log=on_log,
                race_id=race_id,
                max_iterations=iters_per_cand,
                phase_name=f"iterate-{cname[:20]}",
                max_tokens=8192,
                extra_tools=all_tools,
                extra_tool_handlers=handlers,
                tools_mode=True,
                run_budget=run_budget,
            )
            any_success = True
        except Exception as exc:
            if is_control_flow_exception(exc):
                raise
            log("warning", f"  Iteration failed for {cname}: {exc} — keeping existing")
            _record_iteration_failure(race_json, working, exc, f"{cname}: {exc}")
            # No checkpoint: a handoff here would let one failing candidate consume every continuation.
            continue

        _mark_pipeline_unit_complete(working, unit_id)
        completed_units.add(unit_id)
        checkpoint_progress(f"Review iteration checkpoint: {cname}")

    if race_flags:
        log("info", "  Iterating on race metadata...")
        try:
            meta_handlers = _make_editing_handlers(working, log, poll_removals=poll_removals)
            await _agent_loop(
                ITERATE_SYSTEM,
                ITERATE_META_USER.format(
                    **cycle_kwargs(race_id),
                    race_id=race_id,
                    race_description=working.get("description", ""),
                    race_identity_context=identity_context,
                    polling_json=json.dumps(working.get("polling", []), indent=2, default=str),
                    review_flags=race_flags,
                ),
                model=model,
                on_log=on_log,
                race_id=race_id,
                max_iterations=max(5, iters_per_cand // 2),
                phase_name="iterate-meta",
                max_tokens=4096,
                extra_tools=RACE_TOOLS + [READ_PROFILE_TOOL],
                extra_tool_handlers=meta_handlers,
                tools_mode=True,
                run_budget=run_budget,
            )
            any_success = True
        except Exception as exc:
            if is_control_flow_exception(exc):
                raise
            log("warning", f"  Iteration meta failed: {exc} — keeping existing meta")
            _record_iteration_failure(race_json, working, exc, f"meta: {exc}")

    # Units finished by an earlier segment already changed the profile, so it still needs its re-review.
    if not any_success and not resumed:
        log("warning", "  Iteration changed nothing — keeping original")
        return None

    restore_dropped_baseline_polls(working, baseline_polls, removals=poll_removals, log=log)
    working.setdefault("id", race_id)
    return working
