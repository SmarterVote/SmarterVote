"""The phase sequence common to fresh and update runs."""

from ..source_trace import trace_issue_sources
from .context import PhaseContext
from .finance import run_finance_phase
from .forecast import run_forecast_phase
from .image_resolution import run_image_resolution_phase
from .issues import run_issues_phase
from .polling import run_polling_phase
from .refinement import run_refinement_phase
from .results import run_results_phase
from .voter_resources import run_voter_resources_phase

#: Run order is load-bearing: issues and finance populate the fields refinement
#: cleans up, and forecast reads the polling that precedes it.
_PHASES = (
    run_image_resolution_phase,
    run_issues_phase,
    run_finance_phase,
    run_refinement_phase,
    run_polling_phase,
    run_forecast_phase,
    run_voter_resources_phase,
    run_results_phase,
)


async def _run_shared_phases(ctx: PhaseContext) -> None:
    """Run the shared phases in order, editing ``ctx.race_json`` in place. Each phase records its own skip."""
    for phase in _PHASES:
        await phase(ctx)
        if phase is run_issues_phase:
            trace_issue_sources(ctx.race_json, "after_issues", ctx.log)
        elif phase is run_refinement_phase:
            trace_issue_sources(ctx.race_json, "after_refinement", ctx.log)
