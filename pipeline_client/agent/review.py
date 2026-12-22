"""OpenRouter-backed review agents for fact-checking candidate profiles."""

import asyncio
import copy
import hashlib
import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote, urlparse

import httpx

from shared.models import Candidate, CanonicalIssue, RaceJSON
from shared.neutrality import is_neutrality_flag, neutrality_flags
from shared.pipeline_config import REVIEW_PROVIDERS

from .cost import estimate_cost
from .llm import _call_openrouter, _provider_usage_cost
from .model_registry import MODEL_CATALOG, PROFILE_DEFAULTS, normalize_model_id
from .phase_state import race_identity_context
from .polling_quality import polling_semantic_problem
from .prompts import REVIEW_SYSTEM, REVIEW_USER
from .run_budget import RunBudget, RunBudgetExceeded
from .utils import _extract_json, make_logger
from .web_tools import _get_validated

logger = logging.getLogger("pipeline")

# Which profile role each review seat draws from. The models themselves are
# never named here: this module used to carry its own provider -> (full, cheap)
# table, a second source of truth that agent.py happened to override on every
# call, so it could have drifted from the profiles indefinitely without any
# test noticing.
_REVIEW_ROLES = {
    REVIEW_PROVIDERS[0]: "review_claude",
    REVIEW_PROVIDERS[1]: "review_gemini",
    REVIEW_PROVIDERS[2]: "review_grok",
}


# A grade must rest on more than one model's opinion. The default and premium
# profiles both seat three reviewers; a run that explicitly configures fewer
# reviewers uses that count instead (see ``review_quorum``).
REVIEW_QUORUM = 2


#: Completion ceiling for one reviewer call, clamped to the model's catalogued
#: maximum. It used to be 8192, and the Claude reviewer filled exactly that on
#: every multi-candidate race: one flag per sourced-but-unverifiable claim across
#: 4-7 candidates x 12 issues runs past it, the JSON is cut off mid-array, and the
#: whole review failed to parse. The prompt now also bounds the flag list
#: (``REVIEW_MAX_FLAGS``), so this is headroom, not the expected size.
REVIEW_MAX_TOKENS = 16384
#: Flags a reviewer may return on its first attempt, and on the single tighter
#: retry after a truncated or unparseable reply.
REVIEW_MAX_FLAGS = 25
REVIEW_RETRY_MAX_FLAGS = 15


def _review_max_tokens(model: str) -> int:
    """Return the reviewer completion cap, never above the model's real limit."""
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
    configured = len(review_providers) if review_providers is not None else len(_REVIEW_ROLES)
    return max(1, min(REVIEW_QUORUM, configured))


def _clamp_score(value: Any) -> Optional[int]:
    """Return a reviewer score clamped to 0-100, or None when it is not a real number.

    ``bool`` is an ``int`` subclass, so a reviewer answering ``"score": true``
    used to count as a score of 1 (and ``false`` as 0).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return int(max(0, min(100, round(value))))


def _review_model_for(provider: str, *, cheap_mode: bool) -> str:
    """Return the profile-default model for a review seat."""
    return PROFILE_DEFAULTS["default" if cheap_mode else "premium"][_REVIEW_ROLES[provider]]


_ACCESS_RESTRICTED_HOSTS = frozenset(
    {
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "instagram.com",
        "www.instagram.com",
    }
)
_OPERATIONAL_RACE_FIELDS = frozenset(
    {
        "agent_metrics",
        "candidate_limit_note",
        "generator",
        "pipeline_state",
        "post_run_analysis",
        "reviews",
        "run_audit",
        "validation_grade",
    }
)
_REVIEWABLE_RACE_FIELDS = tuple(field for field in RaceJSON.model_fields if field not in _OPERATIONAL_RACE_FIELDS)
_REVIEWABLE_CANDIDATE_FIELDS = tuple(Candidate.model_fields)
_STALE_ACCESS_THRESHOLD = timedelta(days=365)

# A race must reach this to publish.
PASSING_SCORE = 80
# What each warning-severity flag costs. Warnings are advisory: they can lower a
# passing race's letter grade, but cannot by themselves reverse a passing review
# average. Error-severity flags remain the publication veto.
WARNING_SCORE_PENALTY = 3
#: Highest score a race with loaded wording in the site's own voice can reach (a B).
NEUTRALITY_SCORE_CAP = 89


def build_semantic_review_packet(race_json: Dict[str, Any]) -> Dict[str, Any]:
    """Return the complete semantic RaceJSON surface without operational metadata."""
    packet = {field: copy.deepcopy(race_json.get(field)) for field in _REVIEWABLE_RACE_FIELDS}
    candidates = packet.get("candidates")
    if isinstance(candidates, list):
        packet["candidates"] = [
            {field: copy.deepcopy(candidate.get(field)) for field in _REVIEWABLE_CANDIDATE_FIELDS}
            if isinstance(candidate, dict)
            else candidate
            for candidate in candidates
        ]
    return packet


def validate_semantic_review_packet(race_json: Dict[str, Any], packet: Dict[str, Any]) -> None:
    """Fail if a modeled semantic field was omitted or changed during packet assembly."""
    missing_top_level = [field for field in _REVIEWABLE_RACE_FIELDS if field not in packet]
    if missing_top_level:
        raise ValueError(f"Review packet omitted race fields: {', '.join(missing_top_level)}")
    for field in _REVIEWABLE_RACE_FIELDS:
        if field != "candidates" and packet[field] != race_json.get(field):
            raise ValueError(f"Review packet changed {field}")
    source_candidates = race_json.get("candidates")
    packet_candidates = packet.get("candidates")
    if not isinstance(source_candidates, list) or not isinstance(packet_candidates, list):
        return
    if len(source_candidates) != len(packet_candidates):
        raise ValueError("Review packet candidate count does not match RaceJSON")
    for index, (source, candidate_packet) in enumerate(zip(source_candidates, packet_candidates)):
        if not isinstance(source, dict) or not isinstance(candidate_packet, dict):
            continue
        missing = [field for field in _REVIEWABLE_CANDIDATE_FIELDS if field not in candidate_packet]
        if missing:
            raise ValueError(f"Review packet omitted candidates[{index}] fields: {', '.join(missing)}")
        for field in _REVIEWABLE_CANDIDATE_FIELDS:
            if candidate_packet[field] != source.get(field):
                raise ValueError(f"Review packet changed candidates[{index}].{field}")


def serialize_semantic_review_packet(packet: Dict[str, Any]) -> str:
    """Serialize the canonical packet compactly while preserving every semantic field."""
    return json.dumps(packet, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def build_issue_research_effort_context(race_json: Dict[str, Any]) -> str:
    """Summarize durable issue attempts so reviewers can distinguish absence from omission."""
    state = race_json.get("pipeline_state") if isinstance(race_json.get("pipeline_state"), dict) else {}
    attempts = state.get("issue_attempts") if isinstance(state.get("issue_attempts"), dict) else {}
    research = state.get("issue_research") if isinstance(state.get("issue_research"), dict) else {}
    lines: List[str] = []
    required = [issue.value for issue in CanonicalIssue]
    for candidate in race_json.get("candidates") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        name = str(candidate["name"])
        issues = candidate.get("issues") if isinstance(candidate.get("issues"), dict) else {}
        attempted_slots = sum(int(attempts.get(f"issues:{name}:{issue}", 0) or 0) > 0 for issue in required)
        total_attempts = sum(max(0, int(attempts.get(f"issues:{name}:{issue}", 0) or 0)) for issue in required)
        completed_slots = sum(bool(str((issues.get(issue) or {}).get("stance") or "").strip()) for issue in required)
        no_position_slots = sum(
            _is_documented_absence(str((issues.get(issue) or {}).get("stance") or "")) for issue in required
        )
        unproven_absence = sum(
            _is_documented_absence(str((issues.get(issue) or {}).get("stance") or ""))
            and (
                not isinstance(research.get(f"issues:{name}:{issue}"), dict)
                or research[f"issues:{name}:{issue}"].get("status") != "completed"
                or int(research[f"issues:{name}:{issue}"].get("search_calls", 0) or 0)
                + int(research[f"issues:{name}:{issue}"].get("page_fetches", 0) or 0)
                < 2
            )
            for issue in required
        )
        researched_slots = sum(
            isinstance(research.get(f"issues:{name}:{issue}"), dict)
            and int(research[f"issues:{name}:{issue}"].get("search_calls", 0) or 0)
            + int(research[f"issues:{name}:{issue}"].get("page_fetches", 0) or 0)
            > 0
            for issue in required
        )
        lines.append(
            f"- {name}: {completed_slots}/12 terminal issue outputs; {attempted_slots}/12 slots with recorded "
            f"pipeline attempts ({total_attempts} total attempts); {no_position_slots} documented no-position "
            f"outputs; {researched_slots}/12 slots with recorded search/fetch activity; {unproven_absence} "
            f"no-position outputs without sufficient research provenance."
        )
    return "\n".join(lines) or "- No candidate issue-research attempt evidence is present."


def build_review_change_manifest(previous: Dict[str, Any] | None, current: Dict[str, Any]) -> str:
    """Build a deterministic changed-field manifest while always sending the full packet."""
    if previous is None:
        return "Initial review. No previous revision is available."

    changed_paths: List[str] = []

    def _walk(before: Any, after: Any, path: str) -> None:
        if type(before) is not type(after):
            changed_paths.append(path or "$")
            return
        if isinstance(before, dict):
            for key in sorted(set(before) | set(after)):
                child = f"{path}.{key}" if path else str(key)
                if key not in before or key not in after:
                    changed_paths.append(child)
                else:
                    _walk(before[key], after[key], child)
            return
        if isinstance(before, list):
            if len(before) != len(after):
                changed_paths.append(path)
            for index, (before_item, after_item) in enumerate(zip(before, after)):
                _walk(before_item, after_item, f"{path}[{index}]")
            return
        if before != after:
            changed_paths.append(path or "$")

    _walk(previous, current, "")
    if not changed_paths:
        return "No semantic fields changed since the previous review."
    return "Semantic fields changed since the previous review:\n" + "\n".join(f"- {path}" for path in changed_paths)


def is_substantive_race_description(description: Any, title: Any = "") -> bool:
    """Return True when a race description is meaningfully more than its title."""
    if not isinstance(description, str):
        return False
    text = " ".join(description.split())
    normalized_title = " ".join(str(title or "").split()).casefold()
    if len(text) < 120 or len(text.split()) < 20:
        return False
    if normalized_title and text.casefold() == normalized_title:
        return False
    return sum(text.count(mark) for mark in ".!?") >= 2


def _is_access_restricted_response(url: str, status_code: int) -> bool:
    """Return True when a response cannot reliably establish that a link is dead."""
    if status_code in (401, 403, 429):
        return True
    hostname = (urlparse(url).hostname or "").lower()
    # Facebook and Instagram commonly return synthetic 400/404 responses to
    # anonymous or automated requests even while the post is live in a normal
    # browser. Such a response is not evidence that a citation was deleted.
    return status_code in {400, 401, 403, 404, 410, 429} and hostname in _ACCESS_RESTRICTED_HOSTS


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


async def _run_single_review(
    race_id: str,
    profile_json: str,
    *,
    provider: str,
    model_override: Optional[str] = None,
    on_log: Optional[Callable] = None,
    change_manifest: str = "Initial review. No previous revision is available.",
    metrics_sink: Optional[Dict[str, Any]] = None,
    run_budget: RunBudget | None = None,
    race_identity_context_text: str = "",
    research_effort_context_text: str = "",
    correction_goal: str = "No correction goal was supplied.",
    failure_sink: Optional[List[Dict[str, Any]]] = None,
    prompts: Optional[tuple[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Run a single review agent role (claude, gemini, or grok).

    ``prompts`` is a (system, user) pair that replaces the race review prompts;
    the officials pipeline uses it to review one sitting official.
    """
    log = make_logger(on_log)
    system_prompt = REVIEW_SYSTEM
    user_prompt = REVIEW_USER.format(
        race_id=race_id,
        profile_json=profile_json,
        change_manifest=change_manifest,
        race_identity_context=race_identity_context_text,
        research_effort_context=research_effort_context_text,
        correction_goal=correction_goal,
        max_flags=REVIEW_MAX_FLAGS,
    )
    if prompts:
        system_prompt, user_prompt = prompts
    if provider not in _REVIEW_ROLES:
        return None
    model_name = normalize_model_id(model_override) or _review_model_for(provider, cheap_mode=False)
    try:
        log("info", f"  Reviewing with {model_name}...")
        review_data: Any = None
        problem = ""
        for attempt in range(2):
            prompt = user_prompt if attempt == 0 else user_prompt + _review_retry_instruction(problem)
            call_result = await _call_review_model(system_prompt, prompt, model=model_name, run_budget=run_budget)
            if isinstance(call_result, tuple):
                raw, usage = call_result
            else:
                raw, usage = call_result, {}
            truncated = usage.get("finish_reason") == "length"
            if metrics_sink is not None:
                _accumulate_review_metrics(metrics_sink, provider, model_name, usage, truncated=truncated)
            try:
                review_data = _extract_json(raw)
                if not isinstance(review_data, dict):
                    # The reviewer contract is a JSON object; a list (or a
                    # scalar) is a parse failure, so the tighter retry runs.
                    raise ValueError(f"expected a JSON object, got {type(review_data).__name__}")
                break
            except (json.JSONDecodeError, ValueError):
                completion_tokens = int(usage.get("completion_tokens", 0) or 0)
                problem = (
                    f"was cut off at the completion limit (finish_reason=length, {completion_tokens} completion tokens)"
                    if truncated
                    else (
                        "was not a JSON object"
                        if review_data is not None and not isinstance(review_data, dict)
                        else "was not valid JSON"
                    )
                )
                review_data = None
                if metrics_sink is not None:
                    metrics_sink["providers"][provider]["parse_failures"] += 1
                if attempt == 0:
                    log("warning", f"  {provider} review {problem} - retrying once with a tighter output bound")
        else:
            log("error", f"  {provider} review {problem} after one tighter retry - reviewer seat lost")
            detail = "truncated JSON" if truncated else "malformed JSON"
            _note_review_failure(failure_sink, provider, None, f"{detail}: reply {problem} (after one tighter retry)")
            return None

        if not isinstance(review_data, dict):
            log("warning", f"  {provider} review returned unexpected type {type(review_data).__name__} - skipping")
            _note_review_failure(failure_sink, provider, None, f"unexpected type {type(review_data).__name__}")
            return None

        score = _clamp_score(review_data.get("score"))
        if score is None:
            log("warning", f"  {provider} review returned no usable score ({review_data.get('score')!r})")
            _note_review_failure(failure_sink, provider, None, "no usable score")

        return {
            "model": model_name,
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "verdict": review_data.get("verdict", "flagged"),
            "score": score,
            "flags": review_data.get("flags", []),
            "summary": review_data.get("summary", ""),
        }
    except RunBudgetExceeded:
        raise
    except Exception as exc:
        if _is_review_control_flow(exc):
            raise
        log("warning", f"  {provider} review failed: {exc}")
        _note_review_failure(failure_sink, provider, exc, str(exc))
        return None


def _accumulate_review_metrics(
    metrics_sink: Dict[str, Any], provider: str, model_name: str, usage: Dict[str, Any], *, truncated: bool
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


def _is_review_control_flow(exc: BaseException) -> bool:
    return exc.__class__.__name__ in {"AgentCancelled", "HandoffFailed", "HandoffTriggered", "PipelineWorkRemaining"}


def _note_review_failure(
    failure_sink: Optional[List[Dict[str, Any]]], provider: str, exc: Optional[BaseException], detail: str
) -> None:
    if failure_sink is not None:
        failure_sink.append({"provider": provider, "exc": exc, "detail": (detail or "")[:200]})


def _record_reviewer_failures(race_json: Dict[str, Any], failures: List[Dict[str, Any]]) -> None:
    """Make a failed reviewer seat visible in run health instead of silently shrinking the panel."""
    if not failures:
        return
    from shared.run_health import RunFailureReason, classify_exception, record_step_failure

    for failure in failures:
        exc = failure.get("exc")
        reason = classify_exception(exc) if exc is not None else RunFailureReason.STEP_NO_DATA
        if reason not in {
            RunFailureReason.PROVIDER_AUTH_FAILURE,
            RunFailureReason.PROVIDER_RATE_LIMIT,
            RunFailureReason.PROVIDER_TIMEOUT,
        }:
            # A reviewer seat failing degrades the run; it does not by itself make
            # the research wrong. The quorum in compute_validation_grade decides
            # whether the remaining reviews may still pass the race.
            reason = RunFailureReason.STEP_NO_DATA
        detail = f"{failure.get('provider')} reviewer failed: {failure.get('detail') or 'no detail'}"
        # merge_detail: two seats failing for the same reason must both stay
        # named, not collapse into whichever was recorded first.
        record_step_failure(race_json, "review", reason, detail, merge_detail=True)


# Failures that will not resolve themselves on a retry, so the citation can be
# dropped deterministically instead of being handed back to a model. A host that
# does not resolve is at least as dead as a 404.
_PERMANENT_DNS_FAILURE_MARKERS = (
    "name or service not known",
    "nodename nor servname provided",
    "getaddrinfo failed",
    "no address associated with hostname",
    "name does not resolve",
)


def _is_permanent_link_failure(exc: Exception) -> bool:
    """True when a fetch failure means the URL is gone, not merely unreachable now."""
    if isinstance(exc, ValueError):
        return True  # malformed / disallowed URL
    text = str(exc).casefold()
    if any(marker in text for marker in _PERMANENT_DNS_FAILURE_MARKERS):
        return True
    # A certificate that does not validate makes the address unusable as a
    # citation until someone fixes the host, which is not something a rerun can
    # resolve. Common on "www." variants of state election sites.
    return "certificate_verify_failed" in text or "certificate verify failed" in text


async def _verify_url(client: httpx.AsyncClient, url: str) -> Optional[tuple[str, bool]]:
    """Check a URL through the SSRF-safe fetch path.

    Returns ``None`` when healthy, otherwise ``(reason, permanent)``.
    """
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        }
        resp = await _get_validated(client, url, headers=headers)
        if _is_access_restricted_response(url, resp.status_code):
            return None
        if resp.status_code >= 400:
            return f"HTTP error {resp.status_code}", resp.status_code in {404, 410}
        return None
    except (httpx.HTTPError, ValueError) as exc:
        return f"Request failed: {exc}", _is_permanent_link_failure(exc)
    except Exception as exc:
        return f"Error: {exc}", False


async def check_profile_links(
    race_json: Dict[str, Any],
    on_log: Optional[Callable] = None,
    run_budget: RunBudget | None = None,
) -> Optional[Dict[str, Any]]:
    """Programmatically verify all source URLs in the profile."""
    log = make_logger(on_log)
    # A campaign page is often cited for several issues. Check each unique URL
    # once: concurrently hammering the same host produced mixed 200/404 bot-wall
    # responses, and one synthetic 404 then removed every valid occurrence.
    paths_by_url: Dict[str, List[str]] = {}

    def add_url(url: Any, path: str) -> None:
        normalized = str(url or "").strip()
        if normalized:
            paths_by_url.setdefault(normalized, []).append(path)

    # 1. Extract candidate sources
    for c_idx, c in enumerate(race_json.get("candidates", [])):
        # Summary sources
        for s_idx, src in enumerate(c.get("summary_sources", [])):
            if isinstance(src, dict) and src.get("url"):
                add_url(src["url"], f"candidates[{c_idx}].summary_sources[{s_idx}].url")

        # Issue sources
        for issue, issue_data in c.get("issues", {}).items():
            if isinstance(issue_data, dict):
                for s_idx, src in enumerate(issue_data.get("sources", [])):
                    if isinstance(src, dict) and src.get("url"):
                        add_url(src["url"], f"candidates[{c_idx}].issues.{issue}.sources[{s_idx}].url")

        # Donor sources
        for s_idx, src in enumerate(c.get("donor_sources", [])):
            if isinstance(src, dict) and src.get("url"):
                add_url(src["url"], f"candidates[{c_idx}].donor_sources[{s_idx}].url")

        # Voting sources
        for s_idx, src in enumerate(c.get("voting_sources", [])):
            if isinstance(src, dict) and src.get("url"):
                add_url(src["url"], f"candidates[{c_idx}].voting_sources[{s_idx}].url")

    if not paths_by_url:
        return None

    occurrence_count = sum(len(paths) for paths in paths_by_url.values())
    log("info", f"  Verifying {len(paths_by_url)} unique source links ({occurrence_count} citation occurrences)...")

    # Run link checks concurrently with a limit on concurrent requests
    sem = asyncio.Semaphore(10)
    timeout = run_budget.bounded_timeout(5.0, minimum_seconds=2.0, operation="review link check") if run_budget else 5.0
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:

        async def _check(url: str):
            async with sem:
                err = await _verify_url(client, url)
                return url, err

        tasks = [_check(url) for url in paths_by_url]
        check_results = await asyncio.gather(*tasks)

    flags = []
    for url, err in check_results:
        if err:
            reason, permanent = err
            # Severity tracks what the check actually establishes. A 404, a 410,
            # an unresolvable host or a bad certificate is real evidence the
            # citation is gone. A timeout, a connection reset or a 5xx says only
            # that the host misbehaved during this one scan, which is a weaker
            # claim — reporting both as warnings let a single flaky fetch speak
            # with the authority of a confirmed dead link. 401/403/429 never
            # reach here at all; _is_access_restricted_response already treats
            # bot-blocking as no evidence either way.
            for path in paths_by_url[url]:
                flags.append(
                    {
                        "field": path,
                        "concern": (
                            f"Cited source URL ({url}) returned a dead link: {reason}."
                            if permanent
                            else f"Cited source URL ({url}) was unreachable during this check: {reason}."
                        ),
                        "suggestion": (
                            "Verify the URL, find a replacement source, and update the stance."
                            if permanent
                            else "Re-check the URL; this may be a transient outage rather than a broken citation."
                        ),
                        "severity": "warning" if permanent else "info",
                        # Machine-readable so deterministic cleanup does not have to
                        # parse these back out of prose. Recovering the URL by regex
                        # truncated any address containing parentheses — which covers
                        # every Ballotpedia/Wikipedia disambiguation link — so those
                        # citations could never be matched and removed.
                        "permanent_failure": permanent,
                        "url": url,
                    }
                )

    confirmed = sum(1 for flag in flags if flag.get("permanent_failure"))
    unreachable = len(flags) - confirmed
    verdict = "flagged" if confirmed else "approved"
    summary = (
        f"Scanned {len(paths_by_url)} unique source links across {occurrence_count} citation occurrence(s). "
        f"Found {confirmed} dead citation occurrence(s) "
        f"and {unreachable} that were unreachable without confirming they are gone."
    )
    log("info", f"  Link Validator: {verdict} ({confirmed} dead, {unreachable} unreachable)")

    return {
        "model": "automated-link-validator",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "score": None,
        "flags": flags,
        "summary": summary,
    }


def _remove_confirmed_dead_candidate_sources(race_json: Dict[str, Any], link_review: Dict[str, Any]) -> int:
    """Remove candidate URLs the link validator confirmed are permanently gone.

    Covers HTTP 404/410 and unresolvable hosts. A DNS failure used to fall through
    to the model, which then had to remove the citation by hand — in practice it
    never did, and the unfixable flag blocked publication indefinitely.
    """
    if not isinstance(link_review, dict):
        return 0
    removals: Dict[int, set[str]] = {}
    for flag in link_review.get("flags") or []:
        if not isinstance(flag, dict):
            continue
        concern = str(flag.get("concern") or "")
        permanent = flag.get("permanent_failure")
        if permanent is None:
            # Reviews stored before permanent_failure existed.
            permanent = "HTTP error 404" in concern or "HTTP error 410" in concern
        if not permanent:
            continue
        field_match = re.match(r"candidates\[(\d+)\]", str(flag.get("field") or ""))
        if not field_match:
            continue
        url = str(flag.get("url") or "").strip()
        if not url:
            # Reviews stored before the flag carried its URL. The regex truncates
            # any address containing parentheses, so it is a fallback only.
            url_match = re.search(r"Cited source URL \((https?://[^)]+)\)", concern)
            url = url_match.group(1) if url_match else ""
        if url:
            removals.setdefault(int(field_match.group(1)), set()).add(url)

    removed = 0
    candidates = race_json.get("candidates") or []
    for candidate_index, urls in removals.items():
        if candidate_index >= len(candidates) or not isinstance(candidates[candidate_index], dict):
            continue
        candidate = candidates[candidate_index]
        for key in ("roster_sources", "summary_sources", "donor_sources", "voting_sources", "links"):
            items = candidate.get(key)
            if isinstance(items, list):
                kept = [item for item in items if not (isinstance(item, dict) and str(item.get("url") or "").strip() in urls)]
                removed += len(items) - len(kept)
                candidate[key] = kept
        for key in ("donor_source_url", "voting_source_url"):
            if str(candidate.get(key) or "").strip() in urls:
                candidate[key] = None
                removed += 1
        for issue in (candidate.get("issues") or {}).values():
            if not isinstance(issue, dict) or not isinstance(issue.get("sources"), list):
                continue
            sources = issue["sources"]
            kept = [item for item in sources if not (isinstance(item, dict) and str(item.get("url") or "").strip() in urls)]
            removed += len(sources) - len(kept)
            issue["sources"] = kept

        pipeline_state = race_json.setdefault("pipeline_state", {})
        tombstones = pipeline_state.setdefault("removed_source_urls", [])
        candidate_name = str(candidate.get("name") or "").strip()
        for url in urls:
            tombstone = {"candidate_name": candidate_name, "url": url}
            if tombstone not in tombstones:
                tombstones.append(tombstone)
    return removed


def _is_documented_absence(stance: str) -> bool:
    normalized = stance.casefold()
    return "no public position found" in normalized or "no publicly stated position" in normalized


def _implausible_incumbency_claim(race_json: Dict[str, Any]) -> Optional[str]:
    office = str(race_json.get("office") or "").casefold()
    term_years = 2 if "house" in office or "representative" in office else 6 if "senate" in office else None
    if term_years is None:
        return None
    election_date = str(race_json.get("election_date") or "")
    try:
        election_year = int(election_date[:4])
    except (TypeError, ValueError):
        return None

    plausible_terms = []
    for candidate in race_json.get("candidates") or []:
        if not isinstance(candidate, dict) or not candidate.get("incumbent"):
            continue
        starts = [
            entry.get("start_year")
            for entry in candidate.get("career_history") or []
            if isinstance(entry, dict)
            and isinstance(entry.get("start_year"), int)
            and (
                "representative" in str(entry.get("title") or "").casefold()
                or "senator" in str(entry.get("title") or "").casefold()
            )
        ]
        if starts:
            plausible_terms.append(max(1, (election_year - min(starts) + term_years - 1) // term_years))
    if not plausible_terms:
        return None

    forecast_text = json.dumps(race_json.get("forecast") or {}, ensure_ascii=True)
    for match in re.finditer(r"\b(\d+)[ -]term\b", forecast_text, flags=re.IGNORECASE):
        claimed_terms = int(match.group(1))
        if claimed_terms > max(plausible_terms) + 1:
            return f"Forecast claims a {claimed_terms}-term incumbency, but candidate career dates support at most about {max(plausible_terms)} completed terms."
    return None


# A stored image filename often spells out whose picture it is. When it spells
# out a *different* person, that is the cheapest possible signal that the wrong
# photo was attached -- and the only one that catches a technically valid,
# reachable, correctly-typed image of somebody else.
_IMAGE_NAME_STOPWORDS = frozenset(
    {
        "congress",
        "congressional",
        "senate",
        "senator",
        "house",
        "rep",
        "representative",
        "gov",
        "governor",
        "candidate",
        "campaign",
        "official",
        "portrait",
        "headshot",
        "photo",
        "image",
        "img",
        "pic",
        "picture",
        "profile",
        "avatar",
        "thumb",
        "thumbnail",
        "final",
        "small",
        "medium",
        "large",
        "web",
        "square",
        "crop",
        "cropped",
        "edit",
        "edited",
        "copy",
        "new",
        "updated",
        "scaled",
        "resized",
        "for",
        "the",
        "and",
        "of",
        "district",
        "county",
        "state",
        "committee",
        "party",
        "democratic",
        "republican",
        "libertarian",
        "green",
        "independent",
        "press",
        "news",
        "media",
        "release",
        "jr",
        "sr",
        "ii",
        "iii",
        "iv",
        "dr",
        "mr",
        "mrs",
        "ms",
        "screenshot",
        "untitled",
        "design",
        "picsart",
        "envato",
        "labs",
        "base",
        "dpi",
    }
)

_IMAGE_NAME_TOKEN = re.compile(r"[A-Za-z][a-z]{2,}")


def _fold_accents(text: str) -> str:
    """Strip diacritics so `Duenas` matches `Dueñas`."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(ch))


def _image_basename(url: str) -> str:
    try:
        basename = unquote(urlparse(str(url)).path).rsplit("/", 1)[-1]
    except Exception:
        return ""
    return re.sub(r"\.[A-Za-z0-9]{1,5}$", "", _fold_accents(basename))


def _image_filename_name_tokens(url: str) -> set[str]:
    """Name-like words a stored image filename asserts about its subject.

    Splits CamelCase and separator-delimited filenames, drops photo jargon and
    ordinals, and ignores anything that is not a plausible name word. An opaque
    filename -- a UUID, a hash, a bare numeric id -- asserts nothing and yields
    an empty set, which is what keeps this quiet for the many hosts that serve
    perfectly good portraits under meaningless names.
    """
    tokens = {match.group(0).lower() for match in _IMAGE_NAME_TOKEN.finditer(_image_basename(url))}
    # A name word has a vowel. Without this, a random upload id like
    # `fu_scd4d3djdzh8w2c` yields "scd" and "djdzh" and reads as two names.
    return {token for token in tokens if token not in _IMAGE_NAME_STOPWORDS and re.search(r"[aeiouy]", token)}


def _candidate_name_tokens(name: str) -> set[str]:
    parts = {part.strip(".,'\"").lower() for part in re.split(r"[\s\-']+", _fold_accents(name or "")) if part.strip()}
    return {part for part in parts if len(part) > 2 and part not in _IMAGE_NAME_STOPWORDS}


def image_filename_contradicts_candidate(url: Any, name: Any) -> bool:
    """True when the filename names somebody, and it is not this candidate.

    Deliberately silent unless the filename makes a claim: it must contain at
    least two name-like words -- a single word is as likely to be a nickname,
    a photographer, or an event as a surname. Requires a full miss on every
    token, so `Marcy_Kaptur.jpg`, `DerekMerrin2024.jpeg` and
    `Matthew_Althaus_20260410_061023.jpg` all pass.

    What it catches is the case nothing else does: co-house-04 stored
    `JohnPadoraJr2025.jpg` -- a real Ballotpedia portrait, reachable, correct
    content type -- as Douglas Mangeris. Only a reviewer reading the filename
    noticed.
    """
    if not url or not name:
        return False
    filename_tokens = _image_filename_name_tokens(url)
    if len(filename_tokens) < 2:
        return False
    candidate_tokens = _candidate_name_tokens(name)
    if not candidate_tokens:
        return False
    if filename_tokens & candidate_tokens:
        return False
    # A surname the tokenizer split ("LaLota" -> "la", "lota") or ran together
    # ("dougmangeris") still counts as a match, so compare against the flattened
    # basename as well.
    flattened = re.sub(r"[^a-z]", "", _image_basename(url).lower())
    return not any(token in flattened for token in candidate_tokens)


def check_profile_quality(race_json: Dict[str, Any], *, issues_step_ran: bool = True) -> Dict[str, Any]:
    """Run deterministic checks for important quality failures reviewers may miss.

    ``issues_step_ran`` says whether issue research was in scope for this run. A
    lightweight refresh deliberately skips it, and grading such a run on stances
    it was never asked to collect measures the wrong thing: md-house-01-2026 was
    approved by 3/3 reviewers at an average of 93 and still landed on grade C,
    because the absent stances capped the score at 79 and blocked publication.
    The gap is still reported — it is real, and the race does need issue research
    eventually — but as ``info`` so it does not fail a run that was never trying.
    """
    flags = []
    try:
        RaceJSON.model_validate(race_json)
    except Exception as exc:
        flags.append(
            {
                "field": "$",
                "concern": f"RaceJSON schema validation failed: {exc}",
                "suggestion": "Correct the schema errors before publishing.",
                "severity": "error",
            }
        )
    if not is_substantive_race_description(race_json.get("description"), race_json.get("title")):
        flags.append(
            {
                "field": "description",
                "concern": "Race description is missing, title-like, or too brief to explain the contest.",
                "suggestion": "Write a 3-4 sentence nonpartisan overview covering the office, candidates, political context, and key contrasts.",
                "severity": "error",
            }
        )

    seen_urls: Dict[str, str] = {}
    duplicate_urls: set[tuple[str, str]] = set()
    stale_sources: set[str] = set()
    now = datetime.now(timezone.utc)

    def _scan(value: Any, path: str) -> None:
        if isinstance(value, dict):
            url = value.get("url")
            if isinstance(url, str) and url:
                if url in seen_urls:
                    duplicate_urls.add((path, seen_urls[url]))
                else:
                    seen_urls[url] = path
                last_accessed = value.get("last_accessed")
                if last_accessed:
                    try:
                        accessed_at = datetime.fromisoformat(str(last_accessed).replace("Z", "+00:00"))
                        if accessed_at.tzinfo is None:
                            accessed_at = accessed_at.replace(tzinfo=timezone.utc)
                        if now - accessed_at > _STALE_ACCESS_THRESHOLD:
                            stale_sources.add(path)
                    except ValueError:
                        pass
            for key, child in value.items():
                _scan(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                _scan(child, f"{path}[{index}]")

    _scan(build_semantic_review_packet(race_json), "")
    for duplicate_path, original_path in sorted(duplicate_urls):
        flags.append(
            {
                "field": duplicate_path,
                "concern": f"Duplicate source URL also appears at {original_path}.",
                "suggestion": "Remove the redundant source entry.",
                "severity": "info",
            }
        )
    for path in sorted(stale_sources):
        flags.append(
            {
                "field": f"{path}.last_accessed",
                "concern": "Source access verification is more than one year old.",
                "suggestion": "Re-open the source and refresh last_accessed before publishing.",
                "severity": "warning",
            }
        )

    for poll_index, poll in enumerate(race_json.get("polling") or []):
        problem = polling_semantic_problem(poll, race_json.get("polling_note"))
        if problem:
            flags.append(
                {
                    "field": f"polling[{poll_index}]",
                    "concern": problem,
                    "suggestion": "Remove the entry or replace it with a genuine opinion poll from a named polling organization.",
                    "severity": "error",
                }
            )

    incumbency_problem = _implausible_incumbency_claim(race_json)
    if incumbency_problem:
        flags.append(
            {
                "field": "forecast.rationale",
                "concern": incumbency_problem,
                "suggestion": "Recalculate years and completed terms from the candidate's documented service dates.",
                "severity": "error",
            }
        )

    required_issues = {issue.value for issue in CanonicalIssue}
    state = race_json.get("pipeline_state") if isinstance(race_json.get("pipeline_state"), dict) else {}
    issue_research = state.get("issue_research") if isinstance(state.get("issue_research"), dict) else {}
    for index, candidate in enumerate(race_json.get("candidates") or []):
        if not isinstance(candidate, dict):
            continue
        if image_filename_contradicts_candidate(candidate.get("image_url"), candidate.get("name")):
            flags.append(
                {
                    "field": f"candidates[{index}].image_url",
                    "concern": (
                        "Stored image filename names a different person than this candidate; "
                        "the photo may belong to somebody else."
                    ),
                    "suggestion": "Open the image and confirm it shows this candidate; clear image_url if it does not.",
                    "severity": "warning",
                }
            )
        issues = candidate.get("issues")
        issue_names = set(issues) if isinstance(issues, dict) else set()
        missing_issues = sorted(required_issues - issue_names)
        if missing_issues:
            flags.append(
                {
                    "field": f"candidates[{index}].issues",
                    "concern": f"Candidate is missing canonical issues: {', '.join(missing_issues)}.",
                    "suggestion": "Complete all canonical issue stances before final review."
                    if issues_step_ran
                    else "Issue research was not part of this run; queue the issues step when depth is wanted.",
                    "severity": "error" if issues_step_ran else "info",
                }
            )
        summary = candidate.get("summary")
        if isinstance(summary, str) and summary.strip() and not candidate.get("summary_sources"):
            flags.append(
                {
                    "field": f"candidates[{index}].summary_sources",
                    "concern": "Candidate summary has no supporting sources.",
                    "suggestion": "Add sources supporting the biographical and campaign claims in the summary.",
                    "severity": "warning",
                }
            )
        donor_summary = str(candidate.get("donor_summary") or "").strip()
        if donor_summary and not candidate.get("donor_sources") and not candidate.get("donor_source_url"):
            flags.append(
                {
                    "field": f"candidates[{index}].donor_sources",
                    "concern": "Candidate finance summary has no supporting sources.",
                    "suggestion": "Add an FEC filing or another reliable campaign-finance source.",
                    "severity": "warning",
                }
            )
        voting_summary = str(candidate.get("voting_summary") or "").strip()
        if voting_summary and not candidate.get("voting_sources") and not candidate.get("voting_source_url"):
            flags.append(
                {
                    "field": f"candidates[{index}].voting_sources",
                    "concern": "Candidate voting or public-record summary has no supporting sources.",
                    "suggestion": "Add official legislative, government, or reliable public-record sources.",
                    "severity": "warning",
                }
            )
        if isinstance(issues, dict):
            for issue_name, issue_data in issues.items():
                if not isinstance(issue_data, dict):
                    continue
                stance = str(issue_data.get("stance") or "").strip()
                attempt_key = f"issues:{candidate.get('name')}:{issue_name}"
                # The stance-level audit is durable; pipeline_state is rebuilt per
                # logical run and only describes the candidates that run touched.
                audit = issue_data.get("research_audit")
                if not isinstance(audit, dict):
                    audit = issue_research.get(attempt_key)
                researched_actions = (
                    int(audit.get("search_calls", 0) or 0) + int(audit.get("page_fetches", 0) or 0)
                    if isinstance(audit, dict)
                    else 0
                )
                if _is_documented_absence(stance) and issue_data.get("sources"):
                    # A source-backed absence is itself evidence that the issue was
                    # researched. Older drafts predate provenance logging, so do
                    # not reject their citations merely because no audit survived.
                    continue
                if _is_documented_absence(stance) and not isinstance(audit, dict) and attempt_key not in issue_research:
                    # Scoped per stance, not per race. This used to require the whole
                    # race's issue_research map to be empty, which made the legacy
                    # exemption depend on whether some *other* candidate happened to be
                    # researched in the same run. A targeted run populates the map for
                    # the candidate it touched, so every untouched candidate's older
                    # absences were suddenly error-severity and failed the whole race —
                    # review would name a candidate the run was never asked to revisit.
                    flags.append(
                        {
                            "field": f"candidates[{index}].issues.{issue_name}.stance",
                            "concern": "No-position result has no recorded research telemetry; this legacy draft predates provenance logging.",
                            "suggestion": "Retain supporting sources when available; future issue runs will record search provenance.",
                            "severity": "info",
                        }
                    )
                elif _is_documented_absence(stance) and (
                    not isinstance(audit, dict) or audit.get("status") != "completed" or researched_actions < 2
                ):
                    flags.append(
                        {
                            "field": f"candidates[{index}].issues.{issue_name}.stance",
                            "concern": "No-position result lacks a completed audit with at least two recorded research actions.",
                            "suggestion": "Run the issues phase so absence is documented after an actual bounded search.",
                            "severity": "error",
                        }
                    )
                if stance and not _is_documented_absence(stance) and not issue_data.get("sources"):
                    # Error, not warning. A stance that asserts something about a
                    # candidate with nothing behind it is the one defect that can
                    # do real harm if it ships, and a warning does not stop it.
                    #
                    # ri-senate reached `ready: true` at grade B 89 carrying an
                    # unsourced claim that a named candidate had attacked a sitting
                    # senator over antisemitism, dated to the day it was written.
                    # Two model reviewers flagged it, a third run reworded it, and
                    # the flag went away while the empty sources array stayed. The
                    # deterministic check saw it every time and only ever warned.
                    #
                    # Measured across the published catalogue before promoting this:
                    # 69 of 17,138 substantive stances lack sources, 0.40%, in 33
                    # races. One of them is the literal string "(Draft)".
                    flags.append(
                        {
                            "field": f"candidates[{index}].issues.{issue_name}.sources",
                            "concern": "Substantive issue stance has no supporting sources.",
                            "suggestion": "Add a source, or replace the stance with a documented no-position result.",
                            "severity": "error",
                        }
                    )
    # Loaded wording in the site's own voice ("far-right Republican"). Warning
    # severity, so the iteration pass gets it as an actionable flag and the
    # grade cannot be an A until it is rewritten (see compute_validation_grade).
    flags.extend(neutrality_flags(race_json))
    verdict = "flagged" if flags else "approved"
    return {
        "model": "automated-profile-quality",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "score": None,
        "flags": flags,
        "summary": "Deterministic profile quality checks passed."
        if not flags
        else f"Found {len(flags)} profile quality issue(s).",
    }


async def run_reviews(
    race_id: str,
    race_json: Dict[str, Any],
    *,
    on_log: Optional[Callable] = None,
    cheap_mode: bool = True,
    claude_model: Optional[str] = None,
    gemini_model: Optional[str] = None,
    grok_model: Optional[str] = None,
    review_providers: Optional[List[str]] = None,
    change_manifest: str = "Initial review. No previous revision is available.",
    semantic_packet: Optional[Dict[str, Any]] = None,
    metrics_sink: Optional[Dict[str, Any]] = None,
    review_cache: Optional[Dict[str, Any]] = None,
    run_budget: RunBudget | None = None,
    issues_step_ran: bool = True,
    goal: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run review roles in parallel through OpenRouter."""
    import os

    requested_providers = (
        [provider for provider in review_providers if provider in _REVIEW_ROLES]
        if review_providers is not None
        else list(_REVIEW_ROLES)
    )

    if not os.environ.get("OPENROUTER_API_KEY"):
        log = make_logger(on_log)
        for provider in requested_providers:
            log("warning", f"  {provider} review failed: OPENROUTER_API_KEY is not set")
        _record_reviewer_failures(
            race_json,
            [
                {"provider": provider, "exc": None, "detail": "OPENROUTER_API_KEY is not set"}
                for provider in requested_providers
            ],
        )
        return []

    packet = semantic_packet if semantic_packet is not None else build_semantic_review_packet(race_json)
    validate_semantic_review_packet(race_json, packet)
    profile_json = serialize_semantic_review_packet(packet)
    research_effort_context = build_issue_research_effort_context(race_json)
    packet_key = hashlib.sha256(f"{profile_json}\n{research_effort_context}".encode("utf-8")).hexdigest()
    if metrics_sink is not None:
        metrics_sink["whole_profile"] = True
        metrics_sink["configured_providers"] = requested_providers
        metrics_sink["packet_revisions"] = int(metrics_sink.get("packet_revisions", 0)) + 1
        metrics_sink["packet_chars"] = len(profile_json)
        metrics_sink["packet_estimated_tokens"] = max(1, len(profile_json) // 4)
    model_overrides = {"claude": claude_model, "gemini": gemini_model, "grok": grok_model}
    identity_context = race_identity_context(race_json)

    tasks = []
    reviewer_failures: List[Dict[str, Any]] = []
    for provider in requested_providers:
        effective_model = normalize_model_id(model_overrides.get(provider)) or _review_model_for(
            provider, cheap_mode=bool(cheap_mode)
        )
        tasks.append(
            _run_single_review(
                race_id,
                profile_json,
                provider=provider,
                model_override=effective_model,
                on_log=on_log,
                change_manifest=change_manifest,
                metrics_sink=metrics_sink,
                run_budget=run_budget,
                race_identity_context_text=identity_context,
                research_effort_context_text=research_effort_context,
                correction_goal=goal or "No correction goal was supplied.",
                failure_sink=reviewer_failures,
            )
        )

    results = await asyncio.gather(*tasks)
    results_list = [r for r in results if r is not None]
    _record_reviewer_failures(race_json, reviewer_failures)

    cache = review_cache if review_cache is not None else {}
    cached_deterministic = cache.get(packet_key)
    if cached_deterministic is None:
        link_review = await check_profile_links(race_json, on_log=on_log, run_budget=run_budget)
        removed_dead_sources = _remove_confirmed_dead_candidate_sources(race_json, link_review)
        if removed_dead_sources:
            if on_log:
                on_log(
                    "warning",
                    f"Removed {removed_dead_sources} candidate source occurrence(s) confirmed dead by HTTP status.",
                )
            link_review = await check_profile_links(race_json, on_log=on_log, run_budget=run_budget)
        quality_review = check_profile_quality(race_json, issues_step_ran=issues_step_ran)
        cached_deterministic = {
            "link_review": copy.deepcopy(link_review),
            "quality_review": copy.deepcopy(quality_review),
        }
        cache[packet_key] = cached_deterministic
    else:
        link_review = copy.deepcopy(cached_deterministic["link_review"])
        quality_review = copy.deepcopy(cached_deterministic["quality_review"])

    if link_review is not None:
        results_list.append(link_review)
    results_list.append(quality_review)

    return results_list


def _flag_identity(flag: Dict[str, Any]) -> tuple:
    """Key a flag by the defect it describes, not by which reviewer raised it."""
    field = str(flag.get("field") or "").strip().casefold()
    if field:
        return ("field", field)
    # A flag with no field is not tied to a location, so fall back to its text.
    # Collapsing all field-less flags together would hide unrelated problems.
    concern = " ".join(str(flag.get("concern") or "").split()).casefold()
    return ("concern", concern)


_POSITIONAL_FIELD_PATTERN = re.compile(r"^candidates\[(\d+)\]")

_STALE_REVIEW_REASON = "Roster changed after this review was written; positional flags no longer describe these candidates."


_ROSTER_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})


def _roster_name_key(name: Any) -> str:
    """Normalize a candidate name so cosmetic edits keep the same roster identity.

    Casefolds, strips diacritics and punctuation, collapses whitespace, and
    drops single-letter middle initials and generational suffixes, so
    "José A. Peña Jr." and "jose pena" are the same person.
    """
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", str(name or "")) if not unicodedata.combining(ch))
    joined = re.sub(r"['\u2019.]", "", folded.casefold())  # O'Neil == ONeil, J.D. == JD
    tokens = re.sub(r"[^\w\s]|_", " ", joined).split()
    tokens = [t for t in tokens if t not in _ROSTER_NAME_SUFFIXES]
    return " ".join(t for index, t in enumerate(tokens) if index == 0 or index == len(tokens) - 1 or len(t) > 1)


def _roster_names(race_json: Optional[Dict[str, Any]]) -> List[Any]:
    if not isinstance(race_json, dict):
        return []
    return [candidate.get("name") for candidate in race_json.get("candidates") or [] if isinstance(candidate, dict)]


def roster_fingerprint(race_json: Optional[Dict[str, Any]]) -> str:
    """Stable digest of the candidate roster a set of reviews was written against.

    The digest ignores cosmetic spelling (case, punctuation, diacritics, middle
    initials, suffixes) so a name tidy-up doesn't make every carried-forward
    review stale. Order still counts: review flags are positional
    (``candidates[2].image_url``), so after a reorder they would point at the
    wrong person.
    """
    names = [_roster_name_key(name) for name in _roster_names(race_json)]
    if not names:
        return ""
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()


def _legacy_roster_fingerprint(race_json: Optional[Dict[str, Any]]) -> str:
    """The pre-normalization ordered digest, so reviews stamped with it are not all stale on deploy."""
    names = [re.sub(r"\s+", " ", str(name or "")).strip().casefold() for name in _roster_names(race_json)]
    if not names:
        return ""
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()


def stamp_roster_fingerprint(reviews: List[Dict[str, Any]], race_json: Dict[str, Any]) -> None:
    """Record which roster each review judged, so a later run can tell it is stale."""
    fingerprint = roster_fingerprint(race_json)
    for review in reviews:
        if isinstance(review, dict):
            review["roster_fingerprint"] = fingerprint


def invalidate_stale_reviews(race_json: Dict[str, Any], *, baseline_race_json: Optional[Dict[str, Any]] = None) -> int:
    """Mark carried-forward reviews that judged a roster this race no longer has.

    A refresh does not re-run ``review``, so reviews from an earlier run ride
    along unchanged onto the new draft. When the refresh also changed the roster,
    those reviews describe people who are no longer candidates, yet their
    error-severity flags still fail the grade and block publication — so a
    refresh that *fixes* a flagged problem inherits the flag that blocks it.
    Worse, the flags are positional, so ``candidates[1].image_url`` silently
    re-points at whoever now occupies that slot and actively misleads a reader.

    Flags are kept rather than deleted, marked ``stale`` so the audit trail
    survives, and skipped by grading and the publish gate. Only positional flags
    are invalidated: a race-level concern (a bad title, a dead source) is just as
    true after the roster changes.

    ``baseline_race_json`` is the draft as it stood when this run started. It
    lets reviews written before fingerprints existed still be judged: such a
    review can only have addressed the roster the run began with, so a roster the
    run has since changed makes it stale.
    """
    if not isinstance(race_json, dict):
        return 0
    reviews = race_json.get("reviews")
    if not isinstance(reviews, list):
        return 0

    current = roster_fingerprint(race_json)
    # A review stamped before fingerprints were normalized still matches the
    # roster it judged if the legacy (ordered, raw-name) digest matches.
    current_forms = {current, _legacy_roster_fingerprint(race_json)}
    baseline = roster_fingerprint(baseline_race_json) if isinstance(baseline_race_json, dict) else None

    stale_reviews = 0
    for review in reviews:
        if not isinstance(review, dict) or review.get("stale"):
            continue
        stored = review.get("roster_fingerprint")
        if isinstance(stored, str) and stored:
            is_stale = stored not in current_forms
        elif baseline is not None:
            is_stale = baseline != current
        else:
            # No fingerprint and no baseline to infer one from. Staleness is
            # unprovable, and guessing would discard sound review work.
            is_stale = False
        if not is_stale:
            continue

        stale_reviews += 1
        review["stale"] = True
        review["stale_reason"] = _STALE_REVIEW_REASON
        for flag in review.get("flags") or []:
            if isinstance(flag, dict) and _POSITIONAL_FIELD_PATTERN.match(str(flag.get("field") or "")):
                flag["stale"] = True
    return stale_reviews


def has_stale_reviews(race_json: Optional[Dict[str, Any]]) -> bool:
    """True when any stored review was written against a superseded roster."""
    if not isinstance(race_json, dict):
        return False
    return any(isinstance(review, dict) and review.get("stale") for review in race_json.get("reviews") or [])


def _distinct_flags(reviews: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten reviewer flags, counting each distinct defect once.

    Independent reviewers converging on the same field is corroboration that the
    defect is real — it is not evidence of N separate defects. Counting the raw
    total let one two-field data problem spotted by two models cost four times
    the warning penalty, which pushed an otherwise-A race under the pass mark
    and blocked its publish.
    """
    distinct: Dict[tuple, Dict[str, Any]] = {}
    for review in reviews:
        for flag in review.get("flags") or []:
            if not isinstance(flag, dict):
                continue
            if flag.get("stale"):
                continue
            identity = _flag_identity(flag)
            previous = distinct.get(identity)
            severity_rank = {"info": 0, "warning": 1, "error": 2}
            if previous is None or severity_rank.get(str(flag.get("severity") or "info"), 0) > severity_rank.get(
                str(previous.get("severity") or "info"), 0
            ):
                distinct[identity] = flag
    return list(distinct.values())


def _has_any_issue_stance(race_json: Optional[Dict[str, Any]]) -> bool:
    """True when at least one candidate carries at least one issue stance."""
    if not isinstance(race_json, dict):
        return False
    for candidate in race_json.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        issues = candidate.get("issues")
        if not isinstance(issues, dict):
            continue
        for issue_data in issues.values():
            if isinstance(issue_data, dict) and str(issue_data.get("stance") or "").strip():
                return True
    return False


def compute_validation_grade(
    reviews: List[Dict[str, Any]],
    race_json: Optional[Dict[str, Any]] = None,
    *,
    min_reviews: int = REVIEW_QUORUM,
) -> Optional[Dict[str, Any]]:
    """Compute an aggregate validation grade from review scores.

    ``race_json`` is optional so existing callers keep working, but passing it
    lets the grade refuse to speak about a race it did not actually assess. A
    race with candidates and no issue stances at all was scoring a passing A —
    az-06-house-2026 sat on the live site at A/92 with 3 reviewers approving and
    zero stances for all four candidates, which reads to a voter as "we checked
    this and it is good" when the substance was never collected. Returning
    ``None`` states the honest thing instead: not assessed. Publication is
    unaffected, since an absent grade is already treated as ungraded rather than
    failed. A maintenance-only refresh of a race with no issue stances will
    replace a stale stored grade with this honest ungraded result.

    ``min_reviews`` is the reviewer quorum: fewer usable model scores than this
    can still produce a grade, but never a passing one. Without it, two of three
    reviewers failing silently left one model's score speaking for the panel.
    """
    automated_models = {"automated-link-validator", "automated-profile-quality"}
    eligible_reviews = [r for r in reviews if r.get("model") not in automated_models]

    # A review of a roster the race has since replaced only speaks for the race
    # when nothing current exists.
    scored_reviews = [r for r in eligible_reviews if not r.get("stale")] or eligible_reviews
    scores = [score for score in (_clamp_score(r.get("score")) for r in scored_reviews) if score is not None]
    if not scores:
        scores = [score for score in (_clamp_score(r.get("score")) for r in eligible_reviews) if score is not None]
    if not scores:
        return None

    if race_json is not None and (race_json.get("candidates") or []) and not _has_any_issue_stance(race_json):
        return None

    avg = round(sum(scores) / len(scores))
    avg = max(0, min(100, avg))
    flags = _distinct_flags(reviews)
    error_flags = [flag for flag in flags if flag.get("severity") == "error"]
    warning_flags = [flag for flag in flags if flag.get("severity") == "warning"]

    # An error means something is demonstrably wrong — a placeholder candidate
    # name, an issue stance the pipeline was asked to research and did not. Those
    # still pin the grade below the pass mark however well the race scored.
    if error_flags:
        avg = min(avg, PASSING_SCORE - 1)

    # Reviewers already account for their concerns in the numeric score. Apply a
    # bounded advisory penalty so warnings can distinguish A from B without
    # double-counting them into a publication veto. A raw average below the pass
    # mark still fails, and errors above have already capped the score below it.
    requested_warning_penalty = WARNING_SCORE_PENALTY * len(warning_flags)
    if error_flags or avg < PASSING_SCORE:
        warning_penalty = requested_warning_penalty
    else:
        warning_penalty = min(requested_warning_penalty, avg - PASSING_SCORE)
    avg = max(0, avg - warning_penalty)

    # Loaded wording in the site's voice is a neutrality defect, not a
    # quibble: it holds the grade at B however well the race otherwise scored.
    neutrality_warnings = [flag for flag in warning_flags if is_neutrality_flag(flag)]
    if neutrality_warnings:
        avg = min(avg, NEUTRALITY_SCORE_CAP)

    if avg >= 90:
        grade = "A"
    elif avg >= 80:
        grade = "B"
    elif avg >= 70:
        grade = "C"
    elif avg >= 60:
        grade = "D"
    else:
        grade = "F"

    quorum_met = len(scores) >= max(1, min_reviews)
    score_passed = avg >= PASSING_SCORE
    # Stale reviews judged a roster the race has since replaced. They still
    # carry their score (nothing better exists until review re-runs), but the
    # summary and counts must not present them as a check of today's roster:
    # 36 races showed "Validated by 3/3 reviewers" with every review stale.
    current_reviews = [r for r in eligible_reviews if not r.get("stale")]
    stale_count = len(eligible_reviews) - len(current_reviews)
    # A pass is a statement about the roster on the page. When no review has
    # judged that roster, the stale reviews' score is reported but cannot pass:
    # their error flags were skipped as stale, so a passing grade here would be
    # a check nobody performed. Re-running review restores a pass.
    passed = score_passed and quorum_met and bool(current_reviews)
    counted_reviews = current_reviews or eligible_reviews
    verdicts = [r.get("verdict", "") for r in counted_reviews]
    approved_count = sum(1 for v in verdicts if v == "approved")
    total = len(counted_reviews)

    deduction = f"after a {warning_penalty}-point advisory deduction for {len(warning_flags)} warning flag(s)"
    if error_flags:
        summary = (
            f"Below quality threshold - {approved_count}/{total} reviewers approved, but {len(error_flags)} "
            f"error-severity flag(s) block publication (scored {avg}/100)."
        )
    elif score_passed and warning_flags:
        summary = f"Validated by {approved_count}/{total} reviewers at {avg}/100 {deduction}."
    elif score_passed:
        summary = f"Validated by {approved_count}/{total} reviewers with an average score of {avg}/100."
    elif warning_flags:
        summary = f"Below quality threshold - {approved_count}/{total} reviewers approved, {avg}/100 {deduction}."
    else:
        summary = f"Below quality threshold - {approved_count}/{total} reviewers approved, average score {avg}/100."

    if not quorum_met:
        summary = (
            f"Not validated: only {len(scores)} reviewer score(s) were usable, below the quorum of {min_reviews}. Scored: "
            f"{summary}"
        )
    if neutrality_warnings:
        summary = f"{summary} Held below A: {len(neutrality_warnings)} field(s) use loaded wording in the site's own voice."
    if eligible_reviews and not current_reviews:
        summary = (
            f"Reviews are out of date: all {stale_count} reviewer(s) judged an earlier candidate list, and the current "
            f"roster has not been re-reviewed. Earlier result: {summary}"
        )
    elif stale_count:
        summary = f"{summary} {stale_count} older review(s) judged an earlier candidate list and are not counted."

    return {
        "grade": grade,
        "score": avg,
        "passed": passed,
        "summary": summary,
        "current_review_count": len(current_reviews),
        "stale_review_count": stale_count,
    }
