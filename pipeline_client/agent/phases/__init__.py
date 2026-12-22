"""Phase orchestration: discovery, issues, finance, refinement, polling, forecast, iteration.

This module is also the monkeypatch seam. Phase modules import ``_agent_loop``, ``_candidate_source_hints``
and ``fetch_kalshi_market_signals`` with ``from . import <name>`` *inside* the calling function, so patching
``pipeline_client.agent.phases.<name>`` reaches all of them. Import anything else from its owning module.
"""

# --- the monkeypatch seam: patched as pipeline_client.agent.phases.<name> ---
from ..llm import _agent_loop
from ..market_data.kalshi import fetch_kalshi_market_signals

# --- the surface agent.py and tests import from this package ---
from ..review_flags import flagged_fields as _flagged_fields
from ..review_flags import has_actionable_flags as _has_actionable_flags
from ..selection import _candidate_source_hints, _scale_iterations, _select_target_candidates
from ._common import PipelineWorkRemaining
from .discovery import _remove_known_ineligible_candidates, _sanitize_roster
from .fresh_run import _run_fresh
from .issues import _research_issue_unit
from .iteration import _run_iteration_pass
from .shared_runner import _run_shared_phases
from .update_run import _run_update

__all__ = [
    "PipelineWorkRemaining",
    "_agent_loop",
    "_candidate_source_hints",
    "_flagged_fields",
    "_has_actionable_flags",
    "_remove_known_ineligible_candidates",
    "_research_issue_unit",
    "_run_fresh",
    "_run_iteration_pass",
    "_run_shared_phases",
    "_run_update",
    "_sanitize_roster",
    "_scale_iterations",
    "_select_target_candidates",
    "fetch_kalshi_market_signals",
]
