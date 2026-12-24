"""The per-run state every phase needs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from ..run_budget import RunBudget


@dataclass(frozen=True)
class PhaseContext:
    """Run state shared by every phase. Frozen, but phases edit the ``race_json`` dict in place by design."""

    race_json: Dict[str, Any]
    race_id: str

    model: str
    small_model: str

    on_log: Any
    log: Any
    max_iterations: int
    step_enabled: Any
    track: Any
    image_vision_model: str = ""
    run_budget: Optional[RunBudget] = None

    is_update: bool = False
    candidate_names: List[str] = field(default_factory=list)
    selected_name_set: Set[str] = field(default_factory=set)
    last_updated: str = ""
    max_candidates: Optional[int] = None
    target_no_info: bool = False
    refine_iters: int = 1
    resume_partial: bool = False
    continue_incomplete_work: bool = False
    #: The forecast the run started from and the evidence it read (``forecast.forecast_evidence_key``), captured before
    #: polling rewrites the polls. None for a fresh run.
    baseline_forecast: Optional[Dict[str, Any]] = None
    baseline_forecast_evidence: Any = None

    @property
    def prefix(self) -> str:
        """Log prefix distinguishing an update run from a fresh one."""
        return "Update Phase" if self.is_update else "Phase"
