"""Run one leased queue item to its end, for both the Cloud Run Job and the local Docker worker."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pipeline_client.agent.run_budget import RunBudgetExceeded
from pipeline_client.backend.artifacts import save_run_artifact
from pipeline_client.backend.leases import release_item, renewed_lease, update_leased_item
from pipeline_client.backend.run_records import claim_race, failed_run_health, finish_run, release_race, start_run
from shared.config import (
    FIRESTORE_QUEUE_COLLECTION,
    FIRESTORE_RUNS_COLLECTION,
    GCS_CHECKPOINTS_PREFIX,
    GCS_DRAFTS_PREFIX,
    OFFICIAL_QUEUE_KIND,
)
from shared.race_catalog import build_race_summary_fields, build_versioned_catalog_fields
from shared.run_health import RunFailureReason, RunHealthStatus, classify_exception

logger = logging.getLogger("pipeline_worker")

WORKER_DEADLINE_SECONDS = max(3600, int(os.getenv("WORKER_DEADLINE_SECONDS", str(24 * 3600))))
# A Cloud Run Job task is killed at its timeout (infra/pipeline-job.tf), so those runs stop early enough to
# record how they ended.
_PROCESS_STARTED_AT = time.time()
_CLOUD_RUN_DEFAULT_TASK_TIMEOUT_SECONDS = 12 * 3600
_CLOUD_RUN_DEADLINE_BUFFER_SECONDS = max(60, int(os.getenv("WORKER_DEADLINE_BUFFER_SECONDS", "1800")))
_MAX_HANDOFFS = max(1, int(os.getenv("WORKER_MAX_HANDOFFS", "50")))


def _parse_duration_seconds(raw: Optional[str]) -> Optional[int]:
    """Parse ``"43200"`` or ``"43200s"`` (Cloud Run's duration format) into seconds."""
    try:
        seconds = int(float((raw or "").strip().lower().removesuffix("s")))
    except ValueError:
        return None
    return seconds if seconds > 0 else None


def hard_deadline_at(runner: str) -> Optional[float]:
    """When this process must be done, or None. Only Cloud Run Job executions have a platform timeout."""
    if runner != "cloud_run" and not os.getenv("CLOUD_RUN_JOB"):
        return None
    timeout = _parse_duration_seconds(os.getenv("WORKER_TASK_TIMEOUT_SECONDS")) or _CLOUD_RUN_DEFAULT_TASK_TIMEOUT_SECONDS
    return _PROCESS_STARTED_AT + max(timeout // 2, timeout - _CLOUD_RUN_DEADLINE_BUFFER_SECONDS)


def load_gcs_json(gcs: Any, bucket_name: str, path: str) -> Optional[Dict[str, Any]]:
    """Read ``path`` or a full ``gs://`` URL; None when it is missing or unreadable."""
    if gcs is None:
        return None
    try:
        if path.startswith("gs://"):
            bucket_name, _, path = path.removeprefix("gs://").partition("/")
        blob = gcs.bucket(bucket_name).blob(path)
        return json.loads(blob.download_as_text()) if blob.exists() else None
    except Exception as exc:
        logger.warning("Failed to load GCS JSON %s: %s", path, exc)
        return None


def _reportable_health_reason(run_health: Any) -> Optional[str]:
    """The reason to give the worker, or None when healthy.

    A provider auth failure comes first: it is the one the worker acts on, and it causes the others.
    """
    if not isinstance(run_health, dict) or run_health.get("status") == RunHealthStatus.HEALTHY.value:
        return None
    reasons = [reason for reason in (run_health.get("reasons") or []) if isinstance(reason, str) and reason]
    if RunFailureReason.PROVIDER_AUTH_FAILURE.value in reasons:
        return RunFailureReason.PROVIDER_AUTH_FAILURE.value
    return reasons[0] if reasons else None


async def _record_unfinished_metrics(job: _Job, status: str, exc: Exception, duration_s: float) -> None:
    """Record what a cancelled or failed run spent; ``run_agent`` only totals the runs it finishes."""
    from pipeline_client.agent.cost import _cost_ctx
    from pipeline_client.backend.pipeline_metrics import get_pipeline_metrics_store

    try:
        metrics = getattr(exc, "pipeline_agent_metrics", None)
        metrics = dict(metrics) if isinstance(metrics, dict) else _metrics_from_cost_ctx(job.options, duration_s)
        metrics.setdefault("serper_calls", int(metrics.get("search_calls", 0) or 0))
        await get_pipeline_metrics_store().record_run(
            job.run_id,
            job.race_id,
            metrics,
            status,
            cheap_mode=bool(job.options.get("cheap_mode", True)),
            serper_calls=metrics["serper_calls"],
        )
        _cost_ctx.set(None)
    except Exception:
        logger.warning("Failed to record metrics for %s run %s", status, job.run_id, exc_info=True)


def _metrics_from_cost_ctx(options: Dict[str, Any], duration_s: float) -> Dict[str, Any]:
    from pipeline_client.agent.cost import _cost_ctx, estimate_cost, search_cost_usd

    acc = _cost_ctx.get() or {}

    def count(key: str) -> int:
        return int(acc.get(key, 0) or 0)

    breakdown = acc.get("model_breakdown", {})
    estimated_usd = sum(
        estimate_cost(model, counts.get("prompt_tokens", 0), counts.get("completion_tokens", 0))
        for model, counts in breakdown.items()
    )
    search_usd = search_cost_usd(acc.get("serper_calls"), acc.get("searlo_calls"))
    llm_usd = float(acc.get("provider_cost_usd", 0.0) or 0.0)
    has_exact_cost = count("priced_calls") > 0 and count("unpriced_calls") == 0
    return {
        "model": options.get("research_model", ""),
        "model_profile": options.get("model_profile"),
        "prompt_tokens": count("prompt_tokens"),
        "completion_tokens": count("completion_tokens"),
        "total_tokens": count("prompt_tokens") + count("completion_tokens"),
        "llm_cost_usd": llm_usd if has_exact_cost else None,
        "search_cost_usd": search_usd,
        "cost_usd": llm_usd + search_usd if has_exact_cost else None,
        "cost_source": "provider" if has_exact_cost else "estimated",
        "estimated_usd": estimated_usd + search_usd,
        "model_breakdown": breakdown,
        "phase_breakdown": acc.get("phase_breakdown", {}),
        "page_fetches": count("page_fetches"),
        "fetched_chars": count("fetched_chars"),
        "page_budget_blocked": count("page_budget_blocked"),
        "duration_s": round(duration_s, 1),
        "serper_calls": count("serper_calls"),
    }


@dataclass
class _Job:
    """One leased race item. ``options`` is replaced when the run hands off to its next pass."""

    db: Any
    gcs: Any
    bucket: str
    item_id: str
    item_ref: Any
    lease_owner: str
    race_id: str
    run_id: str
    runner: str
    options: Dict[str, Any]

    def release(self, status: str, **fields: Any) -> Any:
        return release_item(self.db, self.item_ref, self.lease_owner, status, **fields)

    def release_race(self, status: str) -> None:
        catalog = None
        if status == "completed":
            draft = load_gcs_json(self.gcs, self.bucket, f"{GCS_DRAFTS_PREFIX}/{self.race_id}.json")
            if isinstance(draft, dict):
                catalog = {
                    **build_race_summary_fields(self.race_id, draft),
                    **build_versioned_catalog_fields("draft", draft),
                    "draft_updated_at": draft.get("updated_utc"),
                }
        release_race(self.db, self.race_id, self.run_id, status, catalog)

    async def finish(self, status: str, run_health: Any = None, **fields: Any) -> str:
        """Close the item, its run and its race; returns the status recorded, or ``lost``."""
        outcome = await self.release(status, **fields)
        if outcome == "lost":
            return outcome
        if outcome in ("missing", "cancelled") and status != "cancelled":
            status, fields = "cancelled", {}
            run_health = failed_run_health(RunFailureReason.CANCELLED, f"Queue item {outcome} before the run finished")
        # Written even when the item could not be released: the next lease reads it and does not run again.
        if status == "completed":
            fields["progress"] = 100
        finish_run(self.db, self.run_id, status, **fields, **({"run_health": run_health} if run_health else {}))
        self.release_race(status)
        return status


async def _run_agent(
    race_id: str, run_id: str, options: Dict[str, Any], existing_data: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    from pipeline_client.backend.handlers.agent import AgentHandler

    payload: Dict[str, Any] = {"race_id": race_id}
    if existing_data:
        payload["existing_data"] = existing_data
    return await AgentHandler().handle(payload, options)


def _save_handoff(job: _Job, checkpoint: Optional[Dict[str, Any]]) -> None:
    """Keep the hand-off on the item, so a lease after a crash resumes here instead of paying again."""
    if job.gcs is None or not job.bucket or checkpoint is None:
        return
    path = f"{GCS_CHECKPOINTS_PREFIX}/{job.run_id}.json"
    try:
        blob = job.gcs.bucket(job.bucket).blob(path)
        blob.upload_from_string(json.dumps(checkpoint, default=str), content_type="application/json")
    except Exception as exc:
        logger.warning("Failed to save the hand-off checkpoint for run %s: %s", job.run_id, exc)
        return
    update_leased_item(
        job.db,
        job.item_ref,
        job.lease_owner,
        {"options": job.options, "is_continuation": True, "existing_data_gcs_path": f"gs://{job.bucket}/{path}"},
    )


async def _run_to_completion(job: _Job, item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Run the agent, following each hand-off in this process until no work remains."""
    from pipeline_client.backend.handlers.agent import HandoffTriggered

    existing_data = None
    checkpoint_path = item.get("existing_data_gcs_path")
    if item.get("is_continuation") and checkpoint_path:
        existing_data = load_gcs_json(job.gcs, job.bucket, checkpoint_path)
        if existing_data is None:
            raise RuntimeError(f"Checkpoint {checkpoint_path} could not be read; queue the race again")

    hard_deadline = hard_deadline_at(job.runner)
    for _ in range(_MAX_HANDOFFS + 1):
        deadline = time.time() + WORKER_DEADLINE_SECONDS
        job.options = {
            **job.options,
            "run_id": job.run_id,
            "queue_item_id": job.item_id,
            "deadline_at": deadline if hard_deadline is None else min(deadline, hard_deadline),
        }
        try:
            return await _run_agent(job.race_id, job.run_id, job.options, existing_data)
        except HandoffTriggered as handoff:
            remaining = handoff.remaining_steps
            job.options, existing_data = handoff.options, handoff.checkpoint_data
            _save_handoff(job, existing_data)
            if hard_deadline is not None and time.time() >= hard_deadline:
                raise RunBudgetExceeded(
                    f"Run {job.run_id} reached the {job.runner} task deadline before finishing "
                    f"(remaining steps: {remaining}); re-queue with baseline_source='latest'"
                ) from handoff
            logger.info("Run %s continues with %s", job.run_id, remaining)
    raise RunBudgetExceeded(f"Gave up on run {job.run_id} after {_MAX_HANDOFFS + 1} passes (remaining steps: {remaining})")


async def process_claimed_item(
    db: Any,
    gcs: Any,
    bucket_name: str,
    item_id: str,
    item_data: Dict[str, Any],
    lease_owner: str,
    runner: str = "local",
) -> Optional[str]:
    """Run a claimed item end to end and record the outcome in Firestore.

    Returns the ``RunFailureReason`` value it ended on, or None when healthy. Run failures are returned, not
    raised, so the worker can stop leasing when the provider is refusing every race.
    """
    if item_data.get("kind") == OFFICIAL_QUEUE_KIND:
        from pipeline_client.backend.official_processor import process_official_item

        return await process_official_item(db, gcs, bucket_name, item_id, item_data, lease_owner)

    job = _Job(
        db=db,
        gcs=gcs,
        bucket=bucket_name,
        item_id=item_id,
        item_ref=db.collection(FIRESTORE_QUEUE_COLLECTION).document(item_id),
        lease_owner=lease_owner,
        race_id=item_data.get("race_id", ""),
        run_id=item_data.get("run_id") or uuid.uuid4().hex,
        runner=runner,
        options=dict(item_data.get("options") or {}),
    )
    with renewed_lease(db, job.item_ref, lease_owner, item_id):
        if not job.race_id:
            await job.release("failed", error="Missing race_id")
            return RunFailureReason.UNKNOWN_ERROR.value

        run = db.collection(FIRESTORE_RUNS_COLLECTION).document(job.run_id).get()
        earlier = (run.to_dict() or {}) if run.exists else {}
        if earlier.get("status") in ("completed", "failed", "cancelled"):
            return await _close_finished_run(job, earlier)

        owner = claim_race(db, job.race_id, job.run_id)
        if owner:
            await job.release("cancelled", error=f"Superseded by run {owner}")
            return RunFailureReason.CANCELLED.value
        start_run(db, job.run_id, job.race_id, item_id, runner, job.options, resumed=run.exists)
        return await _run_and_record(job, item_data)


async def _close_finished_run(job: _Job, run: Dict[str, Any]) -> Optional[str]:
    """Finish the bookkeeping of a run whose worker stopped after the paid work was over."""
    logger.warning("Run %s already %s; closing queue item %s without running it", job.run_id, run["status"], job.item_id)
    kept = {key: run[key] for key in ("artifact_id", "duration_ms", "error") if run.get(key) is not None}
    if await job.release(run["status"], **kept) != "lost":
        job.release_race(run["status"])
    return _reportable_health_reason(run.get("run_health"))


async def _run_and_record(job: _Job, item: Dict[str, Any]) -> Optional[str]:
    from pipeline_client.backend.handlers.agent import AgentCancelled

    save_artifact = bool(job.options.get("save_artifact", True))
    started_utc = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()
    try:
        result = await _run_to_completion(job, item)
    except AgentCancelled as exc:
        logger.info("Run %s cancelled: %s", job.run_id, exc)
        await _record_unfinished_metrics(job, "cancelled", exc, time.perf_counter() - started)
        await job.finish("cancelled", failed_run_health(RunFailureReason.CANCELLED, str(exc)))
        return RunFailureReason.CANCELLED.value
    except Exception as exc:  # noqa: BLE001
        logger.exception("Run %s failed: %s", job.run_id, exc)
        await _record_unfinished_metrics(job, "failed", exc, time.perf_counter() - started)
        reason, error = classify_exception(exc), f"{type(exc).__name__}: {exc}".rstrip()
        recorded = await job.finish("failed", failed_run_health(reason, error), error=error)
        return RunFailureReason.CANCELLED.value if recorded == "cancelled" else reason.value

    duration_ms = int((time.perf_counter() - started) * 1000)
    artifact_id = None
    if save_artifact:
        try:
            artifact_id = save_run_artifact(
                run_id=job.run_id,
                race_id=job.race_id,
                options=job.options,
                output=result,
                run_started_utc=started_utc,
                duration_ms=duration_ms,
            )
        except Exception:
            logger.warning("Artifact save failed; run %s still completes", job.run_id, exc_info=True)
    # A completed run can still be unhealthy: most steps record their failures instead of raising.
    run_health = result.get("run_health") if isinstance(result, dict) else None
    recorded = await job.finish("completed", run_health, artifact_id=artifact_id, duration_ms=duration_ms)
    if recorded == "completed":
        return _reportable_health_reason(run_health)
    return RunFailureReason.CANCELLED.value if recorded == "cancelled" else None
