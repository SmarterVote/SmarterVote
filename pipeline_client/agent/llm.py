"""OpenRouter client, chat-completions wrapper, agent loop, and data normalisation."""

import asyncio
import datetime
import email.utils
import json
import logging
import os
import random
import time
import weakref
from typing import Any, Callable, Dict, List, Optional

from .ballotpedia import lookup_candidate_data as _ballotpedia_lookup
from .ballotpedia import lookup_election_page as _ballotpedia_election_lookup
from .ballotpedia import state_name_for_race
from .context import UNTRUSTED_CONTENT_NOTICE, AgentContext, AgentContextBudget
from .cost import (
    accumulate,
    record_context_metrics,
    record_retry_metric,
    record_token_budget_nudge,
    set_current_phase,
    total_token_budget_reached,
)
from .errors import PermanentProviderError, RetryableProviderError
from .model_registry import MODEL_CATALOG, accepts_forced_tool_choice, escalation_for, normalize_model_id, provider_routing_for
from .roster_adjudicator import collect_roster_adjudications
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


#: How many times to re-issue a call that came back with finish_reason "error"
#: and no content. Two is enough for a transient upstream blip without letting a
#: persistently failing provider stall the loop.
PROVIDER_ERROR_RETRIES = 2


def _tool_result_is_error(result: Any) -> bool:
    return isinstance(result, str) and result.lstrip().casefold().startswith(("error:", "blocked", "failed"))


def _parse_tool_arguments(raw: Any) -> Dict[str, Any]:
    """Decode tool-call arguments, raising ValueError instead of crashing the phase.

    Models truncate long tool payloads against ``max_tokens`` often enough that an
    unguarded ``json.loads`` here has aborted whole phases (a forecast run died on
    ``Expecting ',' delimiter``). Callers turn the ValueError into a tool result the
    model can act on.
    """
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
#: One client per event loop. httpx pools cannot cross loops, so a sync caller that
#: wraps each call in ``asyncio.run`` would otherwise get "Event loop is closed" on
#: every call after the first. Keyed weakly by the loop object (not ``id(loop)``,
#: which is reused after collection), so an entry vanishes with its loop; clients
#: of loops that are closed but still referenced are pruned on the next lookup.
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

    # A closed loop's client cannot be closed (that needs the dead loop), so just
    # drop the reference and let it be garbage collected.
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

    OpenAI reasoning models (o1/o3/o4) and nano models reject it. Model IDs are
    normalized to OpenRouter slugs (``openai/o3-mini``), so the provider prefix is
    stripped before matching — matching the raw slug never fired.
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
    """Wrap SDK requests in an explicit asyncio timeout.

    The OpenAI SDK has its own timeout, but long-running Cloud Run workers have
    previously observed stalled awaits with no retry log. An outer timeout keeps
    pipeline queue items from remaining active indefinitely.
    """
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

    When *timeout_exception* is given, a timeout at the full requested ceiling
    raises the exception it builds instead of returning *timeout_result*. Search
    uses this so a hung provider fails the phase rather than feeding the model an
    empty result list per query. A timeout the run budget shortened still returns
    *timeout_result*: there the run, not the tool, is out of time.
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
    """Parse a Retry-After header into non-negative seconds.

    Accepts integer or fractional delta-seconds and HTTP-dates (RFC 9110).
    Anything unparseable returns 0.0 so the caller falls back to its default
    backoff instead of crashing the retry path with a ValueError.
    """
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
):
    """Call OpenRouter's OpenAI-compatible Chat Completions API with retry.

    429 rate-limit: exponential backoff starting at 30 s, capped at 10 min.
    5xx transient errors: shorter exponential backoff (2, 4, 8 … s).
    400 bad-request errors: raised immediately as RuntimeError (unretryable).
    The Retry-After response header always takes precedence.

    Policy violation errors (400 with "policy" in message) are attempted once
    more with simplified messaging; if still rejected, fail with clear error.

    *temperature* overrides the default for callers that need reproducibility
    rather than the usual light sampling — the roster adjudicator gates
    publication, so it asks for 0. Ignored for models that reject the parameter.

    Returns an ``openai.types.chat.ChatCompletion`` object.
    """
    from openai import APIConnectionError, APIStatusError, APITimeoutError, BadRequestError, RateLimitError

    from .cost import enforce_total_token_hard_limit

    enforce_total_token_hard_limit()
    client = _get_openrouter_client()
    model = normalize_model_id(model) or model

    _supports_temperature = _model_supports_temperature(model)
    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if _supports_temperature:
        kwargs["temperature"] = 0.2 if temperature is None else temperature
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice or "auto"
    provider_routing = provider_routing_for(model)
    if provider_routing:
        kwargs["extra_body"] = {"provider": provider_routing}

    rate_limit_wait = 0.0
    transient_wait = 0.0
    for attempt in range(max_retries):
        try:
            if run_budget:
                run_budget.require_call_time(5.0, operation="OpenRouter request")
            resp = await _create_chat_completion(client, kwargs, run_budget=run_budget)
            _accumulate_usage(resp, model)
            return resp
        except BadRequestError as exc:
            error_str = str(exc)
            is_policy_violation = "policy" in error_str.lower() or "invalid_prompt" in error_str.lower()

            if is_policy_violation and attempt == 0:
                logger.warning(
                    f"OpenRouter policy violation (400) for model={model}: {exc}\n"
                    f"Attempting one retry with simplified prompt..."
                )
                simplified_msgs = [
                    m for i, m in enumerate(messages) if i < 2 or (i == len(messages) - 1 and m.get("role") == "user")
                ]
                if len(simplified_msgs) < len(messages):
                    kwargs["messages"] = simplified_msgs
                    try:
                        resp = await _create_chat_completion(client, kwargs, run_budget=run_budget)
                        _accumulate_usage(resp, model)
                        logger.warning("Simplified prompt accepted; continuing.")
                        return resp
                    except BadRequestError as retry_exc:
                        logger.error(
                            f"OpenRouter policy violation persists even with simplified prompt for {model}: {retry_exc}"
                        )
                        raise PermanentProviderError(
                            "OpenRouter rejected the simplified prompt due to content policy",
                            provider="openrouter",
                            code="policy_violation",
                        ) from retry_exc

            logger.error(
                f"OpenRouter bad request (400) for model={model}: {exc}"
                f"{' (policy violation)' if is_policy_violation else ''}"
            )
            raise PermanentProviderError(
                "OpenRouter rejected the request",
                provider="openrouter",
                code="bad_request",
            ) from exc
        except RateLimitError as exc:
            rate_limit_max_retries = min(
                max_retries,
                _env_int("OPENROUTER_RATE_LIMIT_MAX_RETRIES", _DEFAULT_LLM_RATE_LIMIT_MAX_RETRIES, minimum=0),
            )
            if attempt >= rate_limit_max_retries or attempt >= max_retries - 1:
                raise RetryableProviderError(
                    "OpenRouter rate limit retry budget exhausted",
                    provider="openrouter",
                    code="rate_limited",
                ) from exc
            max_wait = _env_int(
                "OPENROUTER_RATE_LIMIT_MAX_WAIT_SECONDS",
                _DEFAULT_LLM_RATE_LIMIT_MAX_WAIT_SECONDS,
                minimum=1,
            )
            retry_after = 0.0
            if exc.response is not None:
                retry_after = _parse_retry_after(exc.response.headers.get("retry-after"))
            backoff = min(max_wait, 30 * (2**attempt))
            wait = min(max(retry_after, backoff), max_wait, max(0.0, 90.0 - rate_limit_wait))
            wait = min(wait * random.uniform(0.8, 1.2), max_wait, max(0.0, 90.0 - rate_limit_wait))
            if wait <= 0:
                raise RetryableProviderError(
                    "OpenRouter rate limit wait budget exhausted",
                    provider="openrouter",
                    code="rate_limited",
                ) from exc
            if run_budget:
                wait = run_budget.bounded_sleep(wait, operation="OpenRouter rate-limit retry")
            rate_limit_wait += wait
            record_retry_metric("rate_limits")
            logger.warning(f"OpenRouter 429, retrying in {wait}s (attempt {attempt + 1}/{rate_limit_max_retries + 1})")
            await asyncio.sleep(wait)
        except APIStatusError as exc:
            # OpenRouter uses 404 for two materially different conditions: an
            # unknown model slug and a known model with no currently eligible
            # provider endpoints. Catalog models have already passed our slug
            # validation, so retry their 404s as routing failures. This matters
            # most for frontier escalation models, which can have only a few
            # endpoints during rollout.
            if exc.status_code == 404 and model in MODEL_CATALOG:
                if attempt >= max_retries - 1:
                    raise RetryableProviderError(
                        "OpenRouter had no available endpoint for a catalog model",
                        provider="openrouter",
                        code="provider_unavailable",
                    ) from exc
                backoff = min(60.0 - transient_wait, (2 ** (attempt + 1)) * random.uniform(0.8, 1.2))
                if backoff <= 0:
                    raise RetryableProviderError(
                        "OpenRouter endpoint retry wait budget exhausted",
                        provider="openrouter",
                        code="provider_unavailable",
                    ) from exc
                if run_budget:
                    backoff = run_budget.bounded_sleep(backoff, operation="OpenRouter endpoint retry")
                transient_wait += backoff
                record_retry_metric("provider_failures")
                logger.warning(
                    f"OpenRouter has no available endpoint for {model}; retrying in {backoff}s "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                await asyncio.sleep(backoff)
                continue
            if exc.status_code < 500:
                # 401/402/403 are almost always an exhausted or invalid API key, not
                # a malformed request — classify them distinctly so run-health
                # reporting can tell "we're out of credit" apart from other
                # permanent 4xx failures. 402 ("Payment Required") is the literal
                # out-of-credit code and was missing here until 2026-08-30, when a
                # zero OpenRouter balance returned it 2,277 times in 18 minutes and
                # every one of those runs was filed as `request_rejected` — i.e. as
                # if the agent had sent malformed prompts.
                if exc.status_code in (401, 402, 403):
                    raise PermanentProviderError(
                        f"OpenRouter returned HTTP {exc.status_code} (auth/quota failure)",
                        provider="openrouter",
                        code="auth_failure",
                    ) from exc
                raise PermanentProviderError(
                    f"OpenRouter returned HTTP {exc.status_code}",
                    provider="openrouter",
                    code="request_rejected",
                ) from exc
            if attempt >= max_retries - 1:
                raise RetryableProviderError(
                    f"OpenRouter HTTP {exc.status_code} retry budget exhausted",
                    provider="openrouter",
                    code="provider_unavailable",
                ) from exc
            backoff = min(60.0 - transient_wait, (2 ** (attempt + 1)) * random.uniform(0.8, 1.2))
            if backoff <= 0:
                raise RetryableProviderError(
                    f"OpenRouter HTTP {exc.status_code} retry wait budget exhausted",
                    provider="openrouter",
                    code="provider_unavailable",
                ) from exc
            if run_budget:
                backoff = run_budget.bounded_sleep(backoff, operation="OpenRouter provider retry")
            transient_wait += backoff
            record_retry_metric("provider_failures")
            logger.warning(f"OpenRouter {exc.status_code}, retrying in {backoff}s " f"(attempt {attempt + 1}/{max_retries})")
            await asyncio.sleep(backoff)
        except (APIConnectionError, APITimeoutError, asyncio.TimeoutError) as exc:
            if attempt >= max_retries - 1:
                raise RetryableProviderError(
                    "OpenRouter connection retry budget exhausted",
                    provider="openrouter",
                    code="connection_failed",
                ) from exc
            backoff = min(60.0 - transient_wait, (2 ** (attempt + 1)) * random.uniform(0.8, 1.2))
            if backoff <= 0:
                raise RetryableProviderError(
                    "OpenRouter connection retry wait budget exhausted",
                    provider="openrouter",
                    code="connection_failed",
                ) from exc
            if run_budget:
                backoff = run_budget.bounded_sleep(backoff, operation="OpenRouter connection retry")
            transient_wait += backoff
            record_retry_metric("provider_failures")
            logger.warning(
                f"OpenRouter connection error, retrying in {backoff}s " f"(attempt {attempt + 1}/{max_retries}): {exc}"
            )
            await asyncio.sleep(backoff)

    raise RuntimeError("OpenRouter: max retries exceeded")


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
# Generic agent loop used by each phase
# ---------------------------------------------------------------------------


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

    ``escalate_on_tool_errors`` asks for a climb to a stronger model after
    repeated blocked edits. Callers say *whether* to escalate, never *to what*:
    the target comes from :data:`shared.model_catalog.MODEL_ESCALATION`, keyed on
    whatever model this loop is actually running. Naming a target at the call
    site is how every phase ended up escalating to nemotron-3-ultra regardless
    of profile — a model 12 index points weaker than the default research model
    it was supposedly rescuing.
    """
    log = make_logger(on_log)
    set_current_phase(phase_name)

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
    context = AgentContext(context_budget, task_text=f"{system}\n{user}")

    nudge_at = max(int(max_iterations / 1.5), 3)
    _extra_tools = extra_tools or []
    _extra_handlers = extra_tool_handlers or {}
    _json_parse_failures = 0
    _MAX_JSON_RETRIES = 3
    token_budget_nudged = False
    required_final_tool_succeeded = False
    required_final_recovery_pending = False
    consecutive_tool_errors = 0
    tool_errors_escalated = False
    blocked_tool_error_counts: Dict[tuple[str, str], int] = {}
    # Resolved once from the loop's own model, so every escalation path in this
    # function agrees on where "stronger" points.
    tool_error_escalation_model = escalation_for(model) if escalate_on_tool_errors else None

    researched_urls: set[str] = set()
    fetched_urls: set[str] = set()
    tool_trace = {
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

    for iteration in range(max_iterations):
        token_budget_reached = total_token_budget_reached()
        tool_trace["token_budget_reached"] = bool(tool_trace["token_budget_reached"] or token_budget_reached)
        if token_budget_reached and not token_budget_nudged:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "The logical run token ceiling has been reached. Do not perform more web research. "
                        "Finalize now from the evidence already collected; do not invent missing facts."
                    ),
                }
            )
            record_token_budget_nudge()
            token_budget_nudged = True
            log("warning", f"  [{phase_name}] token ceiling reached; forcing finalization without search tools")
        active_model = model
        if tool_errors_escalated and tool_error_escalation_model:
            active_model = tool_error_escalation_model
        if _json_parse_failures > 0:
            escalated = escalation_for(model)
            if escalated:
                active_model = escalated
                log(
                    "info",
                    f"  [{phase_name}] JSON parsing failed previously — elevating model from {model} to {active_model} for retry prompt",
                )

        prepare_final_tool = bool(required_final_tool_name and not token_budget_reached and iteration == max_iterations - 2)
        recovery_turn = required_final_recovery_pending
        required_final_recovery_pending = False
        force_final_tool = bool(
            required_final_tool_name and not recovery_turn and (token_budget_reached or iteration == max_iterations - 1)
        )
        if prepare_final_tool:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Research is complete. Do not search or fetch again. Use the editing tools now to apply all "
                        "supported findings from the accumulated evidence. Fix every validation error already "
                        "reported, then leave the next turn for final validation."
                    ),
                }
            )
        if force_final_tool:
            messages.append(
                {
                    "role": "user",
                    "content": required_final_instruction
                    or f"Finalize the evidence now by calling {required_final_tool_name}. Do not perform more research.",
                }
            )
        elif recovery_turn:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous {required_final_tool_name} call was blocked by an evidence guard. "
                        "Use the available non-search editing tools to satisfy that exact prerequisite, then retry "
                        f"{required_final_tool_name}. Do not repeat the blocked call unchanged."
                    ),
                }
            )

        log("info", f"  [{phase_name}] iteration {iteration + 1}/{max_iterations} — calling {active_model}...")

        if tools_mode:
            search_tools = (
                [SEARCH_TOOL, FETCH_TOOL, BALLOTPEDIA_TOOL, BALLOTPEDIA_ELECTION_TOOL, IMAGE_SEARCH_TOOL]
                if allow_search_tools and not token_budget_reached and iteration < nudge_at
                else []
            )
            no_change_available = (
                allow_no_change_after_search and tool_trace["search_calls"] <= 1 and not tool_trace["editing_calls"]
            )
            phase_tools = _extra_tools + ([FINISH_NO_CHANGES_TOOL] if no_change_available else [])
            tools_for_call = search_tools + phase_tools if (search_tools or phase_tools) else None
            if prepare_final_tool:
                tools_for_call = _extra_tools or None
            if force_final_tool:
                tools_for_call = [
                    tool for tool in _extra_tools if tool.get("function", {}).get("name") == required_final_tool_name
                ]

            if iteration == nudge_at and len(messages) > 2:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "You have used several searches. If you found real changes to make, "
                            "use your editing tools to commit them now. "
                            "If the data is already correct and no changes are needed, "
                            "do NOT call any tools — just stop. "
                            "Never invent or fabricate data to satisfy this prompt."
                        ),
                    }
                )
                log("info", f"  [{phase_name}] nudging model to commit edits (iteration {iteration + 1})")
        else:
            if iteration == nudge_at and len(messages) > 2:
                messages = [
                    messages[0],
                    messages[1],
                    {
                        "role": "user",
                        "content": (
                            "You have finished searching. Please now compile your findings "
                            "and return ONLY the final JSON response. No more searches."
                        ),
                    },
                ]
                log("info", f"  [{phase_name}] nudging model to produce output (iteration {iteration + 1})")

            base_tools = (
                [SEARCH_TOOL, FETCH_TOOL, BALLOTPEDIA_TOOL, BALLOTPEDIA_ELECTION_TOOL, IMAGE_SEARCH_TOOL]
                if allow_search_tools and not token_budget_reached and iteration < nudge_at
                else []
            )
            tools_for_call = (base_tools + _extra_tools) if (base_tools or _extra_tools) else None

        # Some models reject a forced tool_choice with HTTP 400 (ModelSpec.
        # forced_tool_choice). For those the final call is requested by
        # instruction under tool_choice "auto", with one firmer retry; a model
        # that still does not call the tool falls through to the same handling
        # as a forced call that came back without one.
        unforced_final_tool = bool(force_final_tool and tools_for_call and not accepts_forced_tool_choice(active_model))
        if unforced_final_tool:
            messages.append(_unforced_final_tool_message(required_final_tool_name, firm=False))
            log(
                "info",
                f"  [{phase_name}] {active_model} rejects a forced tool_choice; "
                f"requesting {required_final_tool_name} by instruction",
            )

        t_call = time.perf_counter()
        for unforced_attempt in range(2 if unforced_final_tool else 1):
            if unforced_attempt:
                messages.append(_unforced_final_tool_message(required_final_tool_name, firm=True))
            # OpenRouter reports an upstream provider failure as HTTP 200 carrying
            # finish_reason "error" with no content and no usage, so the empty-response
            # guard below never sees it. Treated as an ordinary empty turn it silently
            # consumed one of the loop's iterations: ma-house-02-2026 lost 3 of its 12
            # that way and ran out of budget before it could finalize. Retry the call
            # rather than spending the turn on a response the provider never produced.
            for provider_error_attempt in range(PROVIDER_ERROR_RETRIES + 1):
                try:
                    prepared = context.prepare_messages(messages, tools=tools_for_call)
                    record_context_metrics(
                        estimated_input_tokens=prepared.estimated_input_tokens,
                        context_window_tokens=context_budget.context_window_tokens,
                        deduplicated_results=prepared.deduplicated_results,
                        compacted_results=prepared.compacted_results,
                        truncated_results=prepared.truncated_results,
                        dropped_tool_turns=prepared.dropped_tool_turns,
                    )
                    result = await _call_openrouter(
                        prepared.messages,
                        model=active_model,
                        tools=tools_for_call,
                        tool_choice=(
                            {"type": "function", "function": {"name": required_final_tool_name}}
                            if force_final_tool and not unforced_final_tool
                            else None
                        ),
                        max_retries=max_request_retries,
                        max_tokens=context_budget.max_output_tokens,
                        run_budget=run_budget,
                    )
                except RuntimeError as e:
                    if "policy violation" in str(e).lower():
                        log("error", f"  [{phase_name}] policy violation detected; exiting iteration loop")
                        raise
                    raise

                if not result or not getattr(result, "choices", None) or len(result.choices) == 0:
                    raise RuntimeError(f"[{phase_name}] OpenRouter returned an empty or invalid response: {result}")
                choice = result.choices[0]
                message = choice.message
                finish_reason = choice.finish_reason or "?"
                usage = result.usage
                produced_nothing = not message.tool_calls and not str(message.content or "").strip()
                if finish_reason != "error" or not produced_nothing:
                    break
                if provider_error_attempt < PROVIDER_ERROR_RETRIES:
                    log(
                        "warning",
                        f"  [{phase_name}] provider returned finish=error with no content; "
                        f"retrying without spending iteration {iteration + 1} "
                        f"({provider_error_attempt + 1}/{PROVIDER_ERROR_RETRIES})",
                    )
            if not unforced_final_tool or _calls_tool(message, required_final_tool_name):
                break
            log(
                "warning",
                f"  [{phase_name}] {active_model} did not call {required_final_tool_name} under tool_choice=auto"
                + ("; retrying once with a firmer instruction" if unforced_attempt == 0 else ""),
            )
        elapsed_call = time.perf_counter() - t_call
        log(
            "info",
            f"  [{phase_name}] response in {elapsed_call:.1f}s — "
            f"finish={finish_reason} "
            f"tokens={getattr(usage, 'prompt_tokens', '?')}→{getattr(usage, 'completion_tokens', '?')}",
        )

        # If the model wants to call tools, execute them
        if message.tool_calls and tools_for_call:
            msg_dict = {
                "role": message.role,
                "content": message.content,
                "tool_calls": [tc.model_dump() for tc in message.tool_calls],
            }
            messages.append(msg_dict)
            batch_has_editing_call = any(
                call.function.name in _extra_handlers and call.function.name != "read_profile" for call in message.tool_calls
            )
            for tool_call in message.tool_calls:
                fn = tool_call.function
                try:
                    args = _parse_tool_arguments(fn.arguments)
                except ValueError as exc:
                    # Truncated or otherwise malformed tool arguments used to raise
                    # out of the loop and abort the whole phase. Hand the model the
                    # parse error instead so it can reissue the call, and let the
                    # existing consecutive-error escalation react if it cannot.
                    consecutive_tool_errors += 1
                    log("warning", f"    🔧 {fn.name} → malformed arguments: {exc}")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": (
                                f"Error: arguments for '{fn.name}' were not valid JSON ({exc}). "
                                "Reissue the call with complete, valid JSON. If the payload is long, "
                                "split it across several smaller calls."
                            ),
                        }
                    )
                    continue
                if fn.name == "web_search":
                    tool_trace["search_calls"] += 1
                    tool_trace["web_search_calls"] += 1
                    query = args.get("query", "")
                    log("info", f"    🔍 {query}")
                    search_results = await _await_with_run_budget(
                        _serper_search(
                            query,
                            race_id=race_id,
                            **({"run_budget": run_budget} if run_budget else {}),
                        ),
                        run_budget=run_budget,
                        requested_timeout=SEARCH_TOOL_TIMEOUT_SECONDS,
                        operation="Searlo search",
                        timeout_result=[],
                        timeout_exception=search_timeout_unavailable,
                    )
                    log("debug", f"    🔍 got {len(search_results)} results")
                    for search_result in search_results:
                        if isinstance(search_result, dict):
                            result_url = str(search_result.get("url") or search_result.get("link") or "").strip()
                            if result_url:
                                researched_urls.add(result_url)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": context.prepare_tool_result("web_search", search_results),
                        }
                    )
                elif fn.name == "web_image_search":
                    tool_trace["search_calls"] += 1
                    query = args.get("query", "")
                    log("info", f"    🖼️ {query}")
                    search_results = await _await_with_run_budget(
                        _serper_image_search(
                            query,
                            race_id=race_id,
                            **({"run_budget": run_budget} if run_budget else {}),
                        ),
                        run_budget=run_budget,
                        requested_timeout=SEARCH_TOOL_TIMEOUT_SECONDS,
                        operation="Searlo image search",
                        timeout_result=[],
                        timeout_exception=search_timeout_unavailable,
                    )
                    log("debug", f"    🖼️ got {len(search_results)} results")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": context.prepare_tool_result("web_image_search", search_results),
                        }
                    )
                elif fn.name == "fetch_page":
                    tool_trace["page_fetches"] += 1
                    url = args.get("url", "")
                    log("info", f"    📄 fetching {url[:80]}")
                    page_text = await _await_with_run_budget(
                        _fetch_page(url),
                        run_budget=run_budget,
                        requested_timeout=30.0,
                        operation="page fetch",
                        timeout_result="[Page fetch timed out; use another source.]",
                    )
                    log("debug", f"    📄 got {len(page_text)} chars")
                    if page_text and len(page_text) >= 100 and not page_text.lstrip().startswith("["):
                        fetched_urls.add(url)
                        researched_urls.add(url)
                    fetch_hint = _page_fetch_log_hint(url, page_text)
                    if fetch_hint:
                        log("warning", f"    📄 {fetch_hint}")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": context.prepare_tool_result("fetch_page", page_text, source_url=url),
                        }
                    )
                elif fn.name == "ballotpedia_lookup":
                    tool_trace["search_calls"] += 1
                    candidate_name = args.get("candidate_name", "")
                    log("info", f"    📋 Ballotpedia lookup: {candidate_name}")
                    bp_data = await _await_with_run_budget(
                        _ballotpedia_lookup(candidate_name, state=state_name_for_race(race_id)),
                        run_budget=run_budget,
                        requested_timeout=20.0,
                        operation="Ballotpedia candidate lookup",
                        timeout_result={"found": False, "error": "Candidate lookup timed out."},
                    )
                    log("debug", f"    📋 found={bp_data.get('found')}")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": context.prepare_tool_result("ballotpedia_lookup", bp_data),
                        }
                    )
                elif fn.name == "ballotpedia_election_lookup":
                    tool_trace["search_calls"] += 1
                    election_race_id = args.get("race_id", race_id or "")
                    log("info", f"    🗳️  Ballotpedia election lookup: {election_race_id}")
                    election_data = await _await_with_run_budget(
                        _ballotpedia_election_lookup(election_race_id),
                        run_budget=run_budget,
                        requested_timeout=20.0,
                        operation="Ballotpedia election lookup",
                        timeout_result={"found": False, "candidates": [], "error": "Election lookup timed out."},
                    )
                    n_found = len(election_data.get("candidates", []))
                    log("debug", f"    🗳️  found={election_data.get('found')} candidates={n_found}")
                    # The election lookup fetched and parsed this exact page;
                    # preserve that provenance just like fetch_page. This does
                    # not make its names authoritative by itself: roster edits
                    # still pass source-class, exact-contest, current-cycle, and
                    # independent completeness adjudication in the handler.
                    election_url = str(election_data.get("page_url") or "").strip()
                    if election_data.get("found") is True and n_found > 0 and election_url.startswith(("http://", "https://")):
                        fetched_urls.add(election_url)
                        researched_urls.add(election_url)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": context.prepare_tool_result("ballotpedia_election_lookup", election_data),
                        }
                    )
                elif fn.name == "finish_no_changes" and allow_no_change_after_search:
                    reason = str(args.get("reason") or "").strip()
                    evidence_url = str(args.get("evidence_url") or "").strip()
                    normalized_researched = {url.rstrip("/").casefold() for url in researched_urls}
                    if tool_trace["search_calls"] != 1 or tool_trace["web_search_calls"] != 1:
                        handler_result = (
                            "Error: the no-change shortcut requires exactly one current web_search and no other "
                            "search calls; continue the normal phase."
                        )
                    elif tool_trace["editing_calls"] or batch_has_editing_call:
                        handler_result = "Error: edits already occurred; finish the normal phase instead."
                    elif not reason:
                        handler_result = "Error: explain why the current evidence supports no material change."
                    elif evidence_url.rstrip("/").casefold() not in normalized_researched:
                        handler_result = "Error: evidence_url must come from this phase's current search results."
                    else:
                        tool_trace["no_change_confirmed"] = True
                        tool_trace["no_change_reason"] = reason
                        tool_trace["no_change_evidence_url"] = evidence_url
                        log("info", f"  [{phase_name}] fast no-change exit: {reason}")
                        return {"_tool_trace": tool_trace}
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": handler_result,
                        }
                    )
                elif fn.name in _extra_handlers:
                    if fn.name != "read_profile":
                        tool_trace["editing_calls"] += 1
                    log("info", f"    🔧 {fn.name}({', '.join(f'{k}={v!r}' for k, v in args.items())})")
                    args["_research_trace"] = {
                        "researched_urls": sorted(researched_urls),
                        "fetched_urls": sorted(fetched_urls),
                    }
                    # Reading-comprehension judgments about roster evidence need a
                    # network call, and the editing handlers are synchronous. Resolve
                    # them here — where we are already async — and hand the handler
                    # finished verdicts, exactly as the research trace is handed over.
                    adjudications = await collect_roster_adjudications(
                        tool_name=fn.name,
                        args=args,
                        race_id=race_id or "",
                        contest_label=contest_label,
                        run_budget=run_budget,
                    )
                    if adjudications:
                        args["_adjudications"] = adjudications
                    abort_repeated_block = False
                    try:
                        if fn.name == "read_profile" and context_budget.narrow_phase and args.get("section", "full") == "full":
                            handler_result = (
                                "Full-profile reads are not available in this narrow phase. "
                                "Read section='candidate' with candidate_name, or section='issues'."
                            )
                        else:
                            handler_result = _extra_handlers[fn.name](args)
                        if fn.name == required_final_tool_name and not _tool_result_is_error(handler_result):
                            required_final_tool_succeeded = True
                            tool_trace["required_final_tool_succeeded"] = True
                        if _tool_result_is_error(handler_result):
                            consecutive_tool_errors += 1
                            blocked_detail = " ".join(str(handler_result).split())[:1200]
                            blocked_key = (fn.name, blocked_detail.casefold())
                            blocked_tool_error_counts[blocked_key] = blocked_tool_error_counts.get(blocked_key, 0) + 1
                            abort_repeated_block = bool(
                                fn.name == required_final_tool_name
                                and tool_errors_escalated
                                and blocked_tool_error_counts[blocked_key] >= 3
                            )
                            if fn.name == required_final_tool_name:
                                required_final_recovery_pending = True
                            log("warning", f"    🔧 {fn.name} → BLOCKED: {blocked_detail}")
                        else:
                            consecutive_tool_errors = 0
                            log("info", f"    🔧 {fn.name} → OK")
                    except Exception as exc:
                        handler_result = f"Error: {exc}"
                        log("warning", f"    🔧 {fn.name} → {exc}")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": context.prepare_tool_result(fn.name, handler_result),
                        }
                    )
                    if abort_repeated_block:
                        tool_trace["repeated_blocked_tool_abort"] = True
                        raise RuntimeError(
                            f"[{phase_name}] aborting after {blocked_tool_error_counts[blocked_key]} identical "
                            f"blocked {fn.name} calls following model escalation: {blocked_detail}"
                        )
                else:
                    log("warning", f"    ⚠️ Unknown tool: {fn.name}")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": f"Error: unknown tool '{fn.name}'",
                        }
                    )
            if consecutive_tool_errors >= 2 and tool_error_escalation_model and not tool_errors_escalated:
                tool_errors_escalated = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Multiple editing calls were blocked by evidence guards. Do not repeat those calls "
                            "with the same sources. Review the blocked results and all research already collected, "
                            "then pivot to higher-priority official evidence. Only retry an edit when the new "
                            "evidence directly satisfies the guard; otherwise leave the roster unchanged."
                        ),
                    }
                )
                log(
                    "warning",
                    f"  [{phase_name}] repeated blocked edits; escalating subsequent synthesis to "
                    f"{tool_error_escalation_model}",
                )
            if required_final_tool_succeeded:
                return {"_tool_trace": tool_trace} if return_tool_trace else {}
            continue

        # No tool calls — in tools_mode this means the LLM is done editing
        if tools_mode:
            if required_final_tool_name and not required_final_tool_succeeded:
                messages.append(message.model_dump())
                messages.append(
                    {
                        "role": "user",
                        "content": required_final_instruction
                        or f"You have not completed the task. Call {required_final_tool_name} before stopping.",
                    }
                )
                log(
                    "warning",
                    f"  [{phase_name}] model stopped before {required_final_tool_name}; requiring finalization",
                )
                continue
            log("info", f"  [{phase_name}] tools-mode complete (no more tool calls)")
            return {"_tool_trace": tool_trace} if return_tool_trace else {}

        # Normal json mode — try to parse the answer
        content = message.content or ""

        if finish_reason == "length":
            log("warning", f"  [{phase_name}] response truncated (finish_reason=length) — retrying with brevity prompt")
            messages.append(message.model_dump())
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Your previous response was cut off because it was too long. "
                        "Please return a shorter JSON object. Use concise string values "
                        "(under 200 characters each), omit optional or redundant fields, "
                        "and return ONLY the JSON with no markdown fences or extra text."
                    ),
                }
            )
            continue

        try:
            parsed = _extract_json(content)
            log("info", f"  [{phase_name}] JSON parsed OK")
            return parsed
        except (json.JSONDecodeError, ValueError) as exc:
            _json_parse_failures += 1
            if _json_parse_failures >= _MAX_JSON_RETRIES:
                raise RuntimeError(
                    f"[{phase_name}] failed to produce valid JSON after " f"{_json_parse_failures} attempts. Last error: {exc}"
                )
            log("warning", f"  [{phase_name}] bad JSON ({exc}) — retry {_json_parse_failures}/{_MAX_JSON_RETRIES}")
            messages.append(message.model_dump())
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your response was not valid JSON. Parse error: {exc}. "
                        "Common causes: using None/True/False instead of null/true/false, "
                        "unescaped quotes or backslashes inside string values, or text "
                        "appended after the closing brace. "
                        "Return ONLY the raw JSON object — no markdown, no explanation, "
                        "no trailing text whatsoever."
                    ),
                }
            )
            continue

    if tools_mode:
        log("warning", f"  [{phase_name}] tools-mode hit max iterations — returning")
        tool_trace["max_iterations_reached"] = True
        return {"_tool_trace": tool_trace} if return_tool_trace else {}
    raise RuntimeError(f"[{phase_name}] did not produce output within {max_iterations} iterations")
