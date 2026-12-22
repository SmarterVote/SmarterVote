"""OpenRouter client, request retries, the tool-calling agent loop, and candidate normalisation."""

import asyncio
import datetime
import email.utils
import json
import logging
import os
import random
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .ballotpedia import lookup_candidate_data as _ballotpedia_lookup
from .ballotpedia import lookup_election_page as _ballotpedia_election_lookup
from .ballotpedia import state_name_for_race
from .context import UNTRUSTED_CONTENT_NOTICE, AgentContext, AgentContextBudget
from .cost import (
    accumulate,
    enforce_total_token_hard_limit,
    record_context_metrics,
    record_retry_metric,
    record_token_budget_nudge,
    set_current_phase,
    total_token_budget_reached,
)
from .errors import PermanentProviderError, ProviderError, RetryableProviderError
from .model_registry import MODEL_CATALOG, accepts_forced_tool_choice, escalation_for, normalize_model_id, provider_routing_for
from .roster_adjudicator import VerdictsNeeded, resolve_verdicts
from .run_budget import RunBudget
from .source_types import normalize_source_type
from .spend_guard import active_spend_guard
from .tools import (
    BALLOTPEDIA_ELECTION_TOOL,
    BALLOTPEDIA_TOOL,
    FETCH_TOOL,
    FINISH_NO_CHANGES_TOOL,
    IMAGE_SEARCH_TOOL,
    SEARCH_TOOL,
)
from .utils import _extract_json, iso_timestamp_or_now, make_logger
from .web_tools import (
    SEARCH_TOOL_TIMEOUT_SECONDS,
    _fetch_page,
    _page_fetch_log_hint,
    _serper_image_search,
    _serper_search,
    search_timeout_unavailable,
)

logger = logging.getLogger("pipeline")


#: Re-issues of a call that came back with finish_reason "error" and no content.
PROVIDER_ERROR_RETRIES = 2
MAX_JSON_ATTEMPTS = 3

_SEARCH_TOOLS = [SEARCH_TOOL, FETCH_TOOL, BALLOTPEDIA_TOOL, BALLOTPEDIA_ELECTION_TOOL, IMAGE_SEARCH_TOOL]


def _tool_result_is_error(result: Any) -> bool:
    return isinstance(result, str) and result.lstrip().casefold().startswith(("error:", "blocked", "failed"))


def _parse_tool_arguments(raw: Any) -> Dict[str, Any]:
    """Decode tool-call arguments. Raises ValueError for the truncated payloads models send at ``max_tokens``."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str):
        raise ValueError(f"expected a JSON object, got {type(raw).__name__}")
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"expected a JSON object, got {type(parsed).__name__}")
    return parsed


def _provider_usage_cost(usage: Any) -> Optional[float]:
    """Read OpenRouter's billed cost from SDK-known or extra usage fields."""
    if usage is None:
        return None
    value = getattr(usage, "cost", None)
    if value is None:
        extra = getattr(usage, "model_extra", None)
        if isinstance(extra, dict):
            value = extra.get("cost")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _accumulate_usage(resp: Any, model: str) -> None:
    usage = getattr(resp, "usage", None)
    if usage:
        accumulate(
            usage.prompt_tokens or 0,
            usage.completion_tokens or 0,
            model,
            cost_usd=_provider_usage_cost(usage),
        )


# ---------------------------------------------------------------------------
# OpenRouter client singleton
# ---------------------------------------------------------------------------

#: Client for callers with no running event loop (the pool binds lazily on first use).
_openrouter_client: Any = None
#: One client per event loop, because httpx pools cannot cross loops. Keyed weakly by the loop object, not
#: ``id(loop)``, which is reused after collection.
_openrouter_clients_by_loop: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = weakref.WeakKeyDictionary()
#: Strong references to in-flight ``close()`` tasks so they are not collected mid-run.
_openrouter_close_tasks: "set[asyncio.Task]" = set()
_DEFAULT_LLM_REQUEST_TIMEOUT_SECONDS = 240.0
_DEFAULT_LLM_RATE_LIMIT_MAX_RETRIES = 3
_DEFAULT_LLM_RATE_LIMIT_MAX_WAIT_SECONDS = 60


def _new_openrouter_client(api_key: str) -> Any:
    from openai import AsyncOpenAI

    return AsyncOpenAI(
        api_key=api_key,
        base_url="https://openrouter.ai/api/v1",
        max_retries=0,
        timeout=300,
        default_headers={
            "HTTP-Referer": os.getenv("OPENROUTER_HTTP_REFERER", "https://smarter.vote"),
            "X-Title": os.getenv("OPENROUTER_APP_TITLE", "SmarterVote"),
        },
    )


def _close_openrouter_client_soon(loop: asyncio.AbstractEventLoop, client: Any) -> None:
    """Close a replaced client on *loop* (its own, still-running loop) without awaiting."""
    try:
        if client.is_closed():
            return
        task = loop.create_task(client.close())
    except Exception:  # noqa: BLE001 - best effort; dropping the reference still frees it
        return
    _openrouter_close_tasks.add(task)
    task.add_done_callback(_openrouter_close_tasks.discard)


def _get_openrouter_client() -> Any:
    """Return (and lazily create) the OpenRouter AsyncOpenAI client for the running loop."""
    global _openrouter_client

    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is None:
        if _openrouter_client is None or getattr(_openrouter_client, "api_key", None) != api_key:
            _openrouter_client = _new_openrouter_client(api_key)
        return _openrouter_client

    # Closing a client needs its loop, so clients of closed loops are only dropped.
    for stale_loop in [lp for lp in list(_openrouter_clients_by_loop.keys()) if lp.is_closed()]:
        _openrouter_clients_by_loop.pop(stale_loop, None)

    client = _openrouter_clients_by_loop.get(loop)
    if client is not None and getattr(client, "api_key", None) == api_key and not client.is_closed():
        return client
    if client is not None:
        # Replaced on the same live loop (e.g. API key rotated): close it there.
        _close_openrouter_client_soon(loop, client)
    client = _new_openrouter_client(api_key)
    _openrouter_clients_by_loop[loop] = client
    return client


def _model_supports_temperature(model: str) -> bool:
    """Whether the model accepts a ``temperature`` parameter.

    OpenAI reasoning models (o1/o3/o4) and nano models reject it.
    """
    bare = str(model or "").rsplit("/", 1)[-1].lower()
    return not (bare.startswith(("o1", "o3", "o4")) or "nano" in bare)


def _openrouter_request_timeout_seconds() -> float:
    raw = os.getenv("OPENROUTER_REQUEST_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return _DEFAULT_LLM_REQUEST_TIMEOUT_SECONDS
    try:
        timeout = float(raw)
    except ValueError:
        logger.warning("Invalid LLM request timeout=%r; using default", raw)
        return _DEFAULT_LLM_REQUEST_TIMEOUT_SECONDS
    return max(30.0, timeout)


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("Invalid %s=%r; using default %s", name, raw, default)
        return default


async def _create_chat_completion(
    client: Any,
    kwargs: Dict[str, Any],
    *,
    run_budget: RunBudget | None = None,
):
    """Send one request under an outer timeout, because the SDK's own has let awaits stall."""
    timeout = _openrouter_request_timeout_seconds()
    if run_budget:
        timeout = run_budget.bounded_timeout(timeout, minimum_seconds=5.0, operation="OpenRouter request")
    guard = active_spend_guard()
    if guard is None:
        return await asyncio.wait_for(client.chat.completions.create(**kwargs), timeout=timeout)
    # Dollar-capped runs reserve each attempt's worst-case price before it is sent.
    return await guard.chat(kwargs, lambda capped: asyncio.wait_for(client.chat.completions.create(**capped), timeout=timeout))


async def _await_with_run_budget(
    awaitable: Any,
    *,
    run_budget: RunBudget | None,
    requested_timeout: float,
    operation: str,
    timeout_result: Any,
    timeout_exception: Callable[[float], BaseException] | None = None,
) -> Any:
    """Await a tool request and turn isolated tool timeouts into model-visible failures.

    With *timeout_exception*, a timeout at the full requested ceiling raises what it builds, so a hung search provider
    fails the phase. A timeout the run budget shortened still returns *timeout_result*: there the run, not the tool,
    is out of time.
    """
    timeout = requested_timeout
    if run_budget:
        timeout = run_budget.bounded_timeout(requested_timeout, minimum_seconds=2.0, operation=operation)
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout)
    except asyncio.TimeoutError:
        record_retry_metric("deadline_exits")
        if timeout_exception is not None and timeout >= requested_timeout:
            logger.error("%s timed out after %.1fs; treating it as a provider failure", operation, timeout)
            raise timeout_exception(timeout) from None
        logger.warning("%s timed out after %.1fs; continuing the agent loop", operation, timeout)
        return timeout_result


# ---------------------------------------------------------------------------
# Chat-completions wrapper with retry
# ---------------------------------------------------------------------------


def _parse_retry_after(value: Any) -> float:
    """Parse a Retry-After header (seconds or an HTTP date) into non-negative seconds; 0.0 when unusable."""
    if value is None:
        return 0.0
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return 0.0
        if when is None:
            return 0.0
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        seconds = (when - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        return 0.0
    return max(0.0, seconds)


def _provider_failure(exc: Exception, model: str) -> ProviderError:
    """Classify an SDK error as retryable or permanent."""
    status = getattr(exc, "status_code", None)
    if status is None:
        return RetryableProviderError("OpenRouter connection failed", provider="openrouter", code="connection_failed")
    if status == 429:
        return RetryableProviderError("OpenRouter rate limited the request", provider="openrouter", code="rate_limited")
    # A 404 also means "no eligible endpoint right now", which is what it means for a model we know exists.
    if status >= 500 or (status == 404 and model in MODEL_CATALOG):
        return RetryableProviderError(f"OpenRouter HTTP {status}", provider="openrouter", code="provider_unavailable")
    if status == 400:
        return PermanentProviderError("OpenRouter rejected the request", provider="openrouter", code="bad_request")
    if status in (401, 402, 403):
        return PermanentProviderError(
            f"OpenRouter returned HTTP {status} (auth/quota failure)", provider="openrouter", code="auth_failure"
        )
    return PermanentProviderError(f"OpenRouter returned HTTP {status}", provider="openrouter", code="request_rejected")


def _retry_delay(exc: Exception, attempt: int, waited: float) -> float:
    """Seconds to back off before the next attempt; 0 or less once the wait budget is spent.

    Rate limits start at 30 s and share 90 s, honouring Retry-After; other failures start at 2 s and share 60 s.
    """
    if getattr(exc, "status_code", None) != 429:
        return min(60.0 - waited, 2 ** (attempt + 1) * random.uniform(0.8, 1.2))
    max_wait = _env_int("OPENROUTER_RATE_LIMIT_MAX_WAIT_SECONDS", _DEFAULT_LLM_RATE_LIMIT_MAX_WAIT_SECONDS, minimum=1)
    limit = min(max_wait, max(0.0, 90.0 - waited))
    retry_after = _parse_retry_after(exc.response.headers.get("retry-after"))
    return min(min(max(retry_after, 30 * 2**attempt), limit) * random.uniform(0.8, 1.2), limit)


def _is_policy_violation(exc: Exception) -> bool:
    text = str(exc).lower()
    return getattr(exc, "status_code", None) == 400 and ("policy" in text or "invalid_prompt" in text)


async def _call_openrouter(
    messages: List[Dict[str, Any]],
    *,
    model: str,
    tools: List[Dict[str, Any]] | None = None,
    tool_choice: Any = None,
    max_retries: int = 3,
    max_tokens: int = 16384,
    run_budget: RunBudget | None = None,
    temperature: float | None = None,
    reasoning_effort: str | None = None,
):
    """Call OpenRouter's Chat Completions API, making up to *max_retries* attempts, and return the ``ChatCompletion``.

    A content-policy 400 is retried once with only the opening messages and the last user turn. *temperature* overrides
    the default for callers that need reproducibility; models that reject the parameter never get it. *reasoning_effort*
    bounds hidden reasoning, which is billed and counts against *max_tokens*; None leaves the provider's default.
    """
    from openai import APIConnectionError, APIStatusError

    enforce_total_token_hard_limit()
    client = _get_openrouter_client()
    model = normalize_model_id(model) or model

    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if _model_supports_temperature(model):
        kwargs["temperature"] = 0.2 if temperature is None else temperature
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice or "auto"
    provider_routing = provider_routing_for(model)
    extra_body: Dict[str, Any] = {}
    if provider_routing:
        extra_body["provider"] = provider_routing
    if reasoning_effort:
        extra_body["reasoning"] = {"effort": reasoning_effort}
    if extra_body:
        kwargs["extra_body"] = extra_body

    waited = {"rate_limits": 0.0, "provider_failures": 0.0}
    simplified = False
    attempt = 0
    while True:
        if run_budget:
            run_budget.require_call_time(5.0, operation="OpenRouter request")
        try:
            resp = await _create_chat_completion(client, kwargs, run_budget=run_budget)
            _accumulate_usage(resp, model)
            return resp
        except (APIStatusError, APIConnectionError, asyncio.TimeoutError) as exc:
            if _is_policy_violation(exc) and not simplified:
                last = messages[-1:] if len(messages) > 2 and messages[-1].get("role") == "user" else []
                shorter = messages[:2] + last
                if len(shorter) < len(messages):
                    logger.warning("OpenRouter policy violation (400) for %s; retrying a shorter prompt: %s", model, exc)
                    kwargs["messages"] = shorter
                    simplified = True
                    continue

            failure = _provider_failure(exc, model)
            if simplified and failure.code == "bad_request":
                failure = PermanentProviderError(
                    "OpenRouter rejected the simplified prompt due to content policy",
                    provider="openrouter",
                    code="policy_violation",
                )
            metric = "rate_limits" if failure.code == "rate_limited" else "provider_failures"
            attempts = max_retries
            if metric == "rate_limits":
                retries = _env_int("OPENROUTER_RATE_LIMIT_MAX_RETRIES", _DEFAULT_LLM_RATE_LIMIT_MAX_RETRIES)
                attempts = min(max_retries, retries + 1)
            delay = _retry_delay(exc, attempt, waited[metric]) if failure.retryable and attempt < attempts - 1 else 0.0
            if delay <= 0:
                logger.error("OpenRouter call to %s failed (%s): %s", model, failure.code, exc)
                raise failure from exc
            if run_budget:
                delay = run_budget.bounded_sleep(delay, operation="OpenRouter retry")
            waited[metric] += delay
            record_retry_metric(metric)
            attempt += 1
            logger.warning(
                "OpenRouter %s for %s; retrying in %.1fs (attempt %d/%d)", failure.code, model, delay, attempt, attempts
            )
            await asyncio.sleep(delay)


# ---------------------------------------------------------------------------
# Candidate data normalisation
# ---------------------------------------------------------------------------


def _normalize_source(source: Any, now_iso: str) -> None:
    """Apply required defaults to a single source object in-place."""
    if isinstance(source, dict):
        # setdefault is not enough: it leaves a present-but-invalid value alone,
        # including an explicit null and the literal word "content".
        source["last_accessed"] = iso_timestamp_or_now(source.get("last_accessed"), now_iso)
        source["type"] = normalize_source_type(source.get("type"), url=str(source.get("url") or ""))


def _normalize_candidate(candidate: Dict[str, Any], now_iso: str) -> None:
    """Apply output defaults and source normalisation to a candidate."""
    candidate.setdefault("image_url", None)
    candidate.setdefault("career_history", [])
    candidate.setdefault("education", [])
    candidate.setdefault("donor_summary", None)
    candidate.setdefault("donor_sources", [])
    candidate.setdefault("voting_sources", [])
    candidate.setdefault("links", [])

    if candidate.get("image_url") == "":
        candidate["image_url"] = None

    for src in candidate.get("summary_sources", []):
        _normalize_source(src, now_iso)

    for issue_data in candidate.get("issues", {}).values():
        if isinstance(issue_data, dict):
            for src in issue_data.get("sources", []):
                _normalize_source(src, now_iso)

    for entry in candidate.get("career_history", []):
        if isinstance(entry, dict):
            _normalize_source(entry.get("source"), now_iso)

    for entry in candidate.get("education", []):
        if isinstance(entry, dict):
            _normalize_source(entry.get("source"), now_iso)

    for src in candidate.get("donor_sources", []):
        _normalize_source(src, now_iso)

    for src in candidate.get("voting_sources", []):
        _normalize_source(src, now_iso)


# ---------------------------------------------------------------------------
# Result helpers
# ---------------------------------------------------------------------------


def _calls_tool(message: Any, name: Optional[str]) -> bool:
    """Whether an assistant *message* includes a call to the function *name*."""
    return any(getattr(getattr(call, "function", None), "name", None) == name for call in message.tool_calls or [])


def _unforced_final_tool_message(name: Optional[str], *, firm: bool) -> Dict[str, str]:
    """The instruction that stands in for a forced ``tool_choice`` on a model that rejects one."""
    if firm:
        content = (
            f"You did not call {name}. Call the {name} function now. Your reply must be exactly one {name} "
            "function call and nothing else: no text, no other tool."
        )
    else:
        content = f"You must call the {name} function now, in this reply. Respond with that function call only, not text."
    return {"role": "user", "content": content}


def _ensure_dict(result: Any, phase_name: str, log: Any) -> Dict[str, Any]:
    """Unwrap a single-element list or raise if the result is not a dict."""
    if isinstance(result, dict):
        return result
    if isinstance(result, list):
        dicts = [item for item in result if isinstance(item, dict)]
        if len(dicts) == 1:
            log("warning", f"  [{phase_name}] returned a list — unwrapping single dict")
            return dicts[0]
        if dicts:
            log("warning", f"  [{phase_name}] returned a list of {len(dicts)} dicts — merging")
            merged: Dict[str, Any] = {}
            for d in dicts:
                merged.update(d)
            return merged
    raise ValueError(f"[{phase_name}] expected dict, got {type(result).__name__}")


# ---------------------------------------------------------------------------
# Built-in tools
# ---------------------------------------------------------------------------


def _new_tool_trace() -> Dict[str, Any]:
    return {
        "search_calls": 0,
        "web_search_calls": 0,
        "page_fetches": 0,
        "editing_calls": 0,
        "token_budget_reached": False,
        "max_iterations_reached": False,
        "required_final_tool_succeeded": False,
        "repeated_blocked_tool_abort": False,
        "no_change_confirmed": False,
        "no_change_reason": None,
        "no_change_evidence_url": None,
    }


@dataclass
class _LoopState:
    """What one agent loop has read and done so far, shared with the functions that run its tools."""

    context: AgentContext
    log: Callable[[str, str], None]
    phase_name: str
    race_id: Optional[str]
    contest_label: Optional[str]
    run_budget: RunBudget | None
    handlers: Dict[str, Any]
    required_final_tool: Optional[str]
    trace: Dict[str, Any] = field(default_factory=_new_tool_trace)
    researched_urls: set[str] = field(default_factory=set)
    fetched_urls: set[str] = field(default_factory=set)
    consecutive_tool_errors: int = 0
    #: Set once blocked edits have moved the loop to a stronger model.
    escalated: bool = False
    final_tool_blocked: bool = False
    blocked_counts: Dict[tuple[str, str], int] = field(default_factory=dict)


async def _run_web_search(state: _LoopState, args: Dict[str, Any]) -> str:
    state.trace["search_calls"] += 1
    state.trace["web_search_calls"] += 1
    query = args.get("query", "")
    state.log("info", f"    🔍 {query}")
    results = await _await_with_run_budget(
        _serper_search(query, race_id=state.race_id, run_budget=state.run_budget),
        run_budget=state.run_budget,
        requested_timeout=SEARCH_TOOL_TIMEOUT_SECONDS,
        operation="Searlo search",
        timeout_result=[],
        timeout_exception=search_timeout_unavailable,
    )
    state.log("debug", f"    🔍 got {len(results)} results")
    urls = (str(item.get("url") or item.get("link") or "").strip() for item in results if isinstance(item, dict))
    state.researched_urls.update(url for url in urls if url)
    return state.context.prepare_tool_result("web_search", results)


async def _run_image_search(state: _LoopState, args: Dict[str, Any]) -> str:
    state.trace["search_calls"] += 1
    query = args.get("query", "")
    state.log("info", f"    🖼️ {query}")
    results = await _await_with_run_budget(
        _serper_image_search(query, race_id=state.race_id, run_budget=state.run_budget),
        run_budget=state.run_budget,
        requested_timeout=SEARCH_TOOL_TIMEOUT_SECONDS,
        operation="Searlo image search",
        timeout_result=[],
        timeout_exception=search_timeout_unavailable,
    )
    state.log("debug", f"    🖼️ got {len(results)} results")
    return state.context.prepare_tool_result("web_image_search", results)


async def _run_fetch_page(state: _LoopState, args: Dict[str, Any]) -> str:
    state.trace["page_fetches"] += 1
    url = args.get("url", "")
    state.log("info", f"    📄 fetching {url[:80]}")
    page_text = await _await_with_run_budget(
        _fetch_page(url),
        run_budget=state.run_budget,
        requested_timeout=30.0,
        operation="page fetch",
        timeout_result="[Page fetch timed out; use another source.]",
    )
    state.log("debug", f"    📄 got {len(page_text)} chars")
    # Short or bracketed text is a failure notice, which must not count as having read the page.
    if len(page_text) >= 100 and not page_text.lstrip().startswith("["):
        state.fetched_urls.add(url)
        state.researched_urls.add(url)
    fetch_hint = _page_fetch_log_hint(url, page_text)
    if fetch_hint:
        state.log("warning", f"    📄 {fetch_hint}")
    return state.context.prepare_tool_result("fetch_page", page_text, source_url=url)


async def _run_ballotpedia_lookup(state: _LoopState, args: Dict[str, Any]) -> str:
    state.trace["search_calls"] += 1
    candidate_name = args.get("candidate_name", "")
    state.log("info", f"    📋 Ballotpedia lookup: {candidate_name}")
    data = await _await_with_run_budget(
        _ballotpedia_lookup(candidate_name, state=state_name_for_race(state.race_id)),
        run_budget=state.run_budget,
        requested_timeout=20.0,
        operation="Ballotpedia candidate lookup",
        timeout_result={"found": False, "error": "Candidate lookup timed out."},
    )
    state.log("debug", f"    📋 found={data.get('found')}")
    return state.context.prepare_tool_result("ballotpedia_lookup", data)


async def _run_ballotpedia_election_lookup(state: _LoopState, args: Dict[str, Any]) -> str:
    state.trace["search_calls"] += 1
    election_race_id = args.get("race_id", state.race_id or "")
    state.log("info", f"    🗳️  Ballotpedia election lookup: {election_race_id}")
    data = await _await_with_run_budget(
        _ballotpedia_election_lookup(election_race_id),
        run_budget=state.run_budget,
        requested_timeout=20.0,
        operation="Ballotpedia election lookup",
        timeout_result={"found": False, "candidates": [], "error": "Election lookup timed out."},
    )
    n_found = len(data.get("candidates", []))
    state.log("debug", f"    🗳️  found={data.get('found')} candidates={n_found}")
    # The lookup fetched this exact page, so it counts as read. Its names still face every roster check.
    election_url = str(data.get("page_url") or "").strip()
    if data.get("found") is True and n_found > 0 and election_url.startswith(("http://", "https://")):
        state.fetched_urls.add(election_url)
        state.researched_urls.add(election_url)
    return state.context.prepare_tool_result("ballotpedia_election_lookup", data)


_BUILTIN_TOOLS: Dict[str, Callable[[_LoopState, Dict[str, Any]], Awaitable[str]]] = {
    "web_search": _run_web_search,
    "web_image_search": _run_image_search,
    "fetch_page": _run_fetch_page,
    "ballotpedia_lookup": _run_ballotpedia_lookup,
    "ballotpedia_election_lookup": _run_ballotpedia_election_lookup,
}


def _no_change_problem(state: _LoopState, args: Dict[str, Any], *, editing_in_batch: bool) -> Optional[str]:
    """Accept a ``finish_no_changes`` call by recording it in the trace, or return why it is refused."""
    reason = str(args.get("reason") or "").strip()
    evidence_url = str(args.get("evidence_url") or "").strip()
    if state.trace["search_calls"] != 1 or state.trace["web_search_calls"] != 1:
        return (
            "Error: the no-change shortcut requires exactly one current web_search and no other "
            "search calls; continue the normal phase."
        )
    if state.trace["editing_calls"] or editing_in_batch:
        return "Error: edits already occurred; finish the normal phase instead."
    if not reason:
        return "Error: explain why the current evidence supports no material change."
    if evidence_url.rstrip("/").casefold() not in {url.rstrip("/").casefold() for url in state.researched_urls}:
        return "Error: evidence_url must come from this phase's current search results."
    state.trace.update(no_change_confirmed=True, no_change_reason=reason, no_change_evidence_url=evidence_url)
    state.log("info", f"  [{state.phase_name}] fast no-change exit: {reason}")
    return None


async def _call_handler(state: _LoopState, name: str, args: Dict[str, Any]) -> Any:
    """Run one phase tool, paying for the verdicts a roster tool asks for once its free checks have passed."""
    try:
        return state.handlers[name](args)
    except VerdictsNeeded as needed:
        args["_adjudications"] = await resolve_verdicts(
            needed, contest=state.contest_label or state.race_id or "", run_budget=state.run_budget
        )
        return state.handlers[name](args)


async def _run_phase_tool(state: _LoopState, name: str, args: Dict[str, Any]) -> str:
    if name != "read_profile":
        state.trace["editing_calls"] += 1
    state.log("info", f"    🔧 {name}({', '.join(f'{k}={v!r}' for k, v in args.items())})")
    args["_research_trace"] = {
        "researched_urls": sorted(state.researched_urls),
        "fetched_urls": sorted(state.fetched_urls),
    }
    args["_can_adjudicate"] = True
    # Only the adjudicator may supply verdicts, never the model's own arguments.
    args.pop("_adjudications", None)
    try:
        if name == "read_profile" and state.context.budget.narrow_phase and args.get("section", "full") == "full":
            result = (
                "Full-profile reads are not available in this narrow phase. "
                "Read section='candidate' with candidate_name, or section='issues'."
            )
        else:
            result = await _call_handler(state, name, args)
    except Exception as exc:
        state.log("warning", f"    🔧 {name} → {exc}")
        return state.context.prepare_tool_result(name, f"Error: {exc}")

    is_final_tool = name == state.required_final_tool
    if not _tool_result_is_error(result):
        state.consecutive_tool_errors = 0
        if is_final_tool:
            state.trace["required_final_tool_succeeded"] = True
        state.log("info", f"    🔧 {name} → OK")
        return state.context.prepare_tool_result(name, result)

    state.consecutive_tool_errors += 1
    detail = " ".join(str(result).split())[:1200]
    key = (name, detail.casefold())
    state.blocked_counts[key] = state.blocked_counts.get(key, 0) + 1
    state.log("warning", f"    🔧 {name} → BLOCKED: {detail}")
    if is_final_tool:
        state.final_tool_blocked = True
        if state.escalated and state.blocked_counts[key] >= 3:
            state.trace["repeated_blocked_tool_abort"] = True
            raise RuntimeError(
                f"[{state.phase_name}] aborting after {state.blocked_counts[key]} identical "
                f"blocked {name} calls following model escalation: {detail}"
            )
    return state.context.prepare_tool_result(name, result)


# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------


async def _request_reply(
    state: _LoopState,
    messages: List[Dict[str, Any]],
    *,
    model: str,
    tools: List[Dict[str, Any]] | None,
    tool_choice: Any,
    max_retries: int,
) -> tuple[Any, str, Any]:
    """Request one turn and return ``(message, finish_reason, usage)``.

    OpenRouter reports an upstream failure as HTTP 200 with finish_reason "error" and no content. Re-request those here,
    so a turn the provider never produced does not use up one of the loop's iterations.
    """
    for retry in range(PROVIDER_ERROR_RETRIES + 1):
        prepared = state.context.prepare_messages(messages, tools=tools)
        record_context_metrics(
            estimated_input_tokens=prepared.estimated_input_tokens,
            context_window_tokens=state.context.budget.context_window_tokens,
            deduplicated_results=prepared.deduplicated_results,
            compacted_results=prepared.compacted_results,
            truncated_results=prepared.truncated_results,
            dropped_tool_turns=prepared.dropped_tool_turns,
        )
        result = await _call_openrouter(
            prepared.messages,
            model=model,
            tools=tools,
            tool_choice=tool_choice,
            max_retries=max_retries,
            max_tokens=state.context.budget.max_output_tokens,
            run_budget=state.run_budget,
        )
        if not result or not getattr(result, "choices", None):
            raise RuntimeError(f"[{state.phase_name}] OpenRouter returned an empty or invalid response: {result}")
        choice = result.choices[0]
        message = choice.message
        if choice.finish_reason != "error" or message.tool_calls or str(message.content or "").strip():
            break
        if retry < PROVIDER_ERROR_RETRIES:
            state.log(
                "warning",
                f"  [{state.phase_name}] provider returned finish=error with no content; "
                f"retrying without spending an iteration ({retry + 1}/{PROVIDER_ERROR_RETRIES})",
            )
    return message, choice.finish_reason or "?", result.usage


async def _request_final_tool_by_instruction(
    state: _LoopState, messages: List[Dict[str, Any]], *, model: str, **request: Any
) -> tuple[Any, str, Any]:
    """Ask for the final tool in words, once more firmly if ignored, for a model that rejects a forced tool_choice."""
    name = state.required_final_tool
    state.log("info", f"  [{state.phase_name}] {model} rejects a forced tool_choice; requesting {name} by instruction")
    for firm in (False, True):
        messages.append(_unforced_final_tool_message(name, firm=firm))
        reply = await _request_reply(state, messages, model=model, tool_choice=None, **request)
        if _calls_tool(reply[0], name):
            break
        state.log("warning", f"  [{state.phase_name}] {model} did not call {name} under tool_choice=auto")
    return reply


async def _agent_loop(
    system: str,
    user: str,
    *,
    model: str,
    on_log: Any | None = None,
    race_id: Optional[str] = None,
    contest_label: Optional[str] = None,
    max_iterations: int = 15,
    phase_name: str = "",
    max_tokens: int = 16384,
    extra_tools: List[Dict[str, Any]] | None = None,
    extra_tool_handlers: Dict[str, Any] | None = None,
    tools_mode: bool = False,
    run_budget: RunBudget | None = None,
    max_request_retries: int = 3,
    allow_search_tools: bool = True,
    return_tool_trace: bool = False,
    required_final_tool_name: str | None = None,
    required_final_instruction: str = "",
    escalate_on_tool_errors: bool = False,
    allow_no_change_after_search: bool = False,
) -> Dict[str, Any]:
    """Run a single agent loop.

    In normal (json) mode: search → answer → parse JSON.
    In tools_mode: the LLM uses editing tools to mutate state directly;
    the loop exits when the LLM stops making tool calls.  Returns ``{}``.

    ``escalate_on_tool_errors`` climbs to a stronger model after repeated blocked edits. The target always comes from
    the catalog, keyed on *model*, so a caller cannot name one that is weaker.
    """
    log = make_logger(on_log)
    set_current_phase(phase_name)

    def tell_model(content: str) -> None:
        messages.append({"role": "user", "content": content})

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": f"{system}\n\n{UNTRUSTED_CONTENT_NOTICE}"},
        {"role": "user", "content": user},
    ]
    context_budget = AgentContextBudget.for_model(
        model,
        phase_name=phase_name,
        max_iterations=max_iterations,
        max_output_tokens=max_tokens,
    )
    phase_tools = extra_tools or []
    state = _LoopState(
        context=AgentContext(context_budget),
        log=log,
        phase_name=phase_name,
        race_id=race_id,
        contest_label=contest_label,
        run_budget=run_budget,
        handlers=extra_tool_handlers or {},
        required_final_tool=required_final_tool_name,
    )
    trace = state.trace
    stronger_model = escalation_for(model)
    nudge_at = max(int(max_iterations / 1.5), 3)
    failed_answers = 0
    json_invalid = False

    for iteration in range(max_iterations):
        out_of_tokens = total_token_budget_reached()
        if out_of_tokens and not trace["token_budget_reached"]:
            trace["token_budget_reached"] = True
            tell_model(
                "The logical run token ceiling has been reached. Do not perform more web research. "
                "Finalize now from the evidence already collected; do not invent missing facts."
            )
            record_token_budget_nudge()
            log("warning", f"  [{phase_name}] token ceiling reached; forcing finalization without search tools")

        active_model = stronger_model if stronger_model and (state.escalated or json_invalid) else model

        # The last two turns are kept for applying findings and then calling the required tool. A blocked final call
        # gets one turn with every phase tool to repair what blocked it.
        prepare_final_tool = bool(required_final_tool_name and not out_of_tokens and iteration == max_iterations - 2)
        repair_final_tool, state.final_tool_blocked = state.final_tool_blocked, False
        force_final_tool = bool(
            required_final_tool_name and not repair_final_tool and (out_of_tokens or iteration == max_iterations - 1)
        )
        if prepare_final_tool:
            tell_model(
                "Research is complete. Do not search or fetch again. Use the editing tools now to apply all "
                "supported findings from the accumulated evidence. Fix every validation error already "
                "reported, then leave the next turn for final validation."
            )
        if force_final_tool:
            tell_model(
                required_final_instruction
                or f"Finalize the evidence now by calling {required_final_tool_name}. Do not perform more research."
            )
        elif repair_final_tool:
            tell_model(
                f"Your previous {required_final_tool_name} call was blocked by an evidence guard. "
                "Use the available non-search editing tools to satisfy that exact prerequisite, then retry "
                f"{required_final_tool_name}. Do not repeat the blocked call unchanged."
            )

        log("info", f"  [{phase_name}] iteration {iteration + 1}/{max_iterations} — calling {active_model}...")

        if force_final_tool:
            tools = [tool for tool in phase_tools if tool.get("function", {}).get("name") == required_final_tool_name]
        elif prepare_final_tool:
            tools = phase_tools
        else:
            can_search = allow_search_tools and not out_of_tokens and iteration < nudge_at
            tools = (_SEARCH_TOOLS if can_search else []) + phase_tools
            if allow_no_change_after_search and trace["search_calls"] <= 1 and not trace["editing_calls"]:
                tools = tools + [FINISH_NO_CHANGES_TOOL]

        if iteration == nudge_at and len(messages) > 2:
            if tools_mode:
                tell_model(
                    "You have used several searches. If you found real changes to make, "
                    "use your editing tools to commit them now. "
                    "If the data is already correct and no changes are needed, "
                    "do NOT call any tools — just stop. "
                    "Never invent or fabricate data to satisfy this prompt."
                )
            else:
                tell_model(
                    "You have finished searching. Please now compile your findings "
                    "and return ONLY the final JSON response. No more searches."
                )
            log("info", f"  [{phase_name}] nudging model to finish (iteration {iteration + 1})")

        t_call = time.perf_counter()
        request = {"model": active_model, "tools": tools or None, "max_retries": max_request_retries}
        if force_final_tool and tools and not accepts_forced_tool_choice(active_model):
            reply = await _request_final_tool_by_instruction(state, messages, **request)
        else:
            forced = {"type": "function", "function": {"name": required_final_tool_name}} if force_final_tool else None
            reply = await _request_reply(state, messages, tool_choice=forced, **request)
        message, finish_reason, usage = reply
        log(
            "info",
            f"  [{phase_name}] response in {time.perf_counter() - t_call:.1f}s — "
            f"finish={finish_reason} "
            f"tokens={getattr(usage, 'prompt_tokens', '?')}→{getattr(usage, 'completion_tokens', '?')}",
        )

        if message.tool_calls and tools:
            messages.append(
                {
                    "role": message.role,
                    "content": message.content,
                    "tool_calls": [tc.model_dump() for tc in message.tool_calls],
                }
            )
            editing_in_batch = any(
                call.function.name in state.handlers and call.function.name != "read_profile" for call in message.tool_calls
            )
            for tool_call in message.tool_calls:
                name = tool_call.function.name
                try:
                    args = _parse_tool_arguments(tool_call.function.arguments)
                except ValueError as exc:
                    state.consecutive_tool_errors += 1
                    log("warning", f"    🔧 {name} → malformed arguments: {exc}")
                    content = (
                        f"Error: arguments for '{name}' were not valid JSON ({exc}). "
                        "Reissue the call with complete, valid JSON. If the payload is long, "
                        "split it across several smaller calls."
                    )
                else:
                    if name in _BUILTIN_TOOLS:
                        content = await _BUILTIN_TOOLS[name](state, args)
                    elif name == "finish_no_changes" and allow_no_change_after_search:
                        content = _no_change_problem(state, args, editing_in_batch=editing_in_batch)
                        if content is None:
                            return {"_tool_trace": trace}
                    elif name in state.handlers:
                        content = await _run_phase_tool(state, name, args)
                    else:
                        log("warning", f"    ⚠️ Unknown tool: {name}")
                        content = f"Error: unknown tool '{name}'"
                messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": content})

            if escalate_on_tool_errors and stronger_model and not state.escalated and state.consecutive_tool_errors >= 2:
                state.escalated = True
                tell_model(
                    "Multiple editing calls were blocked by evidence guards. Do not repeat those calls "
                    "with the same sources. Review the blocked results and all research already collected, "
                    "then pivot to higher-priority official evidence. Only retry an edit when the new "
                    "evidence directly satisfies the guard; otherwise leave the roster unchanged."
                )
                log("warning", f"  [{phase_name}] repeated blocked edits; escalating subsequent synthesis to {stronger_model}")
            if trace["required_final_tool_succeeded"]:
                return {"_tool_trace": trace} if return_tool_trace else {}
            continue

        if tools_mode:
            if required_final_tool_name:
                messages.append(message.model_dump())
                tell_model(
                    required_final_instruction
                    or f"You have not completed the task. Call {required_final_tool_name} before stopping."
                )
                log("warning", f"  [{phase_name}] model stopped before {required_final_tool_name}; requiring finalization")
                continue
            log("info", f"  [{phase_name}] tools-mode complete (no more tool calls)")
            return {"_tool_trace": trace} if return_tool_trace else {}

        if finish_reason == "length":
            problem = "response truncated (finish_reason=length)"
            correction = (
                "Your previous response was cut off because it was too long. "
                "Please return a shorter JSON object. Use concise string values "
                "(under 200 characters each), omit optional or redundant fields, "
                "and return ONLY the JSON with no markdown fences or extra text."
            )
        else:
            try:
                parsed = _extract_json(message.content or "")
                log("info", f"  [{phase_name}] JSON parsed OK")
                return parsed
            except ValueError as exc:
                json_invalid = True
                problem = str(exc)
                correction = (
                    f"Your response was not valid JSON. Parse error: {exc}. "
                    "Common causes: using None/True/False instead of null/true/false, "
                    "unescaped quotes or backslashes inside string values, or text "
                    "appended after the closing brace. "
                    "Return ONLY the raw JSON object — no markdown, no explanation, "
                    "no trailing text whatsoever."
                )
        failed_answers += 1
        if failed_answers >= MAX_JSON_ATTEMPTS:
            raise RuntimeError(
                f"[{phase_name}] failed to produce valid JSON after {failed_answers} attempts. Last error: {problem}"
            )
        log("warning", f"  [{phase_name}] bad JSON answer {failed_answers}/{MAX_JSON_ATTEMPTS}: {problem}")
        messages.append(message.model_dump())
        tell_model(correction)

    if tools_mode:
        log("warning", f"  [{phase_name}] tools-mode hit max iterations — returning")
        trace["max_iterations_reached"] = True
        return {"_tool_trace": trace} if return_tool_trace else {}
    raise RuntimeError(f"[{phase_name}] did not produce output within {max_iterations} iterations")
