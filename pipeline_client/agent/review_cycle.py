"""The review step and the iteration rounds that act on its flags."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from shared.pipeline_config import PipelineRuntimeConfig

from .normalize import settle_model_edits
from .phases.iteration import _run_iteration_pass
from .review import run_reviews
from .review_flags import flagged_fields, has_actionable_flags
from .review_grading import stamp_roster_fingerprint
from .review_packet import build_review_change_manifest, build_semantic_review_packet
from .run_budget import RunBudget

Review = Dict[str, Any]


@dataclass
class ReviewCycle:
    """One run's reviews: each re-review tells the reviewers what changed since the packet they last judged."""

    race_id: str
    baseline: Optional[Dict[str, Any]]
    model: str
    review_models: Dict[str, str]
    review_providers: List[str]
    cheap_mode: bool
    issues_step_ran: bool
    goal: Optional[str]
    max_iterations: int
    resume_partial: bool
    run_budget: Optional[RunBudget]
    on_log: Any
    log: Callable[[str, str], None]
    track: Callable[..., None]
    metrics: Dict[str, Any] = field(default_factory=dict)
    #: Whether this run produced reviews, rather than only carrying earlier ones.
    produced_reviews: bool = False
    _cache: Dict[str, Any] = field(default_factory=dict)
    _judged_packet: Optional[Dict[str, Any]] = None

    async def review(self, race_json: Dict[str, Any]) -> List[Review]:
        """The review step."""
        self.track("start", "review")
        started = time.perf_counter()
        self.log("info", f"Phase 4: Sending to review agents ({', '.join(self.review_providers)})...")
        reviews = await self._run_reviews(race_json, build_semantic_review_packet(race_json))
        self._log_reviews(reviews)
        self.track("complete", "review", duration_ms=_elapsed_ms(started), race_json=race_json)
        return reviews

    def resume(self, race_json: Dict[str, Any], carried_reviews: List[Review]) -> None:
        """Continue at iteration from reviews an earlier segment checkpointed."""
        self._judged_packet = build_semantic_review_packet(race_json)
        self.log("info", f"Resuming review iteration with {len(carried_reviews)} checkpointed review result(s)")
        self.track("skip", "review")

    async def iterate(self, race_json: Dict[str, Any], reviews: List[Review]) -> Dict[str, Any]:
        """Fix flagged problems and review again, until a cycle finds nothing to fix. Returns the profile to save.

        The first cycle acts on warnings and errors, later ones on errors only.
        """
        self.track("start", "iteration")
        started = time.perf_counter()
        config = PipelineRuntimeConfig.from_env()
        cycles = config.max_review_cycles
        iterations = max(int(self.max_iterations / cycles), config.iteration_min_iterations)
        for cycle in range(1, cycles + 1):
            min_severity = "warning" if cycle == 1 else "error"
            if not has_actionable_flags(reviews, min_severity=min_severity):
                if cycle == 1:
                    self.log("info", "  No actionable review flags; skipping iteration")
                    self.track("skip", "iteration")
                    return race_json
                self.log("info", f"  Cycle {cycle}: no remaining {min_severity}+ flags; done")
                break

            self.log("info", f"Phase 5 (cycle {cycle}/{cycles}): Iterating on review feedback...")
            flags_before = flagged_fields(reviews, min_severity=min_severity)
            improved = await _run_iteration_pass(
                self.race_id,
                race_json,
                reviews,
                model=self.model,
                on_log=self.on_log,
                on_progress=self._iteration_progress(cycle, cycles),
                max_iterations=iterations,
                resume_partial=self.resume_partial,
                unit_prefix=f"iteration:{cycle}",
                run_budget=self.run_budget,
            )
            if improved is None:
                race_json["pipeline_state"]["unresolved_review_flags"] = sorted(flags_before)
                self.log("warning", f"  Cycle {cycle}: iteration failed; stopping")
                break

            improved["generator"] = race_json["generator"]
            improved.setdefault("pipeline_state", race_json["pipeline_state"])
            race_json = improved
            settle_model_edits(race_json, self.baseline, self.log, cause="after iteration", trace_prefix=f"iteration_{cycle}_")
            packet = build_semantic_review_packet(race_json)
            self.log("info", f"  Cycle {cycle}: Re-running reviews...")
            reviews = await self._run_reviews(race_json, packet)

            # A flag that survives remediation usually means no editing tool can express the fix.
            unresolved = sorted(flags_before & flagged_fields(reviews, min_severity=min_severity))
            if unresolved:
                self.log(
                    "warning",
                    f"  Cycle {cycle}: {len(unresolved)} review flag(s) survived iteration: "
                    + ", ".join(unresolved[:5])
                    + (f" (+{len(unresolved) - 5} more)" if len(unresolved) > 5 else ""),
                )
            race_json["pipeline_state"]["unresolved_review_flags"] = unresolved
            self._log_reviews(reviews)
        self.track("complete", "iteration", duration_ms=_elapsed_ms(started), race_json=race_json)
        return race_json

    async def _run_reviews(self, race_json: Dict[str, Any], packet: Dict[str, Any]) -> List[Review]:
        reviews = await run_reviews(
            self.race_id,
            race_json,
            on_log=self.on_log,
            cheap_mode=self.cheap_mode,
            review_models=self.review_models,
            review_providers=self.review_providers,
            change_manifest=build_review_change_manifest(self._judged_packet, packet),
            semantic_packet=packet,
            metrics_sink=self.metrics,
            review_cache=self._cache,
            run_budget=self.run_budget,
            issues_step_ran=self.issues_step_ran,
            goal=self.goal,
        )
        self._judged_packet = packet
        self.produced_reviews = True
        race_json["reviews"] = reviews
        stamp_roster_fingerprint(reviews, race_json)
        return reviews

    def _iteration_progress(self, cycle: int, cycles: int) -> Callable[[int, str, Dict[str, Any]], None]:
        def on_progress(pct: int, message: str, race_json: Dict[str, Any]) -> None:
            overall = int(((cycle - 1) + pct / 100) / cycles * 100)
            self.track("progress", "iteration", pct=overall, message=message, race_json=race_json)

        return on_progress

    def _log_reviews(self, reviews: List[Review]) -> None:
        for review in reviews:
            verdict, score, flags = review.get("verdict", "?"), review.get("score", "?"), review.get("flags", [])
            self.log("info", f"  {review.get('model', 'unknown')}: {verdict} (score {score}/100, {len(flags)} flags)")
            if review.get("summary"):
                self.log("info", f"    -> {review['summary']}")


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
