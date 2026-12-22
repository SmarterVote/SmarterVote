"""Writes one cost and token record per pipeline run to Firestore; the races API reads and aggregates them."""

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from shared.config import FIRESTORE_METRICS_COLLECTION

logger = logging.getLogger("pipeline")

# Copied from ``agent_metrics``, with the value stored when a run did not report one.
_AGENT_METRIC_DEFAULTS: Dict[str, Any] = {
    "model": "",
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "total_tokens": 0,
    "estimated_usd": 0.0,
    "llm_cost_usd": None,
    "search_cost_usd": 0.0,
    "cost_usd": None,
    "cost_source": "estimated",
    "model_breakdown": {},
    "phase_breakdown": {},
    "page_fetches": 0,
    "fetched_chars": 0,
    "page_budget_blocked": 0,
    "duration_s": 0.0,
    "searlo_calls": 0,
    "search_budget_blocked": 0,
    "token_budget_nudges": 0,
    "segment_duration_s": 0.0,
}


class PipelineMetricsStore:
    """Firestore writer; without a configured project (local development) it only logs."""

    def __init__(self) -> None:
        self._client: Any = None
        project = os.getenv("FIRESTORE_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT")
        if not project:
            return
        try:
            from google.cloud import firestore

            self._client = firestore.AsyncClient(project=project)
        except Exception:
            logger.exception("Firestore init failed; pipeline metrics will not be stored")

    async def record_run(
        self,
        run_id: str,
        race_id: str,
        agent_metrics: Optional[Dict[str, Any]],
        status: str = "completed",
        candidate_count: int = 0,
        cheap_mode: bool = True,
        serper_calls: int = 0,
    ) -> None:
        """Store one run's record. Never raises: metrics must not fail a finished run."""
        metrics = agent_metrics or {}
        record = {
            **{field: metrics.get(field, default) for field, default in _AGENT_METRIC_DEFAULTS.items()},
            "run_id": run_id,
            "race_id": race_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "candidate_count": candidate_count,
            "cheap_mode": cheap_mode,
            "serper_calls": serper_calls,
            "search_calls": metrics.get("search_calls", serper_calls),
        }
        if self._client is None:
            logger.info("Pipeline metrics for run %s not stored: Firestore is not configured", run_id)
            return
        try:
            await self._client.collection(FIRESTORE_METRICS_COLLECTION).document(run_id).set(record)
        except Exception:
            logger.exception("Failed to write pipeline metrics to Firestore for run %s", run_id)


_store: Optional[PipelineMetricsStore] = None


def get_pipeline_metrics_store() -> PipelineMetricsStore:
    """Return (and lazily create) the process-level metrics store."""
    global _store
    if _store is None:
        _store = PipelineMetricsStore()
    return _store
