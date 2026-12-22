"""Queue-item processor for the long-lived local worker.

The heavy lifting (agent execution, checkpointing, draft save) is delegated to
``AgentHandler``. The processor runs
each race with a far-future deadline, so a *deadline-driven* handoff never
fires. ``AgentHandler`` can still raise ``HandoffTriggered`` for a reason
unrelated to the deadline — its per-unit issue-research retry bookkeeping
(``continue_incomplete_work``) is unconditional — so ``process_claimed_item``
follows any such handoff in-process (reloading the continuation's own options
and checkpoint, then looping) instead of treating it as fatal. That keeps a
race running start-to-finish in one process with no *externally* visible
GCS-checkpoint reload/re-dispatch (the source of the CF cost/latency overhead),
while still never discarding completed work if a handoff does fire. This
module owns the Firestore claim and terminal-state bookkeeping so Cloud Run Job
and local Docker executions show up identically in admin.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from shared.config import (
    FIRESTORE_QUEUE_COLLECTION,
    FIRESTORE_RACES_COLLECTION,
    FIRESTORE_RUNS_COLLECTION,
    OFFICIAL_QUEUE_KIND,
)
from shared.pipeline_config import RetentionConfig
from shared.race_catalog import build_race_summary_fields, build_versioned_catalog_fields
from shared.run_health import RunFailureReason, RunHealthStatus, classify_exception

logger = logging.getLogger("pipeline_worker")

# 24h default: long enough that a deadline check alone would never trigger handoff.
# It does NOT stop AgentHandler's per-unit retry bookkeeping (continue_incomplete_work
# is unconditional there) from raising HandoffTriggered when a research unit doesn't
# complete in one pass — see the in-process continuation loop in process_claimed_item.
WORKER_DEADLINE_SECONDS = max(3600, int(os.getenv("WORKER_DEADLINE_SECONDS", str(24 * 3600))))
# One-shot Cloud Run Job tasks are SIGKILLed at the job's task timeout
# (infra/pipeline-job.tf, 43200s), far below the 24h default above. A run killed
# there leaves its queue item "running" with nobody to recover it, so cloud_run
# runs get a hard deadline anchored to process start, minus a buffer to
# checkpoint and finalize Firestore state cleanly.
_PROCESS_STARTED_AT = time.time()
_CLOUD_RUN_DEFAULT_TASK_TIMEOUT_SECONDS = 12 * 3600
_CLOUD_RUN_DEADLINE_BUFFER_SECONDS = max(60, int(os.getenv("WORKER_DEADLINE_BUFFER_SECONDS", "1800")))
_LEASE_SECONDS = max(60, int(os.getenv("WORKER_LEASE_SECONDS", "300")))
_LEASE_RENEW_SECONDS = max(15, min(int(os.getenv("WORKER_LEASE_RENEW_SECONDS", "60")), _LEASE_SECONDS // 2))
_MAX_LOCAL_HANDOFFS = max(1, int(os.getenv("WORKER_MAX_HANDOFFS", "50")))
# A queue item whose lease has expired this many times has crashed or hung every
# worker that took it (OOM, container kill, wedged provider call). Re-leasing it
# forever burns spend and blocks the queue, so recovery gives up at this cap.
_MAX_LEASE_ATTEMPTS = max(1, int(os.getenv("WORKER_MAX_LEASE_ATTEMPTS", "3")))
_RETENTION = RetentionConfig.from_env()

# Queue item ids whose lease heartbeat found the lease gone (cancelled, deleted,
# or reclaimed by another worker). AgentHandler's cancellation check consults
# this so the running agent stops spending at the next step boundary.
_LOST_LEASE_ITEMS: set = set()


def _parse_duration_seconds(raw: Optional[str]) -> Optional[int]:
    """Parse ``"43200"`` or ``"43200s"`` (Cloud Run's duration format) into seconds."""
    if not raw:
        return None
    value = raw.strip().lower()
    if value.endswith("s"):
        value = value[:-1]
    try:
        seconds = int(float(value))
    except ValueError:
        return None
    return seconds if seconds > 0 else None


def hard_deadline_at(runner: str) -> Optional[float]:
    """Absolute wall-clock time this process must finish by, or None when unbounded.

    Only one-shot Cloud Run Job executions have a platform-enforced timeout. The
    timeout comes from ``WORKER_TASK_TIMEOUT_SECONDS`` when the job sets it, otherwise
    the 12h value configured in ``infra/pipeline-job.tf``.
    """
    if runner != "cloud_run" and not os.getenv("CLOUD_RUN_JOB"):
        return None
    timeout = _parse_duration_seconds(os.getenv("WORKER_TASK_TIMEOUT_SECONDS")) or _CLOUD_RUN_DEFAULT_TASK_TIMEOUT_SECONDS
    usable = max(timeout // 2, timeout - _CLOUD_RUN_DEADLINE_BUFFER_SECONDS)
    return _PROCESS_STARTED_AT + usable


def lease_lost(item_id: Optional[str]) -> bool:
    """True when this process's lease heartbeat for ``item_id`` has been lost."""
    return bool(item_id) and item_id in _LOST_LEASE_ITEMS


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _queue_ttl_at(now: Optional[datetime] = None) -> datetime:
    return (now or _now()) + timedelta(days=_RETENTION.completed_queue_days)


def _as_utc_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _lease_expired(data: Dict[str, Any], now: datetime) -> bool:
    expires_at = _as_utc_datetime(data.get("lease_expires_at"))
    return expires_at is None or expires_at <= now


def _set_race_if_current(db: Any, race_id: str, run_id: str, update: Dict[str, Any]) -> bool:
    """Update the race record only if this run still owns it (guards ghost writes)."""
    race_ref = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id)
    try:
        race_doc = race_ref.get()
        race_data = race_doc.to_dict() if getattr(race_doc, "exists", False) else {}
        if not isinstance(race_data, dict):
            race_data = {}
    except Exception as exc:
        logger.warning("Could not read race %s before terminal update for run %s: %s", race_id, run_id, exc)
        return False
    if race_data.get("current_run_id") != run_id:
        logger.info(
            "Skipping race update for %s from run %s (current_run_id=%s)", race_id, run_id, race_data.get("current_run_id")
        )
        return False
    update = dict(update)
    update.setdefault("race_id", race_id)
    race_ref.set(update, merge=True)
    return True


def _load_gcs_json(gcs: Any, bucket_name: str, path: str) -> Optional[Dict[str, Any]]:
    if gcs is None:
        return None
    try:
        if path.startswith("gs://"):
            without_scheme = path[5:]
            bucket_name, _, obj_key = without_scheme.partition("/")
        else:
            obj_key = path
        blob = gcs.bucket(bucket_name).blob(obj_key)
        if not blob.exists():
            return None
        return json.loads(blob.download_as_text())
    except Exception as exc:
        logger.warning("Failed to load GCS JSON %s: %s", path, exc)
        return None


def _reportable_health_reason(run_health: Any) -> Optional[str]:
    """The failure reason worth reporting to the worker, or None when healthy.

    A provider auth/credit failure outranks whatever else the verdict lists:
    it is the only reason the worker acts on, and a run that hit a dead
    provider usually also picks up downstream reasons (missing issues, review
    not passed) that would otherwise mask it behind list order.
    """
    if not isinstance(run_health, dict):
        return None
    if run_health.get("status") == RunHealthStatus.HEALTHY.value:
        return None
    reasons = [reason for reason in (run_health.get("reasons") or []) if isinstance(reason, str) and reason]
    if RunFailureReason.PROVIDER_AUTH_FAILURE.value in reasons:
        return RunFailureReason.PROVIDER_AUTH_FAILURE.value
    return reasons[0] if reasons else None


def _draft_catalog_update(race_id: str, draft_data: Dict[str, Any]) -> Dict[str, Any]:
    fields = build_race_summary_fields(race_id, draft_data)
    fields.update(build_versioned_catalog_fields("draft", draft_data))
    fields["draft_updated_at"] = draft_data.get("updated_utc")
    return fields


def _save_completed_artifact(
    *,
    run_id: str,
    race_id: str,
    options: Dict[str, Any],
    output: Optional[Dict[str, Any]],
    duration_ms: int,
    run_started_utc: str,
    save_requested: bool,
) -> Optional[str]:
    """Persist the same audit artifact for queued runs as the direct runner.

    Queue workers invoke ``AgentHandler`` directly, so they otherwise bypass
    ``pipeline_runner``'s ``save_artifact`` handling even when callers request
    it. Keep artifact failure non-fatal: the canonical draft has already been
    saved by the handler and remains the source of truth.
    """
    if not save_requested:
        return None
    try:
        from pipeline_client.backend.storage import new_artifact_id, save_artifact

        artifact_id = new_artifact_id("agent")
        artifact_output = json.loads(json.dumps(output, default=str))
        if isinstance(artifact_output, dict) and isinstance(artifact_output.get("agent_logs"), list):
            artifact_output["agent_log_count"] = len(artifact_output["agent_logs"])
            artifact_output.pop("agent_logs", None)
        save_artifact(
            artifact_id,
            {
                "step": "agent",
                "input": {"race_id": race_id},
                "options": {key: value for key, value in options.items() if key != "deadline_at"},
                "output": artifact_output,
                "run_started_utc": run_started_utc,
                "duration_ms": duration_ms,
                "run_id": run_id,
            },
        )
        logger.info("Saved queue-run artifact %s for run %s", artifact_id, run_id)
        return artifact_id
    except Exception:
        logger.warning("Queue-run artifact save failed; run will still complete", exc_info=True)
        return None


def claim_item(db: Any, item_ref: Any, lease_owner: str, expected_runner: str) -> Optional[Dict[str, Any]]:
    """Atomically claim an item for the expected runner (pending → running).

    Returns the item data on success, or ``None`` when the item is missing,
    routed elsewhere, already terminal, or under another worker's live lease.
    """
    from google.cloud import firestore as _fs  # type: ignore
    from google.cloud.firestore_v1 import Increment  # type: ignore

    @_fs.transactional
    def _claim(transaction, ref):
        doc = ref.get(transaction=transaction)
        if not getattr(doc, "exists", False):
            return None
        data = doc.to_dict() or {}
        if data.get("runner") != expected_runner:
            return None
        now = _now()
        status = data.get("status")
        if status != "pending" and not (status == "running" and _lease_expired(data, now)):
            return None
        attempts = int(data.get("lease_attempts") or 0)
        if status == "running" and attempts >= _MAX_LEASE_ATTEMPTS:
            error = (
                f"Abandoned after {attempts} expired lease(s): every worker that leased this item "
                "stopped renewing it (crash, OOM or hang) before it finished"
            )
            transaction.update(
                ref,
                {
                    "status": "failed",
                    "error": error,
                    "failed_at": now.isoformat(),
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "ttl_at": _queue_ttl_at(now),
                },
            )
            abandoned.update(data)
            abandoned["error"] = error
            return None
        update = {
            "status": "running",
            "lease_owner": lease_owner,
            "lease_expires_at": now + timedelta(seconds=_LEASE_SECONDS),
            "lease_renewed_at": now.isoformat(),
            "lease_attempts": Increment(1),
        }
        update["started_at" if status == "pending" else "recovered_at"] = now.isoformat()
        transaction.update(ref, update)
        return data

    abandoned: Dict[str, Any] = {}
    try:
        claimed = _claim(db.transaction(), item_ref)
    except Exception as exc:
        logger.warning("Claim failed for local queue item %s: %s", getattr(item_ref, "id", "?"), exc)
        return None
    if abandoned:
        _fail_abandoned_run(db, getattr(item_ref, "id", "?"), abandoned)
    return claimed


def _fail_abandoned_run(db: Any, item_id: str, data: Dict[str, Any]) -> None:
    """Mark the run (and race) of a queue item that exhausted its lease attempts failed."""
    error = data.get("error") or "Lease attempts exhausted"
    logger.error("Queue item %s (race %s) failed: %s", item_id, data.get("race_id", "?"), error)
    run_id = data.get("run_id")
    race_id = data.get("race_id")
    if not run_id:
        return
    try:
        from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

        db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id).set(
            {
                "status": "failed",
                "error": error,
                "completed_at": SERVER_TIMESTAMP,
                "activity_at": SERVER_TIMESTAMP,
                "run_health": {
                    "status": RunHealthStatus.FAILED.value,
                    "reasons": [RunFailureReason.UNKNOWN_ERROR.value],
                    "step_failures": [],
                    "summary": error,
                },
            },
            merge=True,
        )
        if race_id:
            _set_race_if_current(
                db,
                race_id,
                run_id,
                {"status": "failed", "current_run_id": None, "last_run_id": run_id, "last_run_status": "failed"},
            )
    except Exception:
        logger.warning("Could not mark abandoned run %s failed", run_id, exc_info=True)


def _finalize_queue_item(db: Any, item_ref: Any, lease_owner: str, update: Dict[str, Any]) -> str:
    """Transactionally write a terminal queue-item status.

    Returns ``"ok"`` when written, ``"missing"`` when the item was deleted
    (admin force-remove), ``"cancelled"`` when an admin cancelled it and
    ``update`` would overwrite that, ``"lost"`` when another worker now holds
    the lease, or ``"error"`` when the write itself failed.
    """
    from google.cloud import firestore as _fs  # type: ignore

    @_fs.transactional
    def _finalize(transaction, ref):
        doc = ref.get(transaction=transaction)
        if not getattr(doc, "exists", False):
            return "missing"
        data = doc.to_dict() or {}
        if data.get("status") == "cancelled" and update.get("status") != "cancelled":
            return "cancelled"
        current_owner = data.get("lease_owner")
        if current_owner and current_owner != lease_owner:
            return "lost"
        transaction.update(ref, update)
        return "ok"

    item_id = getattr(item_ref, "id", "?")
    try:
        outcome = _finalize(db.transaction(), item_ref)
    except Exception as exc:
        logger.warning("Terminal update failed for queue item %s: %s", item_id, exc)
        return "error"
    if outcome != "ok":
        logger.warning("Skipped terminal status %r for queue item %s: item is %s", update.get("status"), item_id, outcome)
    return outcome


def _finalize_run_cancelled(db: Any, run_ref: Any, race_id: str, run_id: str, summary: Optional[str]) -> None:
    """Mark the run record cancelled (used when the queue item was cancelled or removed)."""
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    run_ref.update(
        {
            "status": "cancelled",
            "completed_at": SERVER_TIMESTAMP,
            "activity_at": SERVER_TIMESTAMP,
            "run_health": {
                "status": RunHealthStatus.FAILED.value,
                "reasons": [RunFailureReason.CANCELLED.value],
                "step_failures": [],
                "summary": summary or None,
            },
        }
    )
    _set_race_if_current(db, race_id, run_id, {"status": "cancelled", "current_run_id": None})


def _start_lease_heartbeat(db: Any, item_ref: Any, lease_owner: str, item_id: Optional[str] = None):
    stop_event = threading.Event()

    def _heartbeat() -> None:
        from google.cloud import firestore as fs_module  # type: ignore
        from google.cloud.firestore_v1 import Increment  # type: ignore

        while not stop_event.wait(_LEASE_RENEW_SECONDS):
            now = _now()

            @fs_module.transactional
            def _renew(transaction, ref):
                doc = ref.get(transaction=transaction)
                data = doc.to_dict() if getattr(doc, "exists", False) else {}
                if data.get("status") != "running" or data.get("lease_owner") != lease_owner:
                    return False
                transaction.update(
                    ref,
                    {
                        "lease_expires_at": now + timedelta(seconds=_LEASE_SECONDS),
                        "lease_renewed_at": now.isoformat(),
                        "lease_renewals": Increment(1),
                    },
                )
                return True

            try:
                if not _renew(db.transaction(), item_ref):
                    logger.warning("Lease lost for queue item %s; signalling the agent to stop", getattr(item_ref, "id", "?"))
                    if item_id:
                        _LOST_LEASE_ITEMS.add(item_id)
                    return
            except Exception:
                logger.exception("Failed to renew queue lease")

    thread = threading.Thread(target=_heartbeat, name="worker-lease-heartbeat", daemon=True)
    thread.start()
    return stop_event, thread


def _metrics_from_cost_ctx(options: Dict[str, Any], duration_s: float) -> Dict[str, Any]:
    """Build run metrics from the live cost accumulator for a run that never returned.

    Cancelled and crashed runs never reach ``run_agent``'s own metrics
    finalization, so spend is reconstructed from the per-run cost context.
    """
    from pipeline_client.agent.cost import _cost_ctx, estimate_cost
    from pipeline_client.agent.cost import search_cost_usd as _search_cost_usd

    acc = _cost_ctx.get() or {}
    breakdown = acc.get("model_breakdown", {})
    estimated_usd = sum(
        estimate_cost(model, counts.get("prompt_tokens", 0), counts.get("completion_tokens", 0))
        for model, counts in breakdown.items()
    )
    search_cost_usd = _search_cost_usd(acc.get("serper_calls"), acc.get("searlo_calls"))
    llm_cost_usd = float(acc.get("provider_cost_usd", 0.0) or 0.0)
    has_exact_cost = int(acc.get("priced_calls", 0) or 0) > 0 and int(acc.get("unpriced_calls", 0) or 0) == 0
    return {
        "model": options.get("research_model", ""),
        "model_profile": options.get("model_profile"),
        "prompt_tokens": int(acc.get("prompt_tokens", 0) or 0),
        "completion_tokens": int(acc.get("completion_tokens", 0) or 0),
        "total_tokens": int(acc.get("prompt_tokens", 0) or 0) + int(acc.get("completion_tokens", 0) or 0),
        "llm_cost_usd": llm_cost_usd if has_exact_cost else None,
        "search_cost_usd": search_cost_usd,
        "cost_usd": llm_cost_usd + search_cost_usd if has_exact_cost else None,
        "cost_source": "provider" if has_exact_cost else "estimated",
        "estimated_usd": estimated_usd + search_cost_usd,
        "model_breakdown": breakdown,
        "phase_breakdown": acc.get("phase_breakdown", {}),
        "page_fetches": int(acc.get("page_fetches", 0) or 0),
        "fetched_chars": int(acc.get("fetched_chars", 0) or 0),
        "page_budget_blocked": int(acc.get("page_budget_blocked", 0) or 0),
        "duration_s": round(duration_s, 1),
        "serper_calls": int(acc.get("serper_calls", 0) or 0),
    }


async def _run_agent(
    race_id: str, run_id: str, options: Dict[str, Any], existing_data: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Invoke AgentHandler.handle() (same entry the CF uses).

    Returns the handler's result dict (which carries ``run_health``) so the
    caller can persist the run's machine-readable health verdict alongside
    its terminal ``status`` — the two are independent signals.
    """
    from pipeline_client.backend.handlers.agent import AgentHandler

    payload: Dict[str, Any] = {"race_id": race_id}
    if existing_data:
        payload["existing_data"] = existing_data
    return await AgentHandler().handle(payload, options)


async def process_claimed_item(
    db: Any,
    gcs: Any,
    bucket_name: str,
    item_id: str,
    item_data: Dict[str, Any],
    lease_owner: str,
    runner: str = "local",
) -> Optional[str]:
    """Run a claimed queue item end-to-end and finalize Firestore state.

    A far-future deadline avoids deadline-driven dispatch; research retry
    continuations are followed in-process below.

    Returns the ``RunFailureReason`` value the item ended on, or ``None`` if it
    ended healthy. The long-lived worker uses this to notice a provider-wide
    outage (an exhausted API key, say) across consecutive races and stop
    leasing, rather than feeding the whole queue into a dead provider — the
    reason is returned rather than raised because this function deliberately
    absorbs run failures into Firestore state.
    """
    if item_data.get("kind") == OFFICIAL_QUEUE_KIND:
        from pipeline_client.backend.official_processor import process_official_item

        return await process_official_item(db, gcs, bucket_name, item_id, item_data, lease_owner)

    from google.cloud.firestore_v1 import SERVER_TIMESTAMP, Increment  # type: ignore

    from pipeline_client.backend.handlers.agent import AgentCancelled, HandoffTriggered

    race_id = item_data.get("race_id", "")
    options: Dict[str, Any] = dict(item_data.get("options") or {})
    run_id = item_data.get("run_id") or uuid.uuid4().hex
    is_continuation = bool(item_data.get("is_continuation"))
    existing_data_gcs_path = item_data.get("existing_data_gcs_path")
    item_ref = db.collection(FIRESTORE_QUEUE_COLLECTION).document(item_id)

    if not race_id:
        _finalize_queue_item(
            db,
            item_ref,
            lease_owner,
            {
                "status": "failed",
                "error": "Missing race_id",
                "lease_owner": None,
                "lease_expires_at": None,
                "ttl_at": _queue_ttl_at(),
            },
        )
        return RunFailureReason.UNKNOWN_ERROR.value

    run_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
    if not run_ref.get().exists:
        run_ref.set(
            {
                "run_id": run_id,
                "race_id": race_id,
                "payload": {"race_id": race_id},
                "status": "running",
                "progress": 0,
                "current_step": None,
                "started_at": SERVER_TIMESTAMP,
                "activity_at": SERVER_TIMESTAMP,
                "queue_item_id": item_id,
                "is_continuation": is_continuation,
                "options": options,
                "runner": runner,
                "debug_mode": bool(options.get("debug_mode")),
                "diagnostics_schema_version": 1,
            }
        )
    else:
        run_ref.update({"status": "running", "queue_item_id": item_id, "activity_at": SERVER_TIMESTAMP})

    db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).set(
        {"status": "running", "current_run_id": run_id, "race_id": race_id}, merge=True
    )

    existing_data: Optional[Dict[str, Any]] = None
    if is_continuation and existing_data_gcs_path:
        existing_data = _load_gcs_json(gcs, bucket_name, existing_data_gcs_path)

    options["run_id"] = run_id
    options["queue_item_id"] = item_id
    import time as _time

    save_artifact_requested = bool(options.get("save_artifact", True))
    run_started_utc = _now().isoformat()
    started_at = _time.perf_counter()
    _LOST_LEASE_ITEMS.discard(item_id)
    lease_stop, lease_thread = _start_lease_heartbeat(db, item_ref, lease_owner, item_id)
    success = False
    error_msg = ""
    handoffs_followed = 0
    last_result: Optional[Dict[str, Any]] = None
    failure_reason: Optional[RunFailureReason] = None
    try:
        while True:
            # Re-applied every pass: a fresh far-future deadline so deadline-driven
            # handoff never fires. A handoff can still fire for per-unit retry
            # bookkeeping (AgentHandler's continue_incomplete_work is unconditional,
            # independent of deadline_at) — that's followed in-process below instead
            # of being treated as fatal, since giving up here discards all completed
            # research for the run.
            options["deadline_at"] = _time.time() + WORKER_DEADLINE_SECONDS
            hard_deadline = hard_deadline_at(runner)
            if hard_deadline is not None:
                options["deadline_at"] = min(options["deadline_at"], hard_deadline)
            try:
                last_result = await _run_agent(race_id, run_id, options, existing_data)
                success = True
                break
            except HandoffTriggered as exc:
                handoffs_followed += 1
                if hard_deadline is not None and _time.time() >= hard_deadline:
                    # Following in-process would run into the platform kill; fail
                    # cleanly while Firestore state can still be finalized.
                    error_msg = (
                        f"Run {run_id} reached the {runner} task deadline before finishing "
                        f"(remaining steps: {exc.remaining_steps}); re-queue with baseline_source='latest'"
                    )
                    failure_reason = RunFailureReason.BUDGET_EXHAUSTED
                    logger.error(error_msg)
                    try:
                        db.collection(FIRESTORE_QUEUE_COLLECTION).document(exc.continuation_item_id).delete()
                    except Exception:
                        logger.warning("Could not delete orphaned continuation item %s", exc.continuation_item_id)
                    break
                if handoffs_followed > _MAX_LOCAL_HANDOFFS:
                    error_msg = (
                        f"Gave up after {handoffs_followed} in-process continuations for run {run_id} "
                        f"(remaining steps: {exc.remaining_steps})"
                    )
                    failure_reason = RunFailureReason.BUDGET_EXHAUSTED
                    logger.warning(error_msg)
                    break
                cont_ref = db.collection(FIRESTORE_QUEUE_COLLECTION).document(exc.continuation_item_id)
                cont_doc = cont_ref.get()
                cont_data = cont_doc.to_dict() if getattr(cont_doc, "exists", False) else None
                if not isinstance(cont_data, dict):
                    error_msg = f"Continuation item {exc.continuation_item_id} missing for run {run_id}"
                    failure_reason = RunFailureReason.UNKNOWN_ERROR
                    logger.warning(error_msg)
                    break
                logger.info(
                    "Local worker following continuation %s in-process (pass %d) for run %s: remaining=%s",
                    exc.continuation_item_id,
                    handoffs_followed,
                    run_id,
                    exc.remaining_steps,
                )
                options = dict(cont_data.get("options") or {})
                options["run_id"] = run_id
                options["queue_item_id"] = item_id
                # Prefer the handler's in-memory checkpoint: it is the latest data and
                # survives a failed GCS checkpoint upload, which would otherwise reload
                # the stale draft and silently drop the completed steps.
                if isinstance(getattr(exc, "checkpoint_data", None), dict):
                    existing_data = exc.checkpoint_data
                else:
                    cont_existing_path = cont_data.get("existing_data_gcs_path")
                    existing_data = _load_gcs_json(gcs, bucket_name, cont_existing_path) if cont_existing_path else None
                try:
                    cont_ref.delete()
                except Exception:
                    logger.warning("Could not delete followed continuation item %s", exc.continuation_item_id, exc_info=True)
    except AgentCancelled as exc:
        logger.info("Local run %s cancelled: %s", run_id, exc)
        try:
            from pipeline_client.agent.cost import _cost_ctx
            from pipeline_client.backend.pipeline_metrics import get_pipeline_metrics_store

            cancelled_metrics = _metrics_from_cost_ctx(options, _time.perf_counter() - started_at)
            await get_pipeline_metrics_store().record_run(
                run_id,
                race_id,
                cancelled_metrics,
                "cancelled",
                cheap_mode=bool(options.get("cheap_mode", True)),
                serper_calls=cancelled_metrics["serper_calls"],
            )
            _cost_ctx.set(None)
        except Exception:
            logger.warning("Failed to record metrics for cancelled local run %s", run_id, exc_info=True)
        lease_stop.set()
        outcome = _finalize_queue_item(
            db,
            item_ref,
            lease_owner,
            {
                "status": "cancelled",
                "completed_at": _now().isoformat(),
                "lease_owner": None,
                "lease_expires_at": None,
                "ttl_at": _queue_ttl_at(),
            },
        )
        if outcome != "lost":
            _finalize_run_cancelled(db, run_ref, race_id, run_id, str(exc))
        return RunFailureReason.CANCELLED.value
    except Exception as exc:  # noqa: BLE001
        error_msg = f"{type(exc).__name__}: {exc}".rstrip()
        failure_reason = classify_exception(exc)
        logger.exception("Local run %s failed: %s", run_id, exc)
        try:
            from pipeline_client.agent.cost import _cost_ctx
            from pipeline_client.backend.pipeline_metrics import get_pipeline_metrics_store

            provided_metrics = getattr(exc, "pipeline_agent_metrics", None)
            failed_metrics = (
                dict(provided_metrics)
                if isinstance(provided_metrics, dict)
                else _metrics_from_cost_ctx(options, _time.perf_counter() - started_at)
            )
            failed_metrics.setdefault("serper_calls", int(failed_metrics.get("search_calls", 0) or 0))
            await get_pipeline_metrics_store().record_run(
                run_id,
                race_id,
                failed_metrics,
                "failed",
                cheap_mode=bool(options.get("cheap_mode", True)),
                serper_calls=failed_metrics["serper_calls"],
            )
            _cost_ctx.set(None)
        except Exception:
            logger.warning("Failed to record metrics for failed local run %s", run_id, exc_info=True)
    finally:
        lease_stop.set()
        lease_thread.join(timeout=2)
        _LOST_LEASE_ITEMS.discard(item_id)

    if success:
        # run_health is the definitive "did this actually succeed" verdict —
        # independent of `status`. A run can be marked completed here while
        # run_health.status is "failed"/"degraded" (e.g. review didn't pass,
        # or a step like finance silently produced no data for anyone).
        run_health = last_result.get("run_health") if isinstance(last_result, dict) else None
        duration_ms = int((_time.perf_counter() - started_at) * 1000)
        artifact_id = _save_completed_artifact(
            run_id=run_id,
            race_id=race_id,
            options=options,
            output=last_result,
            duration_ms=duration_ms,
            run_started_utc=run_started_utc,
            save_requested=save_artifact_requested,
        )
        outcome = _finalize_queue_item(
            db,
            item_ref,
            lease_owner,
            {
                "status": "completed",
                "artifact_id": artifact_id,
                "duration_ms": duration_ms,
                "completed_at": _now().isoformat(),
                "lease_owner": None,
                "lease_expires_at": None,
                "ttl_at": _queue_ttl_at(),
            },
        )
        if outcome == "lost":
            return None
        if outcome in ("missing", "cancelled"):
            _finalize_run_cancelled(db, run_ref, race_id, run_id, f"Queue item {outcome} before the run finished")
            return RunFailureReason.CANCELLED.value
        run_update: Dict[str, Any] = {
            "status": "completed",
            "progress": 100,
            "artifact_id": artifact_id,
            "duration_ms": duration_ms,
            "completed_at": SERVER_TIMESTAMP,
            "activity_at": SERVER_TIMESTAMP,
        }
        if run_health is not None:
            run_update["run_health"] = run_health
        run_ref.update(run_update)
        _set_race_if_current(
            db,
            race_id,
            run_id,
            {
                "status": "draft",
                "current_run_id": None,
                "last_run_id": run_id,
                "last_run_at": SERVER_TIMESTAMP,
                "last_run_status": "completed",
                "total_runs": Increment(1),
            },
        )
        draft_data = _load_gcs_json(gcs, bucket_name, f"drafts/{race_id}.json")
        if isinstance(draft_data, dict):
            db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).set(
                _draft_catalog_update(race_id, draft_data), merge=True
            )
        # A run can finish "completed" and still be unhealthy — most steps absorb
        # their own provider failures into run_health rather than raising. Surface
        # the first reason so a provider-wide outage is visible to the caller on
        # this path too, not only when the whole run blew up.
        return _reportable_health_reason(run_health)
    else:
        reason = failure_reason or RunFailureReason.UNKNOWN_ERROR
        run_health = {
            "status": RunHealthStatus.FAILED.value,
            "reasons": [reason.value],
            "step_failures": [],
            "summary": error_msg or None,
        }
        outcome = _finalize_queue_item(
            db,
            item_ref,
            lease_owner,
            {
                "status": "failed",
                "error": error_msg or "Unknown error",
                "lease_owner": None,
                "lease_expires_at": None,
                "ttl_at": _queue_ttl_at(),
            },
        )
        if outcome == "lost":
            return reason.value
        if outcome in ("missing", "cancelled"):
            _finalize_run_cancelled(db, run_ref, race_id, run_id, error_msg or f"Queue item {outcome}")
            return RunFailureReason.CANCELLED.value
        run_ref.update(
            {
                "status": "failed",
                "error": error_msg or "Unknown error",
                "completed_at": SERVER_TIMESTAMP,
                "activity_at": SERVER_TIMESTAMP,
                "run_health": run_health,
            }
        )
        _set_race_if_current(
            db,
            race_id,
            run_id,
            {
                "status": "failed",
                "current_run_id": None,
                "last_run_id": run_id,
                "last_run_at": SERVER_TIMESTAMP,
                "last_run_status": "failed",
                "total_runs": Increment(1),
            },
        )
        return reason.value
