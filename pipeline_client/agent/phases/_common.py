"""Helpers shared by the phase modules."""

import asyncio
import logging
from typing import Any, Dict, List

# Re-exported: the phase modules import these from here.
from shared.run_health import RunFailureReason  # noqa: F401
from shared.run_health import classify_exception as _classify_exception  # noqa: F401
from shared.run_health import detect_empty_finance_output as _detect_empty_finance_output  # noqa: F401
from shared.run_health import find_finance_gaps as _find_finance_gaps  # noqa: F401
from shared.run_health import record_step_failure as _record_step_failure  # noqa: F401

from ..phase_state import build_handoff_context as _build_handoff_context  # noqa: F401
from ..phase_state import completed_units as _pipeline_completed_units  # noqa: F401
from ..phase_state import issue_attempts as _pipeline_issue_attempts  # noqa: F401
from ..phase_state import issue_stance_is_complete as _issue_stance_is_complete  # noqa: F401
from ..phase_state import mark_unit_complete as _mark_pipeline_unit_complete  # noqa: F401
from ..phase_state import race_identity_context as _race_identity_context  # noqa: F401
from ..roster import candidate_name as _candidate_name  # noqa: F401
from ..run_budget import RunBudget, RunBudgetExceeded

logger = logging.getLogger("pipeline")


class PipelineWorkRemaining(RuntimeError):
    """Signal that durable work units remain and a continuation is required."""


async def _await_with_run_budget(
    awaitable: Any,
    *,
    run_budget: RunBudget | None,
    requested_timeout: float,
    operation: str,
) -> Any:
    """Bound phase-level network helpers that do not receive RunBudget directly."""
    if not run_budget:
        return await awaitable
    timeout = run_budget.bounded_timeout(requested_timeout, minimum_seconds=2.0, operation=operation)
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise RunBudgetExceeded(f"{operation} exceeded the remaining run budget") from exc


async def _await_advisory_with_run_budget(
    awaitable: Any,
    *,
    run_budget: RunBudget | None,
    requested_timeout: float,
    operation: str,
    log: Any,
    continuation: str,
) -> Any | None:
    """Run best-effort enrichment without treating its own timeout as deadline exhaustion."""
    try:
        return await _await_with_run_budget(
            awaitable,
            run_budget=run_budget,
            requested_timeout=requested_timeout,
            operation=operation,
        )
    except RunBudgetExceeded:
        if run_budget is None or run_budget.usable_seconds() < 30.0:
            raise
        log("warning", f"  {operation} timed out; {continuation}")
        return None
