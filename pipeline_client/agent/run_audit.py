"""Notes attached to a finished run that make later data-quality audits faster. They gate nothing."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from shared.neutrality import find_loaded_language, iter_site_voice_text

from .cost import unobserved_citations
from .phases.forecast import STABILIZED_PANEL_METHOD
from .roster import candidate_name

_FORECAST_HEADLINE_FIELDS = ("predicted_winner_name", "predicted_winner_party", "rating", "confidence")


def _roster_names(race_json: Any) -> set[str]:
    candidates = race_json.get("candidates") or [] if isinstance(race_json, dict) else []
    return {name for candidate in candidates if (name := candidate_name(candidate))}


def _candidate_changes(before: Any, after: Dict[str, Any]) -> List[str]:
    before_names, after_names = _roster_names(before), _roster_names(after)
    changes = [f"Added candidate: {name}" for name in sorted(after_names - before_names)]
    changes += [f"Removed candidate: {name}" for name in sorted(before_names - after_names)]
    return changes or ["No roster membership changes detected."]


def _roster_sources(race_json: Dict[str, Any]) -> tuple[str, List[str]]:
    """A summary of the roster evidence, and the candidates that have none."""
    counts: Counter[str] = Counter()
    missing: List[str] = []
    for candidate in race_json.get("candidates", []):
        if not isinstance(candidate, dict):
            continue
        sources = candidate.get("roster_sources")
        if not isinstance(sources, list) or not sources:
            missing.append(str(candidate.get("name") or "Unnamed candidate"))
            continue
        counts.update(str(source.get("type") or "other") for source in sources if isinstance(source, dict))
    if not counts:
        return "No candidate roster source evidence captured.", missing
    parts = ", ".join(f"{count} {source_type}" for source_type, count in sorted(counts.items()))
    return f"Roster evidence captured from {parts} source(s).", missing


def _forecast_changes(before: Any, after: Any, step_failures: Any) -> List[str]:
    changes: List[str] = []
    if isinstance(before, dict) and isinstance(after, dict):
        changes += [
            f"{key}: {before.get(key)!r} -> {after.get(key)!r}"
            for key in _FORECAST_HEADLINE_FIELDS
            if before.get(key) != after.get(key)
        ]
    elif not before and isinstance(after, dict):
        changes.append("Forecast added.")
    elif before and not after:
        changes.append("Forecast removed.")
    if isinstance(after, dict) and after.get("method") == STABILIZED_PANEL_METHOD:
        changes.append(
            "Stability guard applied: polls, roster and contest stage were unchanged since the baseline forecast "
            "(or every added poll ran against the panel's move), so the move in win probability was capped."
        )
    if any(
        isinstance(failure, dict) and failure.get("reason") == "forecast_text_unverified" for failure in step_failures or []
    ):
        changes.append(
            "Forecast text did not pass its fact-check after one revision; the written explanation is a plain "
            "summary of the numbers."
        )
    return changes or ["No forecast headline changes detected."]


def _still_loaded_wording(race_json: Dict[str, Any], fields: Any) -> List[str]:
    """Refinement's unfixed must-fix fields, re-linted because later phases may have fixed them."""
    if not fields:
        return []
    current = dict(iter_site_voice_text(race_json))
    unfixed: List[str] = []
    for field in fields:
        hits = find_loaded_language(current.get(field))
        if hits:
            unfixed.append(f"{field}: " + ", ".join(dict.fromkeys(f'"{hit["match"]}"' for hit in hits)))
    return unfixed


def build_run_audit(baseline: Optional[Dict[str, Any]], race_json: Dict[str, Any]) -> Dict[str, Any]:
    """Compare the finished *race_json* with the *baseline* the run started from."""
    pipeline_state = race_json.get("pipeline_state")
    state = pipeline_state if isinstance(pipeline_state, dict) else {}
    contest_stage = str(race_json.get("contest_stage") or "unknown")
    roster_source_summary, missing_sources = _roster_sources(race_json)
    forecast = race_json.get("forecast")

    uncertainty: List[str] = []
    if contest_stage == "unknown":
        uncertainty.append("Contest stage is still unknown.")
    if isinstance(forecast, dict) and forecast.get("uncertainty"):
        uncertainty.append(str(forecast["uncertainty"]))
    if missing_sources:
        uncertainty.append("Candidate roster source evidence missing for: " + ", ".join(missing_sources[:8]))

    attention: List[str] = []
    if state.get("complete") is False:
        attention.append("Pipeline state is incomplete.")
    grade = race_json.get("validation_grade")
    if isinstance(grade, dict) and grade.get("passed") is False:
        attention.append(f"Validation grade did not pass: {grade.get('grade')}.")
    if not race_json.get("candidates"):
        attention.append("No candidates are present.")
    if missing_sources:
        attention.append("Some candidates lack explicit roster source evidence.")
    unobserved = unobserved_citations()
    if unobserved:
        attention.append(
            f"{len(unobserved)} issue stance citation(s) were never fetched or seen in search results this run "
            "(possible fabricated or injected URL): " + "; ".join(unobserved[:5])
        )
    neutrality_unfixed = _still_loaded_wording(race_json, state.get("neutrality_unfixed"))
    if neutrality_unfixed:
        attention.append(
            f"{len(neutrality_unfixed)} field(s) still use loaded wording in the site's own voice after refinement: "
            + "; ".join(neutrality_unfixed[:5])
        )

    return {
        "contest_stage": contest_stage,
        "roster_source_summary": roster_source_summary,
        "candidate_changes": _candidate_changes(baseline, race_json),
        "forecast_changes": _forecast_changes(
            baseline.get("forecast") if isinstance(baseline, dict) else None, forecast, state.get("step_failures")
        ),
        "remaining_uncertainty": uncertainty,
        "publish_attention": attention,
        "neutrality_unfixed": neutrality_unfixed,
    }
