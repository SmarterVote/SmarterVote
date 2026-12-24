"""Phase orchestration: discovery, issues, finance, refinement, polling, forecast, iteration.

This module is also the monkeypatch seam. Phase modules import ``_agent_loop``, ``_candidate_source_hints``
and ``fetch_kalshi_market_signals`` with ``from . import <name>`` *inside* the calling function, so patching
``pipeline_client.agent.phases.<name>`` reaches all of them. Import anything else from its owning module.
"""

from ..llm import _agent_loop
from ..market_data.kalshi import fetch_kalshi_market_signals
from ..selection import _candidate_source_hints
from ._common import PipelineWorkRemaining

__all__ = [
    "PipelineWorkRemaining",
    "_agent_loop",
    "_candidate_source_hints",
    "fetch_kalshi_market_signals",
]
