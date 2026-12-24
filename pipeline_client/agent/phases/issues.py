"""Per-candidate, per-issue research of canonical issue stances."""

import asyncio
import copy
import json
import time
from typing import Any, Dict, List

from shared.pipeline_config import PipelineRuntimeConfig

from ..errors import PermanentProviderError, RetryableProviderError, is_control_flow_exception
from ..handlers import _make_editing_handlers
from ..prompts import (
    CANONICAL_ISSUES,
    ISSUE_SUBAGENT_SYSTEM,
    ISSUE_SUBAGENT_USER,
    UPDATE_ISSUE_SUBAGENT_SYSTEM,
    UPDATE_ISSUE_SUBAGENT_USER,
)
from ..run_budget import RunBudget, RunBudgetExceeded
from ..selection import plan_candidate_work
from ..stance import is_no_position_stance
from ..tools import ISSUE_TOOLS, READ_PROFILE_TOOL
from ..utils import make_logger
from ._common import (
    PipelineWorkRemaining,
    RunFailureReason,
    _await_advisory_with_run_budget,
    _build_handoff_context,
    _issue_stance_is_complete,
    _mark_pipeline_unit_complete,
    _pipeline_completed_units,
    _pipeline_issue_attempts,
    _race_identity_context,
    _record_step_failure,
)
from .context import PhaseContext


async def _research_issue_unit(
    candidate_name: str,
    issue: str,
    candidate_snapshot: Dict[str, Any],
    *,
    race_id: str,
    model: str,
    on_log: Any,
    max_iterations: int,
    is_update: bool,
    last_updated: str,
    candidate_website: str,
    candidate_issue_urls: List[str],
    run_budget: RunBudget | None,
    race_identity_context: str = "",
) -> tuple[Dict[str, Any] | None, Dict[str, Any]]:
    """Research one issue against an isolated candidate copy and return its patch."""
    from . import _agent_loop

    local_race = {"candidates": [copy.deepcopy(candidate_snapshot)]}
    log = make_logger(on_log)
    handlers = _make_editing_handlers(local_race, log)
    existing_issue_data = candidate_snapshot.get("issues", {}).get(issue)
    existing_stance = "  MISSING — no existing stance"
    if isinstance(existing_issue_data, dict):
        existing_stance = (
            f"  Stance: {existing_issue_data.get('stance', '?')}\n"
            f"  Confidence: {existing_issue_data.get('confidence', '?')}\n"
            f"  Sources: {json.dumps(existing_issue_data.get('sources', []))}"
        )
    prior_stances = [
        {
            "issue": prior_issue,
            "stance": data.get("stance", "(not set)"),
            "confidence": data.get("confidence", "?"),
        }
        for prior_issue, data in candidate_snapshot.get("issues", {}).items()
        if prior_issue != issue and isinstance(data, dict)
    ]
    handoff_context = _build_handoff_context(prior_stances)
    issue_hint_text = ", ".join(candidate_issue_urls) if candidate_issue_urls else "(none found)"
    identity_context = race_identity_context or _race_identity_context({})

    if is_update:
        system_prompt = UPDATE_ISSUE_SUBAGENT_SYSTEM
        user_prompt = UPDATE_ISSUE_SUBAGENT_USER.format(
            candidate_name=candidate_name,
            race_id=race_id,
            issue=issue,
            last_updated=last_updated,
            existing_stance=existing_stance,
            handoff_context=handoff_context,
            candidate_website=candidate_website,
            candidate_issue_urls=issue_hint_text,
            race_identity_context=identity_context,
        )
    else:
        system_prompt = ISSUE_SUBAGENT_SYSTEM
        user_prompt = ISSUE_SUBAGENT_USER.format(
            candidate_name=candidate_name,
            race_id=race_id,
            issue=issue,
            handoff_context=handoff_context,
            candidate_website=candidate_website,
            candidate_issue_urls=issue_hint_text,
            race_identity_context=identity_context,
        )

    loop_result: Dict[str, Any] = {}
    try:
        loop_result = await _agent_loop(
            system_prompt,
            user_prompt,
            model=model,
            on_log=on_log,
            race_id=race_id,
            max_iterations=min(max_iterations, 10),
            phase_name=f"issue-{candidate_name[:15]}-{issue[:15]}",
            max_tokens=4096,
            extra_tools=ISSUE_TOOLS + [READ_PROFILE_TOOL],
            extra_tool_handlers=handlers,
            tools_mode=True,
            return_tool_trace=True,
            required_final_tool_name="set_issue_stance",
            required_final_instruction=(
                "Stop searching and synthesize all evidence already collected. You MUST call set_issue_stance now. "
                "Record a concise factual stance with every supporting source you found. If and only if the research "
                "found no attributable position, set stance to exactly 'No public position found', confidence to "
                "'low', and sources to []. Do not infer or invent a position."
            ),
            run_budget=run_budget,
        )
    except RunBudgetExceeded:
        raise
    except RetryableProviderError:
        raise
    except PermanentProviderError as exc:
        if exc.code == "policy_violation":
            return None, {"status": "blocked_policy", "search_calls": 0, "page_fetches": 0}
        log("warning", f"    Issue sub-agent failed for {candidate_name}/{issue}: {exc}")
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        log("warning", f"    Issue sub-agent failed for {candidate_name}/{issue}: {exc}")

    candidate = local_race["candidates"][0]
    result = candidate.get("issues", {}).get(issue)
    trace = loop_result.get("_tool_trace", {}) if isinstance(loop_result, dict) else {}
    if not isinstance(result, dict):
        return None, trace
    if result == existing_issue_data:
        # Unchanged data is a verdict only when this attempt did research; otherwise nothing happened.
        research_actions = int(trace.get("search_calls", 0) or 0) + int(trace.get("page_fetches", 0) or 0)
        if is_update and research_actions > 0 and str(result.get("stance") or "").strip():
            trace["confirmed_existing"] = True
            return copy.deepcopy(result), trace
        return None, trace
    return copy.deepcopy(result), trace


async def run_issues_phase(ctx: PhaseContext) -> None:
    """Phase 2: per-candidate, per-issue research (tools mode). Mutates race_json."""
    race_json = ctx.race_json
    race_id = ctx.race_id
    candidate_names = ctx.candidate_names
    small_model = ctx.small_model
    on_log = ctx.on_log
    max_iterations = ctx.max_iterations
    step_enabled = ctx.step_enabled
    track = ctx.track
    max_candidates = ctx.max_candidates
    target_no_info = ctx.target_no_info
    is_update = ctx.is_update
    last_updated = ctx.last_updated
    log = ctx.log
    prefix = ctx.prefix
    resume_partial = ctx.resume_partial
    continue_incomplete_work = ctx.continue_incomplete_work
    run_budget = ctx.run_budget
    from . import _candidate_source_hints

    if not step_enabled("issues"):
        log("info", f"{prefix} 2: Issue research — SKIPPED")
        track("skip", "issues")
        return

    track("start", "issues")
    iss_t0 = time.perf_counter()
    completed_units = _pipeline_completed_units(race_json)
    issue_attempts = _pipeline_issue_attempts(race_json)
    issue_research = race_json.setdefault("pipeline_state", {}).setdefault("issue_research", {})
    if not isinstance(issue_research, dict):
        issue_research = {}
        race_json["pipeline_state"]["issue_research"] = issue_research
    if not resume_partial:
        # Reset only the candidates in scope: review rejects a "No public position found" stance whose audit
        # is missing, so clearing race-wide would break everyone a targeted run skips.
        scoped_names = {str(name) for name in candidate_names}

        def _belongs_to_scope(unit: str) -> bool:
            parts = unit.split(":")
            return len(parts) >= 2 and parts[1] in scoped_names

        completed_units = {unit for unit in completed_units if not (unit.startswith("issues:") and _belongs_to_scope(unit))}
        race_json["pipeline_state"]["completed_units"] = sorted(completed_units)
        for tracker in (issue_attempts, issue_research):
            for unit_id in [key for key in tracker if key.startswith("issues:") and _belongs_to_scope(key)]:
                del tracker[unit_id]
    else:
        candidates_by_name = {
            str(candidate.get("name")): candidate
            for candidate in race_json.get("candidates", [])
            if isinstance(candidate, dict) and candidate.get("name")
        }
        for name in candidate_names:
            issues = candidates_by_name.get(name, {}).get("issues", {})
            for issue in CANONICAL_ISSUES:
                unit_id = f"issues:{name}:{issue}"
                if unit_id in completed_units and not _issue_stance_is_complete(issues.get(issue)):
                    completed_units.discard(unit_id)
        race_json["pipeline_state"]["completed_units"] = sorted(completed_units)
    pending_candidate_names = [
        name for name in candidate_names if not all(f"issues:{name}:{issue}" in completed_units for issue in CANONICAL_ISSUES)
    ]
    work_plan = plan_candidate_work(
        pending_candidate_names,
        race_json,
        max_candidates=max_candidates,
        target_no_info=target_no_info,
        log=log,
    )
    research_names = work_plan.selected
    pipeline_state = race_json.setdefault("pipeline_state", {})
    pipeline_state["remaining_candidates"] = work_plan.deferred
    pipeline_state["remaining_steps"] = ["issues"] if work_plan.deferred else []
    pipeline_state["complete"] = not work_plan.deferred
    rn = len(research_names)
    n_issues = len(CANONICAL_ISSUES)
    total_units = max(rn * n_issues, 1)
    runtime_config = PipelineRuntimeConfig.from_env()
    issue_concurrency = runtime_config.issue_concurrency
    max_issue_attempts = runtime_config.issue_max_attempts
    semaphore = asyncio.Semaphore(issue_concurrency)
    candidates_by_name = {
        str(candidate.get("name")): candidate
        for candidate in race_json.get("candidates", [])
        if isinstance(candidate, dict) and candidate.get("name")
    }
    completed_count = 0
    tasks: List[asyncio.Task] = []
    log("info", f"{prefix} 2: Researching issues for {rn} candidates ({n_issues} issues each)...")

    for ci, cand_name in enumerate(research_names):
        candidate = candidates_by_name.get(cand_name)
        if not candidate:
            continue
        source_hints = await _await_advisory_with_run_budget(
            _candidate_source_hints(race_json, cand_name),
            run_budget=run_budget,
            requested_timeout=20.0,
            operation="candidate source hint crawl",
            log=log,
            continuation="continuing issue research with the candidate website only",
        )
        if source_hints is None:
            candidate_website, candidate_issue_urls = candidate.get("website") or "(unknown)", []
        else:
            candidate_website, candidate_issue_urls = source_hints
        for issue_idx, issue in enumerate(CANONICAL_ISSUES):
            unit_id = f"issues:{cand_name}:{issue}"
            existing_issue = candidate.get("issues", {}).get(issue)
            if unit_id in completed_units or (resume_partial and _issue_stance_is_complete(existing_issue)):
                _mark_pipeline_unit_complete(race_json, unit_id)
                completed_units.add(unit_id)
                completed_count += 1
                track(
                    "progress",
                    "issues",
                    pct=int(completed_count / total_units * 100),
                    message=(f"Issues checkpoint - {cand_name} ({ci + 1}/{rn}) - " f"{issue} ({issue_idx + 1}/{n_issues})"),
                    race_json=race_json,
                )
                continue

            if issue_attempts.get(unit_id, 0) >= max_issue_attempts:
                prior_audit = issue_research.get(unit_id)
                prior_audit = prior_audit if isinstance(prior_audit, dict) else {}
                searched = int(prior_audit.get("search_calls", 0) or 0) + int(prior_audit.get("page_fetches", 0) or 0)
                audit = {
                    **prior_audit,
                    "status": "retry_limit",
                    "attempts": issue_attempts.get(unit_id, 0),
                }
                # Enough research without a verdict documents an absence; below that bar the unit stays open.
                if searched >= 2:
                    candidate = candidates_by_name[cand_name]
                    candidate.setdefault("issues", {})[issue] = {
                        "issue": issue,
                        "stance": "No public position found",
                        "confidence": "low",
                        "sources": [],
                        "research_audit": {**audit, "status": "completed"},
                    }
                    issue_research[unit_id] = {**audit, "status": "completed"}
                    _mark_pipeline_unit_complete(race_json, unit_id)
                    completed_units.add(unit_id)
                    log(
                        "warning",
                        f"    Issue retry limit reached for {cand_name}/{issue} after {searched} research "
                        f"action(s); recording a documented no-position result",
                    )
                    continue

                log(
                    "warning",
                    f"    Issue retry limit reached for {cand_name}/{issue} with only {searched} research "
                    f"action(s); leaving the unit incomplete rather than asserting an undocumented absence",
                )
                issue_research[unit_id] = audit
                _record_step_failure(
                    race_json,
                    "issues",
                    RunFailureReason.STEP_NO_DATA,
                    f"{cand_name}/{issue}: retry limit reached after only {searched} research action(s)",
                )
                continue

            async def _run_unit(
                candidate_name: str = cand_name,
                issue_name: str = issue,
                candidate_index: int = ci,
                canonical_issue_index: int = issue_idx,
                candidate_data: Dict[str, Any] = copy.deepcopy(candidate),
                website: str = candidate_website,
                issue_urls: List[str] = list(candidate_issue_urls),
            ) -> tuple[str, str, int, int, Dict[str, Any] | None]:
                nonlocal completed_count
                prior_attempts = issue_attempts.get(f"issues:{candidate_name}:{issue_name}", 0)
                if prior_attempts:
                    await asyncio.sleep(prior_attempts * 0.01)
                async with semaphore:
                    unit_id = f"issues:{candidate_name}:{issue_name}"
                    issue_attempts[unit_id] = issue_attempts.get(unit_id, 0) + 1
                    track(
                        "progress",
                        "issues",
                        pct=int(completed_count / total_units * 100),
                        message=(
                            f"Issues · {candidate_name} ({candidate_index + 1}/{rn}) · "
                            f"{issue_name} ({canonical_issue_index + 1}/{n_issues})"
                        ),
                        race_json=race_json,
                    )
                    log(
                        "info",
                        f"    Issue {canonical_issue_index + 1}/{n_issues}: " f"{candidate_name} / {issue_name}",
                    )
                    patch, trace = await _research_issue_unit(
                        candidate_name,
                        issue_name,
                        candidate_data,
                        race_id=race_id,
                        model=small_model,
                        on_log=on_log,
                        max_iterations=max_iterations,
                        is_update=is_update,
                        last_updated=last_updated,
                        candidate_website=website,
                        candidate_issue_urls=issue_urls,
                        run_budget=run_budget,
                        race_identity_context=_race_identity_context(race_json),
                    )
                    sources = patch.get("sources", []) if isinstance(patch, dict) else []
                    stance = str(patch.get("stance") or "") if isinstance(patch, dict) else ""
                    prior_audit = issue_research.get(unit_id)
                    prior_audit = prior_audit if isinstance(prior_audit, dict) else {}
                    search_calls = int(prior_audit.get("search_calls", 0) or 0) + int(trace.get("search_calls", 0) or 0)
                    page_fetches = int(prior_audit.get("page_fetches", 0) or 0) + int(trace.get("page_fetches", 0) or 0)
                    research_actions = search_calls + page_fetches
                    if is_no_position_stance(stance) and research_actions < 2:
                        log(
                            "warning",
                            f"    Rejecting unsupported no-position result for {candidate_name}/{issue_name}: "
                            f"only {research_actions} research action(s) were recorded",
                        )
                        patch = None
                        audit_status = "insufficient_research"
                    else:
                        audit_status = (
                            "completed"
                            if patch is not None
                            else trace.get("status")
                            if trace.get("status") == "blocked_policy"
                            else "no_verdict"
                        )
                    issue_research[unit_id] = {
                        "status": audit_status,
                        "attempts": issue_attempts.get(unit_id, 0),
                        "search_calls": search_calls,
                        "page_fetches": page_fetches,
                        "source_count": len(sources) if isinstance(sources, list) else 0,
                        "token_budget_reached": bool(trace.get("token_budget_reached", False)),
                        "max_iterations_reached": bool(trace.get("max_iterations_reached", False)),
                    }
                    # Any stance, "no public position found" included, is a verdict; only an empty patch is retried.
                    if patch is not None and str(patch.get("stance") or "").strip():
                        candidate = candidates_by_name[candidate_name]
                        # Stored on the stance because pipeline_state is rebuilt per run and review needs the audit.
                        patch["research_audit"] = dict(issue_research[unit_id])
                        candidate.setdefault("issues", {})[issue_name] = patch
                        _mark_pipeline_unit_complete(race_json, unit_id)
                        completed_units.add(unit_id)
                        completed_count += 1
                        track(
                            "progress",
                            "issues",
                            pct=int(completed_count / total_units * 100),
                            message=(
                                f"Issues checkpoint - {candidate_name} ({candidate_index + 1}/{rn}) - "
                                f"{issue_name} ({canonical_issue_index + 1}/{n_issues})"
                            ),
                            race_json=race_json,
                        )
                    elif patch is None:
                        _record_step_failure(
                            race_json,
                            "issues",
                            RunFailureReason.STEP_NO_DATA,
                            f"{candidate_name}/{issue_name}: issue sub-agent produced no verdict",
                        )
                    return candidate_name, issue_name, candidate_index, canonical_issue_index, patch

            tasks.append(asyncio.create_task(_run_unit()))

    try:
        for completed_task in asyncio.as_completed(tasks):
            await completed_task
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    remaining_candidates = [
        name for name in candidate_names if not all(f"issues:{name}:{issue}" in completed_units for issue in CANONICAL_ISSUES)
    ]
    pipeline_state["remaining_candidates"] = remaining_candidates
    pipeline_state["remaining_steps"] = ["issues"] if remaining_candidates else []
    pipeline_state["complete"] = not remaining_candidates
    if remaining_candidates and continue_incomplete_work and tasks:
        track(
            "progress",
            "issues",
            pct=int(completed_count / total_units * 100),
            message=f"Issues: {len(remaining_candidates)} candidate(s) remain for continuation",
            race_json=race_json,
        )
        raise PipelineWorkRemaining("Issue research work units remain")
    track("complete", "issues", duration_ms=int((time.perf_counter() - iss_t0) * 1000), race_json=race_json)
