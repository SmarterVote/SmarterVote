"""The race forecast.

Three models from different developers estimate the race independently, without seeing each other or the previous
forecast. Their median sets the numbers (``forecast_panel``), guards hold those numbers when no evidence changed
(``forecast_guard``), a writer explains them without changing them, and a fact-check sends back text that contradicts
the race.
"""

import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from shared.forecast_math import normalize_party_label
from shared.forecast_summary import seat_control_note
from shared.model_catalog import FORECAST_PANEL_MODELS, SMALL_MODEL
from shared.run_health import RunFailureReason

from ..errors import is_control_flow_exception
from ..handlers import _make_editing_handlers
from ..prompts import (
    FORECAST_CHECK_SYSTEM,
    FORECAST_CHECK_USER,
    FORECAST_PANEL_SAME_PARTY_NOTE,
    FORECAST_PANEL_USER,
    FORECAST_REVISION_USER,
    FORECAST_SYSTEM,
    FORECAST_USER,
    FORECAST_WRITER_SAME_PARTY_NOTE,
)
from ..tools import FORECAST_TOOLS, READ_PROFILE_TOOL
from ._common import _await_with_run_budget, _classify_exception, _race_identity_context, _record_step_failure
from .context import PhaseContext
from .forecast_facts import forecast_facts_block, head_to_head_poll_count, plural, same_party_contest
from .forecast_guard import apply_rating_hysteresis, apply_stability_guard
from .forecast_panel import build_consensus, run_forecast_panel

PANEL_METHOD = "panel_median_v1"
#: The panel median, held by a stability guard.
STABILIZED_PANEL_METHOD = "panel_median_v1_stabilized"
SINGLE_MODEL_METHOD = "single_model"

# At 4096 tokens a writer spent them all reasoning and stopped without a tool call.
WRITER_MAX_TOKENS = 12288
CHECK_MAX_TOKENS = 4096

_MAX_CHECK_POLLS = 12
_MAX_CHECK_DESCRIPTION_CHARS = 2500
_MAX_CHECK_ISSUES = 6
_CHECKED_NUMBER_FIELDS = (
    "predicted_winner_name",
    "predicted_winner_party",
    "win_probability",
    "party_probabilities",
    "rating",
    "margin_estimate",
)
_WRITTEN_TEXT_FIELDS = ("rationale", "takeaway", "key_reasons", "uncertainty")


def _compact_candidates(race_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {
            "name": candidate.get("name"),
            "party": candidate.get("party"),
            "incumbent": candidate.get("incumbent", False),
            "withdrawn": candidate.get("withdrawn", False),
            "summary": candidate.get("summary", ""),
            "donor_summary": candidate.get("donor_summary"),
            "voting_summary": candidate.get("voting_summary"),
        }
        for candidate in race_json.get("candidates", [])
        if isinstance(candidate, dict)
    ]


def _race_prompt_fields(race_json: Dict[str, Any], race_id: str, market_signals: List[Dict[str, Any]]) -> Dict[str, str]:
    """The race facts every forecast prompt shares. Deliberately excludes the previous forecast."""
    # Who holds the seat now, so the prose can tell a hold from a flip even for an open seat.
    seat_control = f"{_race_identity_context(race_json)}\nSeat control: {seat_control_note(race_json)}."
    return {
        "race_id": race_id,
        "current_date": datetime.now(timezone.utc).date().isoformat(),
        "office": race_json.get("office") or "",
        "jurisdiction": race_json.get("jurisdiction") or "",
        "state": race_json.get("state") or "",
        "district": race_json.get("district") or "",
        "description": race_json.get("description") or "",
        "race_identity_context": seat_control,
        "candidates_json": json.dumps(_compact_candidates(race_json), indent=2, default=str),
        "polling_note": race_json.get("polling_note") or "",
        "polling_json": json.dumps(race_json.get("polling", []), indent=2, default=str),
        "market_signals_json": json.dumps(market_signals, indent=2, default=str),
    }


def _phase_name(ctx: PhaseContext, suffix: str = "") -> str:
    return f"{'update-' if ctx.is_update else ''}forecast{suffix}"


# --- the writer ---


def _consensus_for_prompt(consensus: Dict[str, Any]) -> Dict[str, Any]:
    extra = {}
    if consensus.get("candidate_probabilities"):
        extra = {
            "candidate_probabilities": consensus["candidate_probabilities"],
            "predicted_winner_name": consensus.get("predicted_winner_name"),
        }
    return {
        **extra,
        "party_probabilities": consensus["party_probabilities"],
        "rating": consensus["rating"],
        "predicted_winner_party": consensus["predicted_winner_party"],
        "confidence": consensus["confidence"],
        "margin_estimate": consensus["margin_estimate"],
        "panel_members": len(consensus["members"]),
        "largest_gap_between_members": consensus["panel_spread"],
        "member_key_considerations": [member.get("key_considerations") or [] for member in consensus["members"]],
    }


def _winner_name_for(name: Any, consensus: Dict[str, Any], race_json: Dict[str, Any]) -> Optional[str]:
    """Keep a named winner only when they belong to the consensus leader's party. A toss-up names nobody."""
    wanted = str(name or "").strip().casefold()
    if not wanted or consensus["rating"] == "tossup":
        return None
    for candidate in race_json.get("candidates", []):
        if not isinstance(candidate, dict) or candidate.get("withdrawn"):
            continue
        if str(candidate.get("name") or "").strip().casefold() == wanted:
            if normalize_party_label(candidate.get("party")) == consensus["leading_party"]:
                return candidate.get("name")
            return None
    return None


def _pinned_set_forecast(
    original: Callable[[Dict[str, Any]], str],
    consensus: Optional[Dict[str, Any]],
    race_json: Dict[str, Any],
    written: Dict[str, bool],
) -> Callable[[Dict[str, Any]], str]:
    """Wrap set_forecast so the writer supplies prose but the panel supplies every number."""

    def set_forecast(args: Dict[str, Any]) -> str:
        call_args = dict(args)
        if consensus:
            if call_args.get("rating") != consensus["rating"]:
                return (
                    f"ERROR: The panel consensus rating is {consensus['rating']}. Use it exactly, with the consensus "
                    "party_probabilities, and write the prose to match."
                )
            call_args["party_probabilities"] = consensus["party_probabilities"]
            call_args["win_probability"] = consensus["win_probability"]
            call_args["confidence"] = consensus["confidence"]
            call_args["predicted_winner_party"] = consensus["predicted_winner_party"]
            if "predicted_winner_name" in consensus:
                call_args["predicted_winner_name"] = consensus["predicted_winner_name"]
            else:
                call_args["predicted_winner_name"] = _winner_name_for(
                    call_args.get("predicted_winner_name"), consensus, race_json
                )
            if consensus["margin_estimate"] is not None:
                call_args["margin_estimate"] = consensus["margin_estimate"]
        result = original(call_args)
        if not str(result).startswith("ERROR"):
            written["ok"] = True
        return result

    return set_forecast


async def _write_forecast(
    ctx: PhaseContext,
    agent_loop: Callable,
    prompt: str,
    handlers: Dict[str, Any],
    consensus: Optional[Dict[str, Any]],
    writer_models: Sequence[str],
    phase_suffix: str = "",
) -> Optional[str]:
    """Run the writer, falling back through *writer_models*; return the model that wrote, or None."""
    for model in writer_models:
        written: Dict[str, bool] = {}
        tool_handlers = {
            **handlers,
            "set_forecast": _pinned_set_forecast(handlers["set_forecast"], consensus, ctx.race_json, written),
        }
        try:
            await agent_loop(
                FORECAST_SYSTEM,
                prompt,
                model=model,
                on_log=ctx.on_log,
                race_id=ctx.race_id,
                max_iterations=min(ctx.max_iterations, 4),
                phase_name=_phase_name(ctx, phase_suffix),
                max_tokens=WRITER_MAX_TOKENS,
                extra_tools=FORECAST_TOOLS + [READ_PROFILE_TOOL],
                extra_tool_handlers=tool_handlers,
                tools_mode=True,
                run_budget=ctx.run_budget,
                allow_search_tools=False,
                required_final_tool_name="set_forecast",
            )
        except Exception as exc:
            if is_control_flow_exception(exc):
                raise
            ctx.log("warning", f"  Forecast writer {model} failed: {exc}")
            continue
        if written:
            return model
        ctx.log("warning", f"  Forecast writer {model} finished without setting a forecast")
    return None


# --- the fact-check and its fallback ---


def _checked_forecast(forecast: Dict[str, Any], race_json: Dict[str, Any]) -> Dict[str, Any]:
    checked = {field: forecast.get(field) for field in (*_CHECKED_NUMBER_FIELDS, *_WRITTEN_TEXT_FIELDS)}
    party = same_party_contest(race_json)
    if party:
        # Without this, a 70% win_probability beside a 100% party probability reads as a contradiction.
        checked["note"] = (
            f"Every candidate is {party}, so party_probabilities is certain; win_probability is the predicted "
            "winner's chance of beating the other candidates."
        )
    return checked


async def _check_forecast_text(ctx: PhaseContext, agent_loop: Callable) -> List[str]:
    """Ask an independent model whether the forecast text contradicts the race. [] when it cannot run."""
    race_json = ctx.race_json
    forecast = race_json.get("forecast") or {}
    roster = [
        {"name": c.get("name"), "party": c.get("party"), "incumbent": bool(c.get("incumbent"))}
        for c in race_json.get("candidates", [])
        if isinstance(c, dict) and not c.get("withdrawn")
    ]
    prompt = FORECAST_CHECK_USER.format(
        current_date=datetime.now(timezone.utc).date().isoformat(),
        contest_stage=race_json.get("contest_stage") or "unknown",
        seat_control=seat_control_note(race_json),
        facts_block=forecast_facts_block(race_json),
        description=(race_json.get("description") or "")[:_MAX_CHECK_DESCRIPTION_CHARS],
        roster_json=json.dumps(roster, indent=2),
        polling_json=json.dumps((race_json.get("polling") or [])[:_MAX_CHECK_POLLS], indent=2, default=str),
        forecast_json=json.dumps(_checked_forecast(forecast, race_json), indent=2, default=str),
    )
    try:
        result = await agent_loop(
            FORECAST_CHECK_SYSTEM,
            prompt,
            model=SMALL_MODEL,
            on_log=ctx.on_log,
            race_id=ctx.race_id,
            max_iterations=2,
            phase_name=_phase_name(ctx, "-check"),
            max_tokens=CHECK_MAX_TOKENS,
            run_budget=ctx.run_budget,
            allow_search_tools=False,
        )
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        ctx.log("warning", f"  Forecast check unavailable: {exc}")
        return []
    issues = result.get("issues") if isinstance(result, dict) else None
    if not isinstance(issues, list):
        return []
    return [str(issue).strip() for issue in issues if str(issue).strip()][:_MAX_CHECK_ISSUES]


_RATING_LABELS = {
    "safe": "Safe",
    "likely": "Likely",
    "lean": "Lean",
    "tilt": "Tilt",
}
_RATING_PARTIES = {"d": "Democratic", "r": "Republican"}


def _rating_label(rating: Any) -> str:
    """Reader label for a rating: lean_d is "Lean Democratic", tossup is "Toss-up"."""
    value = str(rating or "").strip().lower()
    if value == "tossup":
        return "Toss-up"
    band, _, side = value.partition("_")
    if band in _RATING_LABELS and side in _RATING_PARTIES:
        return f"{_RATING_LABELS[band]} {_RATING_PARTIES[side]}"
    return "Unrated"


def _percent(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        return None
    pct = round(float(value) * 100)
    if pct >= 100:
        return ">99%"
    if pct <= 0:
        return "<1%"
    return f"{pct}%"


def deterministic_forecast_text(forecast: Dict[str, Any], race_json: Dict[str, Any]) -> Dict[str, Any]:
    """Forecast prose built only from the published numbers, used when the fact-check still objects after a revision."""
    rating = str(forecast.get("rating") or "")
    label = _rating_label(rating)
    probability = _percent(forecast.get("win_probability"))
    winner_name = str(forecast.get("predicted_winner_name") or "").strip()
    winner_party = str(forecast.get("predicted_winner_party") or "").strip()
    if winner_party.casefold() in {"toss-up", "tossup"}:
        winner_party = ""
    if winner_name and winner_party:
        leader = f"{winner_name} ({winner_party})"
    elif winner_name:
        leader = winner_name
    elif winner_party:
        leader = f"the {winner_party} candidate"
    else:
        leader = ""
    polls = head_to_head_poll_count(race_json)
    margin = forecast.get("margin_estimate")
    margin_text = ""
    if isinstance(margin, (int, float)) and not isinstance(margin, bool) and margin > 0 and rating != "tossup":
        margin_text = f", with an estimated margin of about {round(float(margin))} points"

    if rating == "tossup" or not leader:
        takeaway = "This race is rated a toss-up: neither side is clearly favored."
        rationale = "The forecast rates this race a toss-up."
        if rating != "tossup" and label != "Unrated":
            takeaway = f"This race is rated {label}."
            rationale = f"The forecast rates this race {label}."
    else:
        chance = f", with a {probability} chance of winning" if probability else ""
        takeaway = f"{leader[0].upper()}{leader[1:]} is favored{chance}."
        rated = f"rates this race {label} and " if label != "Unrated" else ""
        odds = probability or "better"
        rationale = f"The forecast {rated}gives {leader} a {odds} chance of winning{margin_text}."
    if polls:
        poll_line = (
            f"The estimate draws on {plural(polls, 'public poll')} with a head-to-head matchup between current candidates."
        )
    else:
        poll_line = (
            "No head-to-head public poll between the current candidates was available, so the estimate rests on "
            "non-polling evidence."
        )
    rationale = f"{rationale} {poll_line}"
    key_reasons: List[str] = []
    if label != "Unrated":
        key_reasons.append(
            f"Rating: {label}" + (f" ({leader}: {probability} chance of winning)." if leader and probability else ".")
        )
    elif leader and probability:
        key_reasons.append(f"Chance of winning: {leader}, {probability}.")
    key_reasons.append(f"Polling: {plural(polls, 'head-to-head poll')} of the current candidates.")
    members = forecast.get("panel") or []
    if isinstance(members, list) and members:
        key_reasons.append(f"Method: the median of {plural(len(members), 'independent model estimate')}.")
    uncertainty = "This is an estimate, not a certainty, and it can shift as new polls and information arrive."
    return {
        "takeaway": takeaway,
        "rationale": rationale,
        "key_reasons": key_reasons,
        "uncertainty": uncertainty,
        "based_on_poll_count": polls,
        # The writer's claims belong to the prose that failed its check.
        "evidence_lineage": None,
    }


def replace_unverified_forecast_text(race_json: Dict[str, Any]) -> bool:
    """Swap the forecast's prose for :func:`deterministic_forecast_text`. Returns whether it changed anything."""
    forecast = race_json.get("forecast")
    if not isinstance(forecast, dict) or not forecast.get("rating"):
        return False
    forecast.update(deterministic_forecast_text(forecast, race_json))
    return True


# --- the phase ---


async def _load_market_signals(ctx: PhaseContext) -> List[Dict[str, Any]]:
    """Kalshi prices for this race; best effort."""
    from . import fetch_kalshi_market_signals

    try:
        signals = await _await_with_run_budget(
            fetch_kalshi_market_signals(ctx.race_id),
            run_budget=ctx.run_budget,
            requested_timeout=10.0,
            operation="Kalshi market data fetch",
        )
        if signals:
            ctx.log("info", f"  Forecast: loaded {len(signals)} Kalshi market signal(s)")
        return signals
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        ctx.log("warning", f"  Forecast: Kalshi market signals unavailable: {exc}")
        return []


async def _panel_consensus(
    ctx: PhaseContext, agent_loop: Callable, prompt: str, same_party: Optional[str]
) -> tuple[Optional[Dict[str, Any]], bool]:
    """The numbers the forecast must use, and whether a stability guard held them. None when no member answered."""
    if same_party:
        ctx.log("info", f"  Forecast: every candidate is {same_party}; the panel estimates candidates, not parties")
        prompt += "\n\n" + FORECAST_PANEL_SAME_PARTY_NOTE.format(party=same_party)
    members = await run_forecast_panel(ctx, agent_loop, prompt, same_party=same_party)
    consensus = build_consensus(members, head_to_head_poll_count(ctx.race_json), same_party=same_party) if members else None
    if not consensus:
        ctx.log("warning", "  Forecast panel produced no estimates; the writer will set the numbers itself")
        return None, False
    ctx.log(
        "info",
        f"  Forecast panel: {len(members)}/{len(FORECAST_PANEL_MODELS)} members, consensus "
        f"{consensus['rating']} (largest gap {consensus['panel_spread']:.2f})",
    )
    if ctx.resume_partial:
        # A resumed run's "baseline" is its own checkpoint, whose polling may already include this run's new polls.
        return consensus, False
    stability_note = apply_stability_guard(consensus, ctx.baseline_forecast, ctx.baseline_forecast_evidence, ctx.race_json)
    hysteresis_note = apply_rating_hysteresis(consensus, ctx.baseline_forecast)
    for note in filter(None, (stability_note, hysteresis_note)):
        ctx.log("info", f"  Forecast {note}")
    return consensus, stability_note is not None


async def _write_checked_forecast(
    ctx: PhaseContext, agent_loop: Callable, prompt: str, consensus: Optional[Dict[str, Any]]
) -> tuple[str, List[str]]:
    """Write the forecast and fact-check it, with one revision. Returns the writer and the issues still open."""
    handlers = _make_editing_handlers(ctx.race_json, ctx.log)
    writer_models = list(dict.fromkeys([ctx.model, SMALL_MODEL]))
    writer = await _write_forecast(ctx, agent_loop, prompt, handlers, consensus, writer_models)
    if writer is None:
        raise RuntimeError(f"no forecast writer produced a forecast (tried {', '.join(writer_models)})")
    issues = await _check_forecast_text(ctx, agent_loop)
    if not issues:
        return writer, []

    ctx.log("warning", f"  Forecast check flagged {len(issues)} issue(s); revising once: {issues}")
    forecast = ctx.race_json.get("forecast") or {}
    # The flagged prose goes back too, so the revision corrects it instead of starting over.
    written = {field: forecast.get(field) for field in _WRITTEN_TEXT_FIELDS}
    revision_prompt = f"{prompt}\n\n" + FORECAST_REVISION_USER.format(
        previous_text_json=json.dumps(written, indent=2, default=str),
        issues="\n".join(f"- {issue}" for issue in issues),
    )
    # The -revision suffix keeps the revision's cost apart from the first draft's.
    if await _write_forecast(ctx, agent_loop, revision_prompt, handlers, consensus, [writer], phase_suffix="-revision"):
        issues = await _check_forecast_text(ctx, agent_loop)
    if not issues:
        ctx.log("info", "  Forecast text passed its fact-check after one revision")
    return writer, issues


def _record_method(forecast: Dict[str, Any], consensus: Optional[Dict[str, Any]], *, stabilized: bool) -> None:
    if not consensus:
        forecast["method"] = SINGLE_MODEL_METHOD
        forecast.pop("panel", None)
        forecast.pop("panel_spread", None)
        return
    forecast["method"] = STABILIZED_PANEL_METHOD if stabilized else PANEL_METHOD
    forecast["panel_spread"] = consensus["panel_spread"]
    forecast["panel"] = [
        {
            "model": member["model"],
            "party_probabilities": member["party_probabilities"],
            **(
                {"candidate_probabilities": member["candidate_probabilities"]} if member.get("candidate_probabilities") else {}
            ),
            "margin_estimate": member.get("margin_estimate"),
            "confidence": member.get("confidence", "unknown"),
        }
        for member in consensus["members"]
    ]


async def _make_forecast(ctx: PhaseContext) -> None:
    from . import _agent_loop

    race_json = ctx.race_json
    market_signals = await _load_market_signals(ctx)
    fields = _race_prompt_fields(race_json, ctx.race_id, market_signals)
    same_party = same_party_contest(race_json)
    consensus, stabilized = await _panel_consensus(ctx, _agent_loop, FORECAST_PANEL_USER.format(**fields), same_party)

    writer_prompt = FORECAST_USER.format(
        **fields,
        facts_block=forecast_facts_block(race_json),
        consensus_json=json.dumps(_consensus_for_prompt(consensus), indent=2) if consensus else "null",
    )
    if same_party:
        writer_prompt += "\n\n" + FORECAST_WRITER_SAME_PARTY_NOTE.format(party=same_party)
    writer, open_issues = await _write_checked_forecast(ctx, _agent_loop, writer_prompt, consensus)

    forecast = race_json["forecast"]
    forecast["model"] = writer
    forecast["market_signals"] = market_signals
    _record_method(forecast, consensus, stabilized=stabilized)
    if open_issues:
        _record_step_failure(
            race_json,
            "forecast",
            RunFailureReason.FORECAST_TEXT_UNVERIFIED,
            "; ".join(open_issues) + " (written explanation replaced with a plain summary of the numbers)",
        )
        if replace_unverified_forecast_text(race_json):
            ctx.log("warning", "  Forecast text failed its fact-check twice; published a plain summary of the numbers instead")


async def run_forecast_phase(ctx: PhaseContext) -> None:
    """Generate the race forecast. A failure is recorded, not raised, so the other phases still run."""
    if not ctx.step_enabled("forecast"):
        ctx.track("skip", "forecast")
        return

    ctx.track("start", "forecast")
    started = time.perf_counter()
    ctx.log("info", f"{ctx.prefix} 4b: Generating race forecast...")
    try:
        await _make_forecast(ctx)
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        ctx.log("warning", f"  Forecast phase failed: {exc}")
        _record_step_failure(ctx.race_json, "forecast", _classify_exception(exc), str(exc))
    duration_ms = int((time.perf_counter() - started) * 1000)
    ctx.track("complete", "forecast", duration_ms=duration_ms, race_json=ctx.race_json)
