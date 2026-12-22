"""Token cost accounting for the agent pipeline."""

import copy
import logging
import os
import re
from contextvars import ContextVar, Token
from typing import Any, Dict, Optional

from shared.pipeline_config import PipelineRuntimeConfig

from .model_registry import MODEL_CATALOG, normalize_model_id
from .run_budget import RunBudgetExceeded

# ContextVar holds the live accumulator for the current run (async-safe).
# Shape: {"prompt_tokens": int, "completion_tokens": int,
#          "provider_cost_usd": float, "priced_calls": int, "unpriced_calls": int,
#          "model_breakdown": {model: {"prompt_tokens": int, "completion_tokens": int}}}
_cost_ctx: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_cost_ctx", default=None)
_phase_ctx: ContextVar[str] = ContextVar("_phase_ctx", default="unattributed")
# Cost *attribution* uses the phase family; *budgeting* uses the full label, so issue units do not share one
# allowance.
_unit_ctx: ContextVar[str] = ContextVar("_unit_ctx", default="unattributed")

_DEFAULT_INPUT_PER_M = 2.50
_DEFAULT_OUTPUT_PER_M = 10.00

# Paid web-search pricing, per call.
SERPER_COST_PER_CALL_USD = 0.001
# One credit per web or image search, at the Builder pack rate (https://searlo.tech/pricing). Set
# SEARLO_COST_PER_CALL_USD to match the pack bought.
DEFAULT_SEARLO_COST_PER_CALL_USD = 0.0004
_SEARLO_COST_ENV = "SEARLO_COST_PER_CALL_USD"


def searlo_cost_per_call_usd() -> float:
    """Return the Searlo per-call price (env ``SEARLO_COST_PER_CALL_USD``, else the $0.40/1K default)."""
    raw = os.environ.get(_SEARLO_COST_ENV, "").strip()
    if not raw:
        return DEFAULT_SEARLO_COST_PER_CALL_USD
    try:
        value = float(raw)
    except ValueError:
        logging.getLogger("pipeline").warning("Ignoring non-numeric %s=%r", _SEARLO_COST_ENV, raw)
        return DEFAULT_SEARLO_COST_PER_CALL_USD
    if value < 0:
        logging.getLogger("pipeline").warning("Ignoring negative %s=%r", _SEARLO_COST_ENV, raw)
        return DEFAULT_SEARLO_COST_PER_CALL_USD
    return value


SEARLO_COST_PER_CALL_USD = searlo_cost_per_call_usd()


def search_cost_usd(serper_calls: Any, searlo_calls: Any) -> float:
    """Price paid web-search calls across both providers."""
    return int(serper_calls or 0) * SERPER_COST_PER_CALL_USD + int(searlo_calls or 0) * searlo_cost_per_call_usd()


def phase_family(phase: str) -> str:
    """Collapse candidate/issue-specific phase labels into stable metric buckets."""
    normalized = str(phase or "unattributed").strip().lower().replace("_", "-")
    normalized = re.sub(r"^update-", "", normalized)
    if normalized.startswith("issue"):
        return "issues"
    for family in (
        "discovery",
        "images",
        "finance",
        "refinement",
        "polling",
        "forecast",
        "voter-resources",
        "review",
        "iteration",
    ):
        if normalized.startswith(family):
            return family.replace("-", "_")
    return normalized or "unattributed"


def set_current_phase(phase: str) -> None:
    _phase_ctx.set(phase_family(phase))
    _unit_ctx.set(str(phase or "unattributed").strip().lower() or "unattributed")


def _unit_entry(acc: Dict[str, Any]) -> Dict[str, int]:
    """Return the budget counters for the current unit of work."""
    return acc.setdefault("unit_budget", {}).setdefault(
        _unit_ctx.get(),
        {"search_calls": 0, "prompt_tokens": 0, "completion_tokens": 0},
    )


def _phase_entry(acc: Dict[str, Any]) -> Dict[str, Any]:
    return acc.setdefault("phase_breakdown", {}).setdefault(
        _phase_ctx.get(),
        {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "provider_cost_usd": 0.0,
            "llm_calls": 0,
            "search_calls": 0,
            "page_fetches": 0,
            "fetched_chars": 0,
        },
    )


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Return estimated USD cost for a single model call."""
    spec = MODEL_CATALOG.get(normalize_model_id(model) or model)
    input_per_m = spec.input_per_m if spec else _DEFAULT_INPUT_PER_M
    output_per_m = spec.output_per_m if spec else _DEFAULT_OUTPUT_PER_M
    return prompt_tokens / 1_000_000 * input_per_m + completion_tokens / 1_000_000 * output_per_m


def accumulate(
    prompt_tokens: int,
    completion_tokens: int,
    model: str = "",
    *,
    cost_usd: Optional[float] = None,
) -> None:
    """Add token counts and the provider-reported charge to the live run."""
    acc = _cost_ctx.get()
    if acc is None:
        return
    phase = _phase_entry(acc)
    unit = _unit_entry(acc)
    acc["prompt_tokens"] += prompt_tokens
    acc["completion_tokens"] += completion_tokens
    phase["prompt_tokens"] += prompt_tokens
    phase["completion_tokens"] += completion_tokens
    phase["llm_calls"] += 1
    unit["prompt_tokens"] = int(unit.get("prompt_tokens", 0)) + prompt_tokens
    unit["completion_tokens"] = int(unit.get("completion_tokens", 0)) + completion_tokens
    if cost_usd is None:
        acc["unpriced_calls"] = acc.get("unpriced_calls", 0) + 1
    else:
        acc["provider_cost_usd"] = acc.get("provider_cost_usd", 0.0) + cost_usd
        acc["priced_calls"] = acc.get("priced_calls", 0) + 1
        phase["provider_cost_usd"] += cost_usd
    normalized_model = normalize_model_id(model) if model else None
    if normalized_model:
        breakdown = acc.setdefault("model_breakdown", {})
        entry = breakdown.setdefault(normalized_model, {"prompt_tokens": 0, "completion_tokens": 0})
        entry["prompt_tokens"] += prompt_tokens
        entry["completion_tokens"] += completion_tokens


def record_context_metrics(
    *,
    estimated_input_tokens: int,
    context_window_tokens: int,
    deduplicated_results: int,
    compacted_results: int,
    truncated_results: int,
    dropped_tool_turns: int,
) -> None:
    """Record request context utilization and deterministic compaction work."""
    acc = _cost_ctx.get()
    if acc is None:
        return
    acc["context_requests"] = acc.get("context_requests", 0) + 1
    acc["max_estimated_context_tokens"] = max(
        acc.get("max_estimated_context_tokens", 0),
        estimated_input_tokens,
    )
    acc["max_context_window_tokens"] = max(
        acc.get("max_context_window_tokens", 0),
        context_window_tokens,
    )
    acc["context_deduplicated_results"] = max(
        acc.get("context_deduplicated_results", 0),
        deduplicated_results,
    )
    acc["context_compacted_results"] = acc.get("context_compacted_results", 0) + compacted_results
    acc["context_truncated_results"] = max(
        acc.get("context_truncated_results", 0),
        truncated_results,
    )
    acc["context_dropped_tool_turns"] = acc.get("context_dropped_tool_turns", 0) + dropped_tool_turns


def record_retry_metric(kind: str) -> None:
    """Increment a retry/deadline metric in the current run accumulator."""
    acc = _cost_ctx.get()
    if acc is None:
        return
    key = f"retry_{kind}"
    acc[key] = acc.get(key, 0) + 1


def reserve_search_call(provider: str) -> bool:
    """Atomically reserve one paid search call within the logical run ceiling."""
    acc = _cost_ctx.get()
    if acc is None:
        return True
    config = PipelineRuntimeConfig.from_env()
    used = int(acc.get("serper_calls", 0) or 0) + int(acc.get("searlo_calls", 0) or 0)
    phase = _phase_entry(acc)
    unit = _unit_entry(acc)
    if used >= config.max_search_calls or int(unit["search_calls"]) >= config.max_unit_search_calls:
        acc["search_budget_blocked"] = int(acc.get("search_budget_blocked", 0) or 0) + 1
        phase["search_budget_blocked"] = int(phase.get("search_budget_blocked", 0) or 0) + 1
        return False
    key = f"{provider}_calls"
    acc[key] = int(acc.get(key, 0) or 0) + 1
    phase["search_calls"] += 1
    unit["search_calls"] = int(unit["search_calls"]) + 1
    return True


def reserve_page_fetch() -> bool:
    """Reserve one uncached page fetch within logical-run and context ceilings."""
    acc = _cost_ctx.get()
    if acc is None:
        return True
    config = PipelineRuntimeConfig.from_env()
    phase = _phase_entry(acc)
    if (
        int(acc.get("page_fetches", 0) or 0) >= config.max_page_fetches
        or int(acc.get("fetched_chars", 0) or 0) >= config.max_fetched_chars
    ):
        acc["page_budget_blocked"] = int(acc.get("page_budget_blocked", 0) or 0) + 1
        phase["page_budget_blocked"] = int(phase.get("page_budget_blocked", 0) or 0) + 1
        return False
    acc["page_fetches"] = int(acc.get("page_fetches", 0) or 0) + 1
    phase["page_fetches"] += 1
    return True


def record_fetched_chars(count: int) -> None:
    acc = _cost_ctx.get()
    if acc is None:
        return
    count = max(0, int(count))
    acc["fetched_chars"] = int(acc.get("fetched_chars", 0) or 0) + count
    _phase_entry(acc)["fetched_chars"] += count


def total_token_budget_reached() -> bool:
    """Return whether prior completed model calls reached the logical run ceiling."""
    acc = _cost_ctx.get()
    if acc is None:
        return False
    used = int(acc.get("prompt_tokens", 0) or 0) + int(acc.get("completion_tokens", 0) or 0)
    config = PipelineRuntimeConfig.from_env()
    unit = _unit_entry(acc)
    unit_used = int(unit.get("prompt_tokens", 0) or 0) + int(unit.get("completion_tokens", 0) or 0)
    return used >= config.max_total_tokens or unit_used >= config.max_unit_tokens


# The token ceiling only nudges the model to finish; past this multiple of it every further model call is refused.
TOKEN_HARD_LIMIT_MULTIPLIER = 1.25


class TokenBudgetExceeded(RunBudgetExceeded):
    """Raised when a run has spent well past its token ceiling.

    Waiting does not help, so the handler fails the run instead of handing off a continuation.
    """


def enforce_total_token_hard_limit() -> None:
    """Raise ``TokenBudgetExceeded`` once run tokens exceed the hard multiple of the ceiling."""
    acc = _cost_ctx.get()
    if acc is None:
        return
    used = int(acc.get("prompt_tokens", 0) or 0) + int(acc.get("completion_tokens", 0) or 0)
    ceiling = PipelineRuntimeConfig.from_env().max_total_tokens
    hard_limit = int(ceiling * TOKEN_HARD_LIMIT_MULTIPLIER)
    if used > hard_limit:
        raise TokenBudgetExceeded(
            f"Run used {used:,} tokens, over the hard limit of {hard_limit:,} "
            f"({TOKEN_HARD_LIMIT_MULTIPLIER}x the {ceiling:,}-token ceiling); refusing further model calls"
        )


_MAX_UNOBSERVED_CITATIONS = 50


def record_unobserved_citation(entry: str) -> None:
    """Note a stance citation the model never fetched or saw in search results this run."""
    acc = _cost_ctx.get()
    if acc is None:
        return
    entries = acc.setdefault("unobserved_citations", [])
    if len(entries) < _MAX_UNOBSERVED_CITATIONS and entry not in entries:
        entries.append(entry)


def unobserved_citations() -> list:
    acc = _cost_ctx.get()
    return list(acc.get("unobserved_citations", [])) if acc is not None else []


def record_token_budget_nudge() -> None:
    acc = _cost_ctx.get()
    if acc is not None:
        acc["token_budget_nudges"] = int(acc.get("token_budget_nudges", 0) or 0) + 1


def mark_search_provider_exhausted(provider: str) -> None:
    """Record that *provider* is out of credits. Run-scoped, so a later run tries it again."""
    acc = _cost_ctx.get()
    if acc is None:
        return
    exhausted = acc.setdefault("exhausted_search_providers", set())
    exhausted.add(provider)


def search_provider_exhausted(provider: str) -> bool:
    """Report whether *provider* already failed on credits during this run."""
    acc = _cost_ctx.get()
    if acc is None:
        return False
    return provider in (acc.get("exhausted_search_providers") or set())


#: Counters a continuation carries over from the segment before it, and that every run reports.
_REPORTED_COUNTERS = (
    "search_budget_blocked",
    "token_budget_nudges",
    "page_fetches",
    "fetched_chars",
    "page_budget_blocked",
    "context_requests",
    "max_estimated_context_tokens",
    "max_context_window_tokens",
    "context_deduplicated_results",
    "context_compacted_results",
    "context_truncated_results",
    "context_dropped_tool_turns",
    "retry_rate_limits",
    "retry_provider_failures",
    "retry_deadline_exits",
)
_CARRIED_COUNTERS = (
    "prompt_tokens",
    "completion_tokens",
    "priced_calls",
    "unpriced_calls",
    "serper_calls",
    "searlo_calls",
    *_REPORTED_COUNTERS,
)
_REPORTED_LIMITS = (
    "max_search_calls",
    "max_total_tokens",
    "max_unit_search_calls",
    "max_unit_tokens",
    "max_page_fetches",
    "max_fetched_chars",
)


def start_run_costs(prior: Optional[Dict[str, Any]]) -> tuple[Dict[str, Any], Token]:
    """Open this run's accumulator, continuing from the *prior* segment's metrics."""
    prior = prior or {}
    acc: Dict[str, Any] = {key: int(prior.get(key, 0) or 0) for key in _CARRIED_COUNTERS}
    acc["provider_cost_usd"] = float(prior.get("provider_cost_usd", 0.0) or 0.0)
    acc["prior_duration_s"] = float(prior.get("duration_s", 0.0) or 0.0)
    for key in ("model_breakdown", "phase_breakdown", "unit_budget"):
        acc[key] = copy.deepcopy(prior.get(key) or {})
    return acc, _cost_ctx.set(acc)


def run_metrics(acc: Dict[str, Any], *, model: str, profile: str, elapsed: float) -> Dict[str, Any]:
    """The ``agent_metrics`` of a finished run: provider-billed cost when every call was priced, else an estimate."""
    prompt_tokens, completion_tokens = acc["prompt_tokens"], acc["completion_tokens"]
    # Without a breakdown (a prior segment that recorded none), price every token at the primary model.
    breakdown = acc["model_breakdown"]
    by_model = breakdown or {model: {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}}
    estimated_llm_cost = sum(
        estimate_cost(name, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
        for name, usage in by_model.items()
    )
    search_cost = search_cost_usd(acc["serper_calls"], acc["searlo_calls"])
    is_billed = acc["priced_calls"] > 0 and acc["unpriced_calls"] == 0
    llm_cost = acc["provider_cost_usd"]
    config = PipelineRuntimeConfig.from_env()
    return {
        "model": model,
        "model_profile": profile,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "llm_cost_usd": llm_cost if is_billed else None,
        "search_cost_usd": search_cost,
        "cost_usd": llm_cost + search_cost if is_billed else None,
        "cost_source": "provider" if is_billed else "estimated",
        "estimated_usd": round(estimated_llm_cost + search_cost, 6),
        "model_breakdown": breakdown,
        "phase_breakdown": acc["phase_breakdown"],
        "duration_s": round(acc["prior_duration_s"] + elapsed, 1),
        "segment_duration_s": round(elapsed, 1),
        "serper_calls": acc["serper_calls"],
        "searlo_calls": acc["searlo_calls"],
        "search_calls": acc["serper_calls"] + acc["searlo_calls"],
        "max_context_utilization": round(acc["max_estimated_context_tokens"] / max(acc["max_context_window_tokens"], 1), 4),
        **{key: getattr(config, key) for key in _REPORTED_LIMITS},
        **{key: acc[key] for key in _REPORTED_COUNTERS},
    }
