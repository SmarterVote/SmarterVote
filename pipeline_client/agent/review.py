"""The model reviewers: one call per seat, plus the automated link and quality reviews."""

import asyncio
import copy
import hashlib
import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional

from shared.pipeline_config import REVIEW_PROVIDERS
from shared.run_health import RunFailureReason, classify_exception, record_step_failure

from .cost import estimate_cost
from .errors import is_control_flow_exception
from .llm import _call_openrouter, _provider_usage_cost
from .model_registry import MODEL_CATALOG, PROFILE_DEFAULTS, normalize_model_id
from .phase_state import race_identity_context
from .prompts import REVIEW_SYSTEM, REVIEW_USER
from .review_grading import REVIEW_QUORUM, clamp_score
from .review_links import check_profile_links
from .review_packet import build_issue_research_effort_context, build_semantic_review_packet, serialize_semantic_review_packet
from .review_quality import check_profile_quality
from .run_budget import RunBudget
from .utils import _extract_json, make_logger

logger = logging.getLogger("pipeline")

#: Completion ceiling for one reviewer call. One flag per unverifiable claim over 4-7 candidates x 12 issues runs past
#: 8192 tokens and cuts the JSON off mid-array.
REVIEW_MAX_TOKENS = 16384
#: At default effort MiniMax M4 spent its whole 16,384-token reply on reasoning and lost its seat; low effort cut a
#: four-seat review from $0.23 to $0.05 with the same findings (measured 2026-12-22).
REVIEW_REASONING_EFFORT = "low"
#: Flags a reviewer may return, and on the one tighter retry after an unusable reply.
REVIEW_MAX_FLAGS = 25
REVIEW_RETRY_MAX_FLAGS = 15

_NO_CHANGES = "Initial review. No previous revision is available."
_NO_GOAL = "No correction goal was supplied."


def _review_max_tokens(model: str) -> int:
    """The reviewer completion cap, never above the model's real limit."""
    spec = MODEL_CATALOG.get(normalize_model_id(model) or model)
    limit = getattr(spec, "max_completion_tokens", None)
    return min(REVIEW_MAX_TOKENS, int(limit)) if limit else REVIEW_MAX_TOKENS


def _review_retry_instruction(problem: str) -> str:
    return (
        f"\n\nIMPORTANT: your previous reply to this request {problem}, so it could not be used. "
        f"Reply again with the JSON object only, at most {REVIEW_RETRY_MAX_FLAGS} flags (most severe first), "
        "each concern and suggestion under 25 words, and a summary under 80 words."
    )


def review_quorum(review_providers: Optional[List[str]]) -> int:
    """Minimum usable current reviews for a passing grade, given the configured seats."""
    configured = len(REVIEW_PROVIDERS if review_providers is None else review_providers)
    return max(1, min(REVIEW_QUORUM, configured))


def _review_model_for(provider: str, *, cheap_mode: bool) -> str:
    """The profile-default model for a review seat."""
    return PROFILE_DEFAULTS["default" if cheap_mode else "premium"][f"review_{provider}"]


async def _call_review_model(
    system: str,
    user: str,
    *,
    model: str,
    run_budget: RunBudget | None = None,
) -> tuple[str, Dict[str, Any]]:
    """Call a review model and return content plus provider usage."""
    response = await _call_openrouter(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        model=model,
        max_tokens=_review_max_tokens(model),
        reasoning_effort=REVIEW_REASONING_EFFORT,
        run_budget=run_budget,
    )
    usage = getattr(response, "usage", None)
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    provider_cost = _provider_usage_cost(usage)
    choice = response.choices[0]
    return choice.message.content or "", {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "provider_cost_usd": provider_cost,
        "estimated_cost_usd": estimate_cost(model, prompt_tokens, completion_tokens),
        "finish_reason": getattr(choice, "finish_reason", None),
    }


def _parse_review(raw: str) -> tuple[Optional[Dict[str, Any]], str]:
    """The reviewer's JSON object, or None and what was wrong with the reply."""
    try:
        review = _extract_json(raw)
    except ValueError:
        return None, "was not valid JSON"
    return (review, "") if isinstance(review, dict) else (None, "was not a JSON object")


async def run_single_review(
    race_id: str,
    profile_json: str,
    *,
    provider: str,
    model_override: Optional[str] = None,
    on_log: Optional[Callable] = None,
    change_manifest: str = _NO_CHANGES,
    metrics_sink: Optional[Dict[str, Any]] = None,
    run_budget: RunBudget | None = None,
    race_identity_context_text: str = "",
    research_effort_context_text: str = "",
    correction_goal: str = _NO_GOAL,
    failure_sink: Optional[List[Dict[str, Any]]] = None,
    prompts: Optional[tuple[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Run one review seat (see REVIEW_PROVIDERS); None when it gave no usable review, with the reason in *failure_sink*.

    ``prompts`` is a (system, user) pair that replaces the race review prompts; the officials pipeline uses it.
    """
    if provider not in REVIEW_PROVIDERS:
        return None
    log = make_logger(on_log)
    system_prompt, user_prompt = prompts or (
        REVIEW_SYSTEM,
        REVIEW_USER.format(
            race_id=race_id,
            profile_json=profile_json,
            change_manifest=change_manifest,
            race_identity_context=race_identity_context_text,
            research_effort_context=research_effort_context_text,
            correction_goal=correction_goal,
            max_flags=REVIEW_MAX_FLAGS,
        ),
    )
    model_name = normalize_model_id(model_override) or _review_model_for(provider, cheap_mode=False)

    def fail(detail: str, exc: Optional[BaseException] = None) -> None:
        if failure_sink is not None:
            failure_sink.append({"provider": provider, "exc": exc, "detail": detail[:200]})

    try:
        log("info", f"  Reviewing with {model_name}...")
        prompt = user_prompt
        for attempt in range(2):
            raw, usage = await _call_review_model(system_prompt, prompt, model=model_name, run_budget=run_budget)
            truncated = usage.get("finish_reason") == "length"
            review_data, problem = _parse_review(raw)
            if metrics_sink is not None:
                _accumulate_review_metrics(
                    metrics_sink, provider, model_name, usage, truncated=truncated, unusable=review_data is None
                )
            if review_data is not None:
                break
            if truncated:
                completion_tokens = int(usage.get("completion_tokens", 0) or 0)
                problem = f"was cut off at the completion limit (finish_reason=length, {completion_tokens} completion tokens)"
            if attempt == 0:
                log("warning", f"  {provider} review {problem} - retrying once with a tighter output bound")
                prompt = user_prompt + _review_retry_instruction(problem)
        if review_data is None:
            log("error", f"  {provider} review {problem} after one tighter retry - reviewer seat lost")
            kind = "truncated JSON" if truncated else "malformed JSON"
            fail(f"{kind}: reply {problem} (after one tighter retry)")
            return None

        score = clamp_score(review_data.get("score"))
        if score is None:
            log("warning", f"  {provider} review returned no usable score ({review_data.get('score')!r})")
            fail("no usable score")
        return {
            "model": model_name,
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "verdict": review_data.get("verdict", "flagged"),
            "score": score,
            "flags": review_data.get("flags", []),
            "summary": review_data.get("summary", ""),
        }
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        log("warning", f"  {provider} review failed: {exc}")
        fail(str(exc), exc)
        return None


def _accumulate_review_metrics(
    metrics_sink: Dict[str, Any], provider: str, model_name: str, usage: Dict[str, Any], *, truncated: bool, unusable: bool
) -> None:
    metrics_sink["calls"] = int(metrics_sink.get("calls", 0)) + 1
    provider_metrics = metrics_sink.setdefault("providers", {}).setdefault(provider, {"model": model_name})
    for key in ("calls", "prompt_tokens", "completion_tokens", "truncated_calls", "parse_failures"):
        provider_metrics.setdefault(key, 0)
    for key in ("provider_cost_usd", "estimated_cost_usd"):
        provider_metrics.setdefault(key, 0.0)
    provider_metrics["calls"] += 1
    provider_metrics["prompt_tokens"] += int(usage.get("prompt_tokens", 0) or 0)
    provider_metrics["completion_tokens"] += int(usage.get("completion_tokens", 0) or 0)
    provider_metrics["provider_cost_usd"] += float(usage.get("provider_cost_usd") or 0.0)
    provider_metrics["estimated_cost_usd"] += float(usage.get("estimated_cost_usd") or 0.0)
    if truncated:
        provider_metrics["truncated_calls"] += 1
    if unusable:
        provider_metrics["parse_failures"] += 1


def _record_reviewer_failures(race_json: Dict[str, Any], failures: List[Dict[str, Any]]) -> None:
    """Make each failed seat visible in run health instead of silently shrinking the panel."""
    for failure in failures:
        reason = classify_exception(failure["exc"]) if failure["exc"] is not None else RunFailureReason.STEP_NO_DATA
        if reason not in {
            RunFailureReason.PROVIDER_AUTH_FAILURE,
            RunFailureReason.PROVIDER_RATE_LIMIT,
            RunFailureReason.PROVIDER_TIMEOUT,
        }:
            # A lost seat degrades the run; the quorum decides whether the remaining reviews may still pass the race.
            reason = RunFailureReason.STEP_NO_DATA
        detail = f"{failure['provider']} reviewer failed: {failure['detail'] or 'no detail'}"
        record_step_failure(race_json, "review", reason, detail, merge_detail=True)


async def _run_automated_reviews(
    race_json: Dict[str, Any], *, on_log: Optional[Callable], run_budget: RunBudget | None, issues_step_ran: bool
) -> List[Dict[str, Any]]:
    # The link check removes dead citations, so the quality rules must run after it.
    link_review = await check_profile_links(race_json, on_log=on_log, run_budget=run_budget, remove_dead=True)
    quality_review = check_profile_quality(race_json, issues_step_ran=issues_step_ran)
    return [quality_review] if link_review is None else [link_review, quality_review]


async def run_reviews(
    race_id: str,
    race_json: Dict[str, Any],
    *,
    on_log: Optional[Callable] = None,
    cheap_mode: bool = True,
    review_models: Optional[Mapping[str, Optional[str]]] = None,
    review_providers: Optional[List[str]] = None,
    change_manifest: str = _NO_CHANGES,
    semantic_packet: Optional[Dict[str, Any]] = None,
    metrics_sink: Optional[Dict[str, Any]] = None,
    review_cache: Optional[Dict[str, Any]] = None,
    run_budget: RunBudget | None = None,
    issues_step_ran: bool = True,
    goal: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run the review seats in parallel, then the automated reviews.

    Removes confirmed-dead citations from *race_json* and records failed seats on it. ``review_cache`` keeps the
    automated reviews of an unchanged profile between calls.
    """
    seats = [seat for seat in (REVIEW_PROVIDERS if review_providers is None else review_providers) if seat in REVIEW_PROVIDERS]
    if not os.environ.get("OPENROUTER_API_KEY"):
        log = make_logger(on_log)
        missing_key = "OPENROUTER_API_KEY is not set"
        for seat in seats:
            log("warning", f"  {seat} review failed: {missing_key}")
        _record_reviewer_failures(race_json, [{"provider": seat, "exc": None, "detail": missing_key} for seat in seats])
        return []

    packet = semantic_packet if semantic_packet is not None else build_semantic_review_packet(race_json)
    profile_json = serialize_semantic_review_packet(packet)
    research_effort_context = build_issue_research_effort_context(race_json)
    if metrics_sink is not None:
        metrics_sink["whole_profile"] = True
        metrics_sink["configured_providers"] = seats
        metrics_sink["packet_revisions"] = int(metrics_sink.get("packet_revisions", 0)) + 1
        metrics_sink["packet_chars"] = len(profile_json)
        metrics_sink["packet_estimated_tokens"] = max(1, len(profile_json) // 4)

    model_overrides = review_models or {}
    identity_context = race_identity_context(race_json)
    failures: List[Dict[str, Any]] = []
    model_reviews = await asyncio.gather(
        *(
            run_single_review(
                race_id,
                profile_json,
                provider=seat,
                model_override=normalize_model_id(model_overrides.get(seat))
                or _review_model_for(seat, cheap_mode=bool(cheap_mode)),
                on_log=on_log,
                change_manifest=change_manifest,
                metrics_sink=metrics_sink,
                run_budget=run_budget,
                race_identity_context_text=identity_context,
                research_effort_context_text=research_effort_context,
                correction_goal=goal or _NO_GOAL,
                failure_sink=failures,
            )
            for seat in seats
        )
    )
    _record_reviewer_failures(race_json, failures)

    cache = review_cache if review_cache is not None else {}
    packet_key = hashlib.sha256(f"{profile_json}\n{research_effort_context}".encode("utf-8")).hexdigest()
    if packet_key not in cache:
        cache[packet_key] = await _run_automated_reviews(
            race_json, on_log=on_log, run_budget=run_budget, issues_step_ran=issues_step_ran
        )
    return [review for review in model_reviews if review is not None] + copy.deepcopy(cache[packet_key])
