"""Entry point of the candidate research agent: ``run_agent`` runs the phases in ``phases/`` for one race."""

import copy
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from shared.election_results import post_election_frozen_steps
from shared.models import RaceJSON
from shared.pipeline_config import DEFAULT_UPDATE_PIPELINE_STEPS, FULL_PIPELINE_STEPS, REVIEW_PROVIDERS
from shared.race_cleanup import cleanup_race_data, validate_forecast_evidence
from shared.run_health import clear_step_failures, compute_run_health_verdict

from .ballotpedia import default_ballotpedia_race_url
from .cost import _cost_ctx, run_metrics, start_run_costs
from .errors import is_control_flow_exception
from .model_registry import resolve_run_models
from .normalize import normalize_schema_fields, settle_model_edits
from .phases.discovery import _sanitize_roster
from .phases.fresh_run import _run_fresh
from .phases.update_run import _run_update
from .review import review_quorum
from .review_cycle import ReviewCycle
from .review_grading import compute_validation_grade, invalidate_stale_reviews
from .roster import candidate_name, is_placeholder_name
from .run_audit import build_run_audit
from .run_budget import RunBudget
from .source_trace import trace_issue_sources
from .utils import make_logger

logger = logging.getLogger("pipeline")

Log = Callable[[str, str], None]


def _load_existing(race_id: str, *, baseline_source: str = "latest") -> Optional[Dict[str, Any]]:
    """Load the local RaceJSON, if any (drafts first, then published).

    ``baseline_source="published"`` ignores drafts, matching the GCS loader.
    """
    base = Path(__file__).resolve().parents[2] / "data"
    subdirs = ("published",) if baseline_source == "published" else ("drafts", "published")
    for subdir in subdirs:
        path = base / subdir / f"{race_id}.json"
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                return json.load(f)
    return None


def _clear_stale_iteration_checkpoints(race_json: Dict[str, Any]) -> None:
    """Drop an older run's iteration checkpoints at the start of a new run.

    Clearing them in the iteration phase is too late: a run that hands off first would treat them as its own.
    """
    pipeline_state = race_json.get("pipeline_state")
    if not isinstance(pipeline_state, dict):
        return
    completed_units = pipeline_state.get("completed_units")
    if not isinstance(completed_units, list):
        return
    pipeline_state["completed_units"] = [
        unit for unit in completed_units if not (isinstance(unit, str) and unit.startswith("iteration:"))
    ]


def _select_steps(enabled_steps: Optional[List[str]], existing_data: Optional[Dict[str, Any]], log: Log) -> set[str]:
    if enabled_steps is not None:
        steps = set(enabled_steps)
    elif existing_data:
        steps = set(DEFAULT_UPDATE_PIPELINE_STEPS)
        log("info", "Using low-cost update steps; issue research and review are opt-in")
    else:
        steps = set(FULL_PIPELINE_STEPS)

    # After polls close, the roster, polling and forecast are the record the
    # results are read against. Discovery would also remove losers outright.
    frozen = steps & post_election_frozen_steps(existing_data) if isinstance(existing_data, dict) else set()
    if frozen:
        log("warning", f"Polls have closed; skipping frozen steps: {sorted(frozen)}")
    return steps - frozen


def _make_tracker(step_tracker: Optional[Dict[str, Any]]) -> Callable[..., None]:
    """Wrap the caller's step callbacks: only a stop (cancel, handoff, budget) may leave them."""

    def track(action: str, step: str, **kwargs: Any) -> None:
        if not step_tracker or action not in step_tracker:
            return
        try:
            step_tracker[action](step, **kwargs)
        except Exception as exc:
            if is_control_flow_exception(exc):
                raise
            logger.debug("Step tracker callback '%s' for '%s' failed: %s", action, step, exc)

    return track


def _set_race_defaults(race_json: Dict[str, Any], race_id: str) -> None:
    race_json.setdefault("id", race_id)
    race_json.setdefault("contest_stage", "unknown")
    if not race_json.get("ballotpedia_url"):
        default_url = default_ballotpedia_race_url(race_id)
        if default_url:
            race_json["ballotpedia_url"] = default_url
    race_json.setdefault("reviews", [])
    race_json.setdefault("validation_grade", None)
    pipeline_state = race_json.setdefault("pipeline_state", {})
    pipeline_state.setdefault("complete", True)
    for key in ("remaining_candidates", "remaining_steps", "completed_units", "skipped_units"):
        pipeline_state.setdefault(key, [])


def _should_review(race_json: Dict[str, Any], steps: set[str], log: Log) -> bool:
    """Whether this run reviews: the review step, or a continuation that resumes at iteration."""
    if "review" not in steps and not ("iteration" in steps and race_json["reviews"]):
        return False
    unfinished = [step for step in race_json["pipeline_state"]["remaining_steps"] if step not in {"review", "iteration"}]
    if unfinished:
        log("warning", "Final review blocked because required pipeline work remains: " + ", ".join(unfinished))
    return not unfinished


def _grade(race_json: Dict[str, Any], *, min_reviews: int = 1) -> Optional[Dict[str, Any]]:
    reviews = race_json.get("reviews")
    return compute_validation_grade(reviews, race_json, min_reviews=min_reviews) if reviews else None


def _retire_stale_reviews(race_json: Dict[str, Any], baseline: Optional[Dict[str, Any]], log: Log) -> None:
    """Mark carried reviews of a roster this run replaced, and regrade without them, before anything reads the grade."""
    stale = invalidate_stale_reviews(race_json, baseline_race_json=baseline)
    if stale:
        log(
            "warning",
            f"{stale} carried review(s) judged a roster this run replaced; "
            "their positional flags are marked stale, and the grade cannot pass on stale reviews alone",
        )
        race_json["validation_grade"] = _grade(race_json)


def _update_pipeline_state(race_json: Dict[str, Any], steps: set[str], *, reviewing: bool) -> None:
    """Record whether work remains. Changed research needs a review; maintenance steps keep an earlier pass."""
    state = race_json["pipeline_state"]
    if reviewing:
        state.update(complete=True, remaining_candidates=[], remaining_steps=[])
    elif steps & {"issues", "refinement", "iteration"}:
        state["complete"] = False
        if "review" not in state["remaining_steps"]:
            state["remaining_steps"].append("review")
    elif steps & {"polling", "forecast", "voter_resources", "results"}:
        grade = race_json.get("validation_grade")
        if not isinstance(grade, dict):
            grade = _grade(race_json) or {}
        if grade.get("passed") is True and race_json.get("reviews"):
            state["remaining_steps"] = [step for step in state["remaining_steps"] if step != "review"]
            state["complete"] = not state["remaining_steps"] and not state.get("remaining_candidates")


def _clean_up(race_json: Dict[str, Any], before_review: Dict[str, int], log: Log) -> None:
    """Deterministic cleanup after all model edits, reported together with the pass made before review.

    It also carries polling, market and finance URLs into the forecast, so it must precede the evidence gate.
    """
    report = {key: count + before_review.get(key, 0) for key, count in cleanup_race_data(race_json).items()}
    race_json["pipeline_state"]["deterministic_cleanup"] = report
    if any(report.values()):
        log(
            "info",
            "Deterministic cleanup applied "
            f"({report['text_changes']} text, "
            f"{report['source_duplicates_removed']} duplicate sources, "
            f"{report['forecast_sources_added']} forecast sources)",
        )
    validate_forecast_evidence(race_json)


def _record_run_health(race_json: Dict[str, Any], log: Log, *, reviewing: bool) -> None:
    """``pipeline_state.complete`` says the steps ran; this says whether they produced usable data."""
    health = compute_run_health_verdict(race_json, should_review=reviewing, validation_grade=race_json["validation_grade"])
    race_json["run_health"] = health.model_dump(mode="json")
    if not health.passed:
        reasons = ", ".join(reason.value for reason in health.reasons) or "none"
        log("warning", f"Run health verdict: {health.status.value} (reasons: {reasons})")


def _refuse_unusable_output(race_json: Dict[str, Any], race_id: str) -> None:
    candidates = race_json.get("candidates")
    if not isinstance(candidates, list):
        raise ValueError(
            f"Agent output for '{race_id}' has no 'candidates'; looks like a partial "
            f"LLM response was returned instead of the full race profile. "
            f"Top-level keys present: {list(race_json.keys())}. Re-queue the race to retry."
        )
    names = [candidate_name(candidate) for candidate in candidates]
    if names and all(is_placeholder_name(name) for name in names):
        raise ValueError(
            f"Agent output for '{race_id}' only contains placeholder candidate names: {names}. "
            "Refusing to save a draft that cannot identify any real candidate."
        )


def _final_schema_check(race_json: Dict[str, Any], log: Log) -> None:
    """Normalize once more and log any schema error; it never fails the run."""
    try:
        _sanitize_roster(race_json, log)
        normalize_schema_fields(race_json, log)
        trace_issue_sources(race_json, "final_after_normalize_schema_fields", log)
        RaceJSON.model_validate(race_json)
        log("info", "Schema validation passed; output conforms to RaceJSON v0.3")
    except Exception as exc:
        log("warning", f"Schema validation warnings (non-fatal): {exc}")


async def run_agent(
    race_id: str,
    *,
    on_log: Any | None = None,
    cheap_mode: bool = True,
    max_iterations: int = 20,
    existing_data: Optional[Dict[str, Any]] = None,
    research_model: Optional[str] = None,
    review_models: Optional[Mapping[str, Optional[str]]] = None,
    model_profile: Optional[str] = None,
    model_overrides: Optional[Dict[str, str]] = None,
    review_providers: Optional[List[str]] = None,
    enabled_steps: Optional[List[str]] = None,
    step_tracker: Optional[Dict[str, Any]] = None,
    max_candidates: Optional[int] = None,
    target_no_info: bool = False,
    candidate_names: Optional[List[str]] = None,
    goal: Optional[str] = None,
    allow_fast_no_change: bool = False,
    resume_partial: bool = False,
    continue_incomplete_work: bool = False,
    reject_empty_candidates: bool = False,
    prior_agent_metrics: Optional[Dict[str, Any]] = None,
    run_budget: RunBudget | None = None,
) -> Dict[str, Any]:
    """Run the enabled research phases for *race_id* and return the updated RaceJSON.

    ``cheap_mode`` picks the ``default`` model profile instead of ``premium``; ``research_model`` and
    ``review_models`` override single roles.

    ``existing_data`` is the profile to update. None looks in the local ``data/`` directories; an empty dict forces a
    fresh run.

    ``enabled_steps`` holds PipelineStep names; None runs every step, an empty list none. ``step_tracker`` receives
    the ``start``, ``complete``, ``skip`` and ``progress`` callbacks.

    ``max_candidates``, ``target_no_info`` and ``candidate_names`` limit whose issues are researched.

    ``resume_partial`` skips stances already stored, for continuations. ``allow_fast_no_change`` lets update phases
    stop after one current search finds no material change.
    """
    models = resolve_run_models(
        {"model_profile": model_profile, "model_overrides": model_overrides or {}},
        cheap_mode=cheap_mode,
        research_model=research_model,
        review_models=review_models,
    )
    model, small_model, profile = models["primary"], models["small"], models["profile"]
    seat_models = {provider: models[f"review_{provider}"] for provider in REVIEW_PROVIDERS}
    seats = [seat for seat in (REVIEW_PROVIDERS if review_providers is None else review_providers) if seat in seat_models]
    log = make_logger(on_log)
    track = _make_tracker(step_tracker)
    started = time.perf_counter()
    costs, cost_token = start_run_costs(prior_agent_metrics)

    # --- What the run starts from, and which steps it takes ---
    if existing_data is None:
        existing_data = _load_existing(race_id)
    baseline = copy.deepcopy(existing_data) if isinstance(existing_data, dict) else None
    steps = _select_steps(enabled_steps, existing_data, log)
    if isinstance(existing_data, dict):
        # Health describes the latest attempt: each step taken now proves itself again.
        clear_step_failures(existing_data, steps)
        if not resume_partial and "iteration" in steps:
            _clear_stale_iteration_checkpoints(existing_data)

    # --- Research ---
    mode = f"Update mode for {race_id}" if existing_data else f"New research for {race_id}"
    log("info", f"{mode} (profile={profile}, model={model}, small_model={small_model})")
    if goal:
        log("info", f"Run goal: {goal}")
    phase_options: Dict[str, Any] = {
        "model": model,
        "small_model": small_model,
        "image_vision_model": models["image_vision"],
        "on_log": on_log,
        "max_iterations": max_iterations,
        "step_enabled": steps.__contains__,
        "track": track,
        "max_candidates": max_candidates,
        "target_no_info": target_no_info,
        "target_candidate_names": candidate_names,
        "goal": goal,
        "resume_partial": resume_partial,
        "continue_incomplete_work": continue_incomplete_work,
        "run_budget": run_budget,
    }
    if existing_data:
        race_json = await _run_update(
            race_id,
            existing_data,
            roster_model=models.get("roster") or model,
            allow_fast_no_change=allow_fast_no_change,
            **phase_options,
        )
    else:
        race_json = await _run_fresh(race_id, **phase_options)
    if isinstance(race_json.get("race_json"), dict):
        log("warning", "LLM wrapped output in 'race_json' key; unwrapping")
        race_json = race_json["race_json"]

    # --- Settle the profile before anyone judges it ---
    _set_race_defaults(race_json, race_id)
    reviewing = _should_review(race_json, steps, log)
    carried_reviews = copy.deepcopy(race_json["reviews"])
    race_json["generator"] = list(dict.fromkeys([model, small_model, *(seat_models[seat] for seat in seats if reviewing)]))
    settle_model_edits(race_json, baseline, log, cause="omitted by the update")
    _retire_stale_reviews(race_json, baseline, log)
    _update_pipeline_state(race_json, steps, reviewing=reviewing)
    if reject_empty_candidates and reviewing and not race_json.get("candidates"):
        raise ValueError(
            f"Agent discovery for '{race_id}' returned no candidates. "
            "Stopping before review to avoid spending on an empty profile."
        )

    # --- Review and iteration ---
    cycle = ReviewCycle(
        race_id=race_id,
        baseline=baseline,
        model=model,
        review_models=seat_models,
        review_providers=seats,
        cheap_mode=cheap_mode,
        issues_step_ran="issues" in steps,
        goal=goal,
        max_iterations=max_iterations,
        resume_partial=resume_partial,
        run_budget=run_budget,
        on_log=on_log,
        log=log,
        track=track,
    )
    cleaned_before_review: Dict[str, int] = {}
    if reviewing:
        race_json["pipeline_state"].pop("unresolved_review_flags", None)
        # Reviewers must judge the object that will be saved.
        cleaned_before_review = cleanup_race_data(race_json)
        if "review" in steps:
            reviews = await cycle.review(race_json)
        else:
            cycle.metrics = copy.deepcopy((race_json.get("agent_metrics") or {}).get("review", {}))
            reviews = carried_reviews
            cycle.resume(race_json, reviews)
    else:
        track("skip", "review")
    if reviewing and "iteration" in steps:
        race_json = await cycle.iterate(race_json, reviews)
    else:
        track("skip", "iteration")

    # --- Grade, audit and account for the result ---
    _clean_up(race_json, cleaned_before_review, log)
    # The quorum applies only to reviews this run produced, so a refresh never flips a published race's pass state.
    race_json["validation_grade"] = _grade(race_json, min_reviews=review_quorum(seats) if cycle.produced_reviews else 1)
    race_json["run_audit"] = build_run_audit(baseline, race_json)
    _record_run_health(race_json, log, reviewing=reviewing)

    elapsed = time.perf_counter() - started
    # Not in a ``finally``: after a failed run the queue processor reads its spend from this context.
    _cost_ctx.reset(cost_token)
    metrics = run_metrics(costs, model=model, profile=profile, elapsed=elapsed)
    if reviewing:
        metrics["review"] = cycle.metrics
    race_json["agent_metrics"] = metrics
    billed = metrics["cost_usd"] is not None
    log(
        "info",
        f"Agent finished in {elapsed:.1f}s; "
        f"${metrics['cost_usd'] if billed else metrics['estimated_usd']:.6f} {'provider billed' if billed else 'estimated'} "
        f"({metrics['prompt_tokens']:,} in + {metrics['completion_tokens']:,} out = {metrics['total_tokens']:,} tokens)",
    )

    _refuse_unusable_output(race_json, race_id)
    _final_schema_check(race_json, log)
    return race_json
