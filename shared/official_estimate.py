"""What researching an official should cost, before any money is spent.

These are estimates, not measurements: no officials run has been paid for yet.
Token counts per unit of work are assumptions taken from the loop limits below
and checked against races, where real issue research costs about $0.20-0.30 per
candidate for twelve issues. Prices come from the model catalog. The estimate
informs; only the caps in ``shared.spend_ledger`` protect.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from shared.live_prices import LivePrices
from shared.model_catalog import MODEL_CATALOG, resolve_profile_models
from shared.official_directory import OfficialRecord
from shared.official_research import issues_in_scope, normalize_official_steps
from shared.pipeline_config import REVIEW_PROVIDERS
from shared.spend_ledger import DEFAULT_TOTAL_CAP_USD

SEARCH_PRICE_USD = 0.0004
NOTE = "Estimated from assumed token counts and {} prices, not measured. The spending caps are what limits cost."
ESTIMATE_NOTE = "Estimated from assumed token counts and catalog prices, not measured. The spending caps are what limits cost."

#: The local cap is lower because less is published, and a long search for nothing should end early.
STATE_CAP_USD = 0.75
LOCAL_CAP_USD = 0.40


RESEARCH_ROLES = ("primary", "small")


def official_models(profile: str = "default", overrides: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Models by role. Reviewers never vary, so scores compare across research models."""
    fixed = resolve_profile_models("default")
    models = {role: resolve_profile_models(profile)[role] for role in RESEARCH_ROLES}
    models.update({role: model for role, model in fixed.items() if role.startswith("review_")})
    for role, model in (overrides or {}).items():
        if role not in RESEARCH_ROLES:
            raise ValueError(f"cannot override {role!r}; research roles are {list(RESEARCH_ROLES)}")
        if model not in MODEL_CATALOG:
            raise ValueError(f"{model!r} is not in shared/model_catalog.py, so its cost cannot be capped")
        models[role] = model
    return models


@dataclass(frozen=True)
class _Unit:
    input_tokens: int  # summed over every call of the loop
    output_tokens: int
    searches: int


@dataclass(frozen=True)
class Effort:
    """Loop limits and assumed token use for one tier of office."""

    summary_iterations: int
    action_iterations: int
    issue_iterations: int
    summary: _Unit
    actions: _Unit
    issue: _Unit
    review_input_tokens: int
    review_output_tokens: int


_FULL = Effort(
    8, 10, 8, _Unit(108_000, 2_500, 4), _Unit(252_000, 5_000, 7), _Unit(108_000, 2_000, 4), 14_000, 2_000
)  # fmt: skip
_LOCAL = Effort(
    6, 8, 6, _Unit(70_000, 2_000, 3), _Unit(108_000, 3_000, 4), _Unit(52_000, 1_500, 3), 5_000, 1_200
)  # fmt: skip

#: Share of runs assumed to need the correction pass, and how much it redoes.
_ITERATION_SHARE = 0.4
_ITERATION_UNITS = 2
#: Spread between the expected and the high figure.
_HIGH_FACTOR = 2.0


#: State offices about which as little is published as about county ones.
_LOCAL_COURTS = ("trial_court", "limited_court")


def _is_local(record: OfficialRecord) -> bool:
    return record.level not in ("federal", "state") or record.office in _LOCAL_COURTS


def effort_for(record: OfficialRecord) -> Effort:
    return _LOCAL if _is_local(record) else _FULL


def default_cap_usd(record: OfficialRecord) -> float:
    """Cap for one official when the caller sets none."""
    return LOCAL_CAP_USD if _is_local(record) else STATE_CAP_USD


def _price(prices: Optional[LivePrices], model: str, input_tokens: int, output_tokens: int) -> float:
    spec = MODEL_CATALOG[model]
    per_input, per_output = prices.per_million(model) if prices else (spec.input_per_m, spec.output_per_m)
    return (input_tokens * per_input + output_tokens * per_output) / 1e6


def estimate_official(
    record: OfficialRecord,
    steps: Iterable[str],
    *,
    models: Optional[Mapping[str, str]] = None,
    prices: Optional[LivePrices] = None,
    reused_issues: int = 0,
    cap_usd: Optional[float] = None,
) -> Dict[str, Any]:
    """Expected and high cost in dollars for one official, by step.

    *reused_issues* is how many issues earlier race research may supply. Those
    still pass the identity check in the run, so some may be researched after all.
    """
    wanted = normalize_official_steps(list(steps))
    effort = effort_for(record)
    models = models or official_models()
    issues = issues_in_scope(record.office, record.branch)

    def unit(model: str, work: _Unit) -> float:
        return _price(prices, model, work.input_tokens, work.output_tokens) + work.searches * SEARCH_PRICE_USD

    review = sum(
        _price(prices, models[f"review_{seat}"], effort.review_input_tokens, effort.review_output_tokens)
        for seat in REVIEW_PROVIDERS
    )
    by_step: Dict[str, float] = {"identity": 0.0}
    if "summary" in wanted:
        by_step["summary"] = unit(models["primary"], effort.summary)
    if "actions" in wanted:
        by_step["actions"] = unit(models["primary"], effort.actions)
    if "issues" in wanted:
        by_step["issues"] = max(0, len(issues) - reused_issues) * unit(models["small"], effort.issue)
    if "review" in wanted:
        by_step["review"] = review
    correction = _ITERATION_UNITS * unit(models["small"], effort.issue) + review if "iteration" in wanted else 0.0
    if "iteration" in wanted:
        by_step["iteration"] = _ITERATION_SHARE * correction
    base = sum(cost for step, cost in by_step.items() if step != "iteration")
    return {
        "slug": record.slug,
        "name": record.name,
        "office_label": record.office_label,
        "level": record.level,
        "issues": [issue.value for issue in issues] if "issues" in wanted else [],
        "expected_usd": round(sum(by_step.values()), 4),
        "high_usd": round(_HIGH_FACTOR * base + correction, 4),
        "by_step_usd": {step: round(cost, 4) for step, cost in by_step.items()},
        "reused_issues": reused_issues,
        "cap_usd": cap_usd or default_cap_usd(record),
    }


def models_used(
    records: Iterable[OfficialRecord], steps: Iterable[str], models: Optional[Mapping[str, str]] = None
) -> Dict[str, str]:
    """``{role: model}`` for the roles these steps call."""
    wanted = set(normalize_official_steps(list(steps)))
    models = models or official_models()
    roles: List[str] = []
    if wanted & {"summary", "actions", "iteration"}:
        roles.append("primary")
    if wanted & {"issues", "iteration"}:
        roles.append("small")
    if "review" in wanted:
        roles += [f"review_{seat}" for seat in REVIEW_PROVIDERS]
    return {role: models[role] for role in roles}


def how_many_fit(costs: Iterable[float], budget_usd: float) -> int:
    """How many of *costs*, taken in order, fit in the budget."""
    total, count = 0.0, 0
    for cost in costs:
        total += cost
        if total > budget_usd + 1e-9:
            break
        count += 1
    return count


def estimate_batch(
    records: Sequence[OfficialRecord],
    steps: Sequence[str],
    *,
    models: Optional[Mapping[str, str]] = None,
    prices: Optional[LivePrices] = None,
    reused_issues: Optional[Mapping[str, int]] = None,
    cap_usd: Optional[float] = None,
    budget_usd: float = DEFAULT_TOTAL_CAP_USD,
) -> Dict[str, Any]:
    """Plan for *records* in spending order. ``worst_usd`` is every official using their whole cap."""
    reused = reused_issues or {}
    officials = [
        estimate_official(
            record, steps, models=models, prices=prices, reused_issues=reused.get(record.slug, 0), cap_usd=cap_usd
        )
        for record in records
    ]
    return {
        "steps": normalize_official_steps(steps),
        "models": models_used(records, steps, models),
        "officials": officials,
        "expected_usd": round(sum(row["expected_usd"] for row in officials), 2),
        "high_usd": round(sum(row["high_usd"] for row in officials), 2),
        "worst_usd": round(sum(row["cap_usd"] for row in officials), 2),
        "budget_usd": budget_usd,
        "fit": {
            key: how_many_fit((row[f"{key}_usd"] for row in officials), budget_usd) for key in ("expected", "high", "cap")
        },
        "note": NOTE.format("live and catalog" if prices else "catalog"),
    }
