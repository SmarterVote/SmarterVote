"""The forecast panel: independent estimates from several models, and the consensus that sets the numbers."""

import asyncio
from typing import Any, Callable, Dict, List, Optional, Sequence

from shared.forecast_math import (
    RATING_BANDS,
    aggregate_panel,
    confidence_for,
    consensus_margin,
    leading_party,
    normalize_party_label,
    normalize_probabilities,
    panel_spread,
    rating_for,
)
from shared.model_catalog import FORECAST_PANEL_MODELS

from ..errors import is_control_flow_exception
from ..prompts import FORECAST_PANEL_SYSTEM
from ..tools import FORECAST_PANEL_TOOLS
from .context import PhaseContext
from .forecast_facts import active_candidates, name_key, non_negative

# At 4096 tokens a model spent them all reasoning and stopped without a tool call.
PANEL_MAX_TOKENS = 8192


def _to_party_probabilities(raw: Dict[str, Any], race_json: Dict[str, Any]) -> Dict[str, float]:
    """A member's party probabilities; members sometimes answer by candidate name, which is mapped to that party."""
    party_of = {name_key(c["name"]): normalize_party_label(c.get("party")) for c in active_candidates(race_json)}
    merged: Dict[str, float] = {}
    for key, value in (raw or {}).items():
        amount = non_negative(value)
        if amount is None:
            continue
        label = party_of.get(name_key(key), key)
        merged[label] = merged.get(label, 0.0) + amount
    return normalize_probabilities(merged)


def _to_candidate_probabilities(raw: Dict[str, Any], race_json: Dict[str, Any]) -> Dict[str, float]:
    """A member's per-candidate probabilities, keyed by exact roster name. Unknown keys are dropped."""
    roster = {name_key(c["name"]): c["name"] for c in active_candidates(race_json)}
    merged: Dict[str, float] = {}
    for key, value in (raw or {}).items():
        name = roster.get(name_key(key))
        amount = non_negative(value)
        if name is None or amount is None:
            continue
        merged[name] = merged.get(name, 0.0) + amount
    total = sum(merged.values())
    return {name: round(value / total, 4) for name, value in merged.items()} if total > 0 else {}


async def _panel_member(
    ctx: PhaseContext, agent_loop: Callable, model: str, prompt: str, same_party: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    captured: Dict[str, Any] = {}

    def submit_forecast_estimate(args: Dict[str, Any]) -> str:
        candidate_probabilities: Optional[Dict[str, float]] = None
        if same_party:
            candidate_probabilities = _to_candidate_probabilities(
                args.get("candidate_probabilities") or {}, ctx.race_json
            ) or _to_candidate_probabilities(args.get("party_probabilities") or {}, ctx.race_json)
            if not candidate_probabilities:
                return (
                    f"ERROR: Every candidate in this race is a {same_party} candidate. Put each candidate's chance of "
                    "winning in candidate_probabilities, keyed by the exact names in the roster."
                )
            probabilities = {same_party: 1.0}
        else:
            probabilities = _to_party_probabilities(args.get("party_probabilities") or {}, ctx.race_json)
            if not probabilities:
                return "ERROR: party_probabilities must map at least one party to a probability between 0 and 1."
        margin = args.get("margin_estimate")
        confidence = args.get("confidence")
        captured.update(
            model=model,
            candidate_probabilities=candidate_probabilities,
            party_probabilities={party: round(value, 4) for party, value in probabilities.items()},
            margin_estimate=float(margin) if isinstance(margin, (int, float)) and not isinstance(margin, bool) else None,
            confidence=confidence if confidence in {"high", "medium", "low"} else "unknown",
            key_considerations=[str(item).strip() for item in args.get("key_considerations") or [] if str(item).strip()][:3],
        )
        return "Estimate recorded."

    try:
        await agent_loop(
            FORECAST_PANEL_SYSTEM,
            prompt,
            model=model,
            on_log=ctx.on_log,
            race_id=ctx.race_id,
            max_iterations=3,
            phase_name=f"{'update-' if ctx.is_update else ''}forecast-panel",
            max_tokens=PANEL_MAX_TOKENS,
            extra_tools=FORECAST_PANEL_TOOLS,
            extra_tool_handlers={"submit_forecast_estimate": submit_forecast_estimate},
            tools_mode=True,
            run_budget=ctx.run_budget,
            allow_search_tools=False,
            required_final_tool_name="submit_forecast_estimate",
        )
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        ctx.log("warning", f"  Forecast panel: {model} failed: {exc}")
        return None
    if not captured:
        ctx.log("warning", f"  Forecast panel: {model} returned no estimate")
        return None
    return captured


async def run_forecast_panel(
    ctx: PhaseContext,
    agent_loop: Callable,
    prompt: str,
    models: Sequence[str] = FORECAST_PANEL_MODELS,
    same_party: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Ask every panel member for an independent estimate, concurrently. A failed member is dropped."""
    results = await asyncio.gather(
        *(_panel_member(ctx, agent_loop, model, prompt, same_party) for model in models),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return [result for result in results if isinstance(result, dict)]


def _candidate_rating(party: str, probability: float) -> str:
    """Rating for the leading candidate of a same-party race, in the same bands as a party race."""
    suffix = {"Democratic": "d", "Republican": "r"}.get(party)
    if suffix is None:
        return "other"
    for threshold, band in RATING_BANDS:
        if probability >= threshold:
            return f"{band}_{suffix}"
    return "tossup"


def _build_candidate_consensus(members: Sequence[Dict[str, Any]], poll_count: int, party: str) -> Optional[Dict[str, Any]]:
    """Consensus for a same-party race: the party is certain, so the numbers describe which candidate wins."""
    usable = [member for member in members if member.get("candidate_probabilities")]
    estimates = [member["candidate_probabilities"] for member in usable]
    probabilities = aggregate_panel(estimates)
    if not probabilities:
        return None
    leader = max(probabilities, key=lambda name: probabilities[name])
    probability = probabilities[leader]
    rating = _candidate_rating(party, probability)
    spread = panel_spread(estimates, leader)
    margins = [
        (max(estimate, key=lambda name: estimate[name]), member.get("margin_estimate"))
        for member, estimate in zip(usable, estimates)
    ]
    return {
        "party_probabilities": {party: 1.0},
        "candidate_probabilities": probabilities,
        "rating": rating,
        "leading_party": party,
        "predicted_winner_party": party,
        "predicted_winner_name": None if rating == "tossup" else leader,
        "win_probability": probability,
        "confidence": confidence_for(spread, poll_count, len(usable)),
        "margin_estimate": consensus_margin(margins, leader),
        "panel_spread": spread,
        "members": list(usable),
    }


def build_consensus(
    members: Sequence[Dict[str, Any]], poll_count: int, same_party: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Turn panel estimates into the forecast's numbers."""
    if same_party:
        return _build_candidate_consensus(members, poll_count, same_party)
    estimates = [member["party_probabilities"] for member in members]
    probabilities = aggregate_panel(estimates)
    if not probabilities:
        return None
    leader = leading_party(probabilities)
    rating = rating_for(probabilities)
    spread = panel_spread(estimates, leader)
    margins = [
        (leading_party(normalize_probabilities(member["party_probabilities"])), member.get("margin_estimate"))
        for member in members
    ]
    return {
        "party_probabilities": probabilities,
        "rating": rating,
        "leading_party": leader,
        "predicted_winner_party": "Toss-up" if rating == "tossup" else leader,
        "win_probability": probabilities.get(leader) if leader else None,
        "confidence": confidence_for(spread, poll_count, len(members)),
        "margin_estimate": consensus_margin(margins, leader),
        "panel_spread": spread,
        "members": list(members),
    }
