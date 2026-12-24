"""Enqueue, liveness, cancel and delete for pipeline runs, shared by the queue, run and race routes."""

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from itertools import chain
from typing import Any, Collection, Dict, Iterable

import firestore_helpers
from cloud_run_jobs import dispatch_pipeline_job
from fastapi import HTTPException

from shared.config import FIRESTORE_QUEUE_COLLECTION, FIRESTORE_RUN_LOGS_SUBCOLLECTION, FIRESTORE_RUNS_COLLECTION
from shared.firestore_guard import update_with_retry
from shared.run_status import ACTIVE_STATUSES, TERMINAL_STATUSES, coerce_datetime, has_live_lease, is_stale, queue_ttl_at

logger = logging.getLogger("races_api")

_DISPATCH_FAILED_ERROR = "Cloud Run Job dispatch failed"
# Enqueue writes the race claim before the queue item, so a brand-new claim has no item yet.
_CLAIM_GRACE = timedelta(seconds=60)
_MAX_BATCH_WRITES = 500


def claim_is_live(db: Any, race_data: Dict[str, Any], *, expire_quiet_work: bool = False) -> bool:
    """Whether the run a queued or running race points at may still be worked on.

    ``pipeline_runs/{id}`` does not exist until a worker claims the queue item, so a missing
    run document is not evidence of a dead run.
    """
    now = datetime.now(timezone.utc)
    run_id = str(race_data["current_run_id"])
    run = firestore_helpers._doc_to_plain(db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id).get())
    queue_docs = db.collection(FIRESTORE_QUEUE_COLLECTION).where("run_id", "==", run_id).stream()
    items = [doc.to_dict() or {} for doc in queue_docs]
    items = [item for item in items if item.get("status") in ACTIVE_STATUSES]
    if run is None and not items:
        claimed_at = coerce_datetime(race_data.get("updated_at"))
        return claimed_at is not None and now - claimed_at < _CLAIM_GRACE
    if any(has_live_lease(item, now) for item in items):
        return True
    if run is not None and run.get("status") not in ACTIVE_STATUSES:
        return False
    if not expire_quiet_work:
        return bool(items)
    run_is_quiet = run is not None and is_stale(run, now)
    return any(item["status"] == "pending" or not (run_is_quiet or is_stale(item, now)) for item in items)


def run_is_terminal_or_missing(db: Any, run_id: str) -> bool:
    try:
        run = firestore_helpers._doc_to_plain(db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id).get())
    except Exception:
        logger.exception("Unable to read run %s; treating it as live", run_id)
        return False
    return run is None or run.get("status") in TERMINAL_STATUSES


def enqueue_race(db: Any, race_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Claim a race, write its queue item and start its job; returns the item with ``dispatch`` set.

    Raises 409 when the race already has a live run and 503 when the job cannot be started.
    """
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    item = {
        "id": str(uuid.uuid4()),
        "race_id": race_id,
        "run_id": str(uuid.uuid4()),
        "options": options,
        "status": "pending",
        "is_continuation": False,
        "runner": options.get("runner") or os.getenv("PIPELINE_DEFAULT_RUNNER", "local").strip().lower(),
        "created_at": SERVER_TIMESTAMP,
    }
    blocked = firestore_helpers._claim_race_for_run(
        db,
        race_id,
        item["run_id"],
        is_live=lambda race: not race.get("current_run_id") or claim_is_live(db, race),
    )
    if blocked:
        raise HTTPException(status_code=409, detail=blocked)
    item_ref = db.collection(FIRESTORE_QUEUE_COLLECTION).document(item["id"])
    try:
        item_ref.set(item)
    except Exception:
        firestore_helpers._settle_race_after_run_stop(db, race_id, item["run_id"], "idle")
        raise
    if item["runner"] != "cloud_run":
        return {**item, "dispatch": None}
    try:
        dispatch = {"dispatch_status": "submitted", **dispatch_pipeline_job(item["id"])}
    except Exception as exc:
        logger.exception("Cloud Run Job dispatch failed for race %s queue item %s", race_id, item["id"])
        item_ref.update(
            {
                "status": "failed",
                "dispatch_status": "failed",
                "error": _DISPATCH_FAILED_ERROR,
                "ttl_at": queue_ttl_at(),
            }
        )
        firestore_helpers._settle_race_after_run_stop(db, race_id, item["run_id"], "failed")
        raise HTTPException(status_code=503, detail=_DISPATCH_FAILED_ERROR) from exc
    item_ref.update(dispatch)
    return {**item, "dispatch": dispatch}


def _stop(db: Any, ref: Any, snapshot: Any, only: Collection[str], fields: Dict[str, Any], error: str | None) -> Any:
    """Write terminal ``fields`` to a run or queue document while its status is in ``only``."""
    fields = {"completed_at": datetime.now(timezone.utc).isoformat(), **fields, **({"error": error} if error else {})}
    return update_with_retry(db, ref, lambda data: fields if data.get("status") in only else None, snapshot=snapshot)


def stop_run(db: Any, run_ref: Any, status: str, error: str | None = None, snapshot: Any = None) -> Any:
    """Mark an active run terminal; returns the ``update_with_retry`` outcome."""
    fields = {"status": status, "activity_at": datetime.now(timezone.utc)}
    return _stop(db, run_ref, snapshot, ACTIVE_STATUSES, fields, error)


def stop_queue_item(
    db: Any, doc: Any, status: str = "cancelled", error: str | None = None, only: Collection[str] = ACTIVE_STATUSES
) -> Any:
    """Mark a queue item terminal and release its lease; returns the ``update_with_retry`` outcome."""
    fields = {"status": status, "lease_owner": None, "lease_expires_at": None, "ttl_at": queue_ttl_at()}
    return _stop(db, doc.reference, doc, only, fields, error)


def stop_queue_items(db: Any, field: str, value: str, status: str = "cancelled", error: str | None = None) -> None:
    """Stop every active queue item whose ``field`` (``run_id`` or ``race_id``) is ``value``."""
    for doc in db.collection(FIRESTORE_QUEUE_COLLECTION).where(field, "==", value).stream():
        stop_queue_item(db, doc, status, error)


def require_stopped(outcome: str, data: Dict[str, Any] | None, noun: str) -> None:
    """Turn a refused stop into the 404/409 a client can act on."""
    if outcome == "missing":
        raise HTTPException(status_code=404, detail=f"{noun} not found")
    if outcome == "skipped":
        raise HTTPException(
            status_code=409, detail=f"{noun} is not active (status: {(data or {}).get('status') or 'unknown'})"
        )
    if outcome == "conflict":
        raise HTTPException(status_code=409, detail=f"{noun} changed while cancelling; refresh and try again")


def cancel_run(db: Any, run_ref: Any, run_id: str, snapshot: Any = None) -> Dict[str, Any]:
    """Cancel an active run with its queue items and release its race; 409 when it already finished."""
    outcome, data = stop_run(db, run_ref, "cancelled", snapshot=snapshot)
    require_stopped(outcome, data, "Run")
    stop_queue_items(db, "run_id", run_id)
    if data.get("race_id"):
        firestore_helpers._settle_race_after_run_stop(db, str(data["race_id"]), run_id, "cancelled")
    return {"message": "Run cancelled", "run_id": run_id}


def delete_runs(db: Any, run_refs: Iterable[Any]) -> None:
    """Delete runs and their logs; Firestore does not delete subcollections with the parent."""
    batch, writes = db.batch(), 0
    for run_ref in run_refs:
        logs = run_ref.collection(FIRESTORE_RUN_LOGS_SUBCOLLECTION).stream()
        for ref in chain((log.reference for log in logs), (run_ref,)):
            batch.delete(ref)
            writes += 1
            if writes == _MAX_BATCH_WRITES:
                batch.commit()
                batch, writes = db.batch(), 0
    if writes:
        batch.commit()
