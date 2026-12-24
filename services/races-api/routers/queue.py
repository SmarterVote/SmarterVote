"""Queue management endpoints.

GET /api/queue also accepts the queue-backlog Cloud Scheduler service account's OIDC token.
"""

import logging
from typing import Any, Dict

import firestore_helpers
from auth import verify_token, verify_token_or_scheduler
from fastapi import APIRouter, Depends, HTTPException
from request_models import RaceQueueRequest, validate_race_id
from routers.research_program import assert_race_admitted
from run_service import enqueue_race, require_stopped, run_is_terminal_or_missing, stop_queue_item

from shared.config import FIRESTORE_QUEUE_COLLECTION, FIRESTORE_RACES_COLLECTION, FIRESTORE_RUNS_COLLECTION
from shared.pipeline_config import PIPELINE_STEP_LABELS, PIPELINE_STEP_ORDER, PIPELINE_STEP_WEIGHTS
from shared.run_status import ACTIVE_STATUSES, INACTIVE_RACE_STATUSES, TERMINAL_STATUSES, queue_ttl_at

router = APIRouter()
logger = logging.getLogger("races_api")

_PIPELINE_STEPS = list(PIPELINE_STEP_ORDER)
_PIPELINE_STEP_DETAILS = [
    {"id": step, "label": PIPELINE_STEP_LABELS[step], "weight": PIPELINE_STEP_WEIGHTS[step]} for step in PIPELINE_STEP_ORDER
]


def _normalize_continuation_ancestors(items: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Do not report parent queue items as active after a continuation exists."""
    parent_item_ids = {item.get("parent_queue_item_id") for item in items if item.get("parent_queue_item_id")}
    parent_run_ids = {item.get("parent_run_id") for item in items if item.get("parent_run_id")}
    normalized = []
    for item in items:
        next_item = dict(item)
        is_parent = next_item.get("id") in parent_item_ids or next_item.get("run_id") in parent_run_ids
        if is_parent and next_item.get("status") in ACTIVE_STATUSES:
            next_item["status"] = "continued"
        normalized.append(next_item)
    return normalized


def _normalize_terminal_run_items(db: Any, items: list[Dict[str, Any]], *, persist: bool = False) -> list[Dict[str, Any]]:
    """Project authoritative run/race state, optionally persisting reconciliation."""
    runs_ref = db.collection(FIRESTORE_RUNS_COLLECTION)
    queue_ref = db.collection(FIRESTORE_QUEUE_COLLECTION)
    races_ref = db.collection(FIRESTORE_RACES_COLLECTION)
    normalized = []
    for item in items:
        next_item = dict(item)
        if next_item.get("status") in ACTIVE_STATUSES and next_item.get("run_id"):
            updates = None
            try:
                run_doc = runs_ref.document(str(next_item["run_id"])).get()
                run_data = firestore_helpers._doc_to_plain(run_doc)
            except Exception:
                run_data = None
            run_status = (run_data or {}).get("status")
            if run_status in TERMINAL_STATUSES:
                updates = {"status": run_status, "ttl_at": queue_ttl_at()}
                for field in ("completed_at", "error", "artifact_id", "duration_ms"):
                    if (run_data or {}).get(field) is not None:
                        updates[field] = run_data[field]
            elif next_item.get("race_id"):
                try:
                    race_doc = races_ref.document(str(next_item["race_id"])).get()
                    race_data = firestore_helpers._doc_to_plain(race_doc)
                except Exception:
                    race_data = None
                race_status = (race_data or {}).get("status")
                current_run_id = (race_data or {}).get("current_run_id")
                if race_status in INACTIVE_RACE_STATUSES and current_run_id and current_run_id != next_item.get("run_id"):
                    if run_is_terminal_or_missing(db, str(current_run_id)):
                        if persist:
                            firestore_helpers._fs_update_race(str(next_item["race_id"]), {"current_run_id": None})
                    else:
                        updates = {
                            "status": "cancelled",
                            "error": f"Superseded by race current_run_id {current_run_id}",
                            "ttl_at": queue_ttl_at(),
                        }
            if updates:
                next_item.update(updates)
                item_id = next_item.get("id")
                if persist and item_id:
                    try:
                        queue_ref.document(str(item_id)).update(updates)
                    except Exception:
                        logger.exception("Unable to persist reconciled queue item %s", item_id)
        normalized.append(next_item)
    return normalized


@router.get("/steps", dependencies=[Depends(verify_token)])
async def list_steps() -> Dict[str, Any]:
    """Return the ordered list of available pipeline steps."""
    return {"steps": _PIPELINE_STEPS, "step_details": _PIPELINE_STEP_DETAILS}


# The scheduler polls this to emit pipeline_queue_depth.
@router.get("/api/queue", dependencies=[Depends(verify_token_or_scheduler)])
def get_queue(active_only: bool = False, limit: int = 200) -> Dict[str, Any]:
    """List queue items from Firestore.

    When ``active_only=true``, only pending/running items are returned.
    """
    db = firestore_helpers._get_fs()
    limit = max(1, min(limit, 500))
    query = db.collection(FIRESTORE_QUEUE_COLLECTION)
    if active_only:
        query = query.where("status", "in", sorted(ACTIVE_STATUSES))
    docs = query.order_by("created_at", direction="DESCENDING").limit(limit).stream()
    items = [firestore_helpers._doc_to_plain(d) for d in docs]
    items = [i for i in items if i is not None]
    items.reverse()
    items = _normalize_continuation_ancestors(items)
    items = _normalize_terminal_run_items(db, items)
    if active_only:
        items = [item for item in items if item.get("status") in ACTIVE_STATUSES]
    running = sum(1 for i in items if i.get("status") == "running")
    pending = sum(1 for i in items if i.get("status") == "pending")
    # The queue-backlog alert parses this line: keep its shape in step with value_extractor in infra/monitoring.tf.
    logger.info("pipeline_queue_depth pending=%d running=%d", pending, running)
    return {"items": items, "running": running > 0, "pending": pending}


@router.post("/api/queue/reconcile", dependencies=[Depends(verify_token)])
def reconcile_queue() -> Dict[str, Any]:
    """Explicitly persist queue state derived from authoritative run records."""
    db = firestore_helpers._get_fs()
    query = db.collection(FIRESTORE_QUEUE_COLLECTION).where("status", "in", sorted(ACTIVE_STATUSES)).limit(500)
    items = [item for item in (firestore_helpers._doc_to_plain(doc) for doc in query.stream()) if item is not None]
    reconciled = _normalize_terminal_run_items(db, items, persist=True)
    changed = sum(1 for before, after in zip(items, reconciled) if before.get("status") != after.get("status"))
    return {"checked": len(items), "changed": changed}


@router.post("/api/races/queue", dependencies=[Depends(verify_token)])
def queue_races(request: RaceQueueRequest) -> Dict[str, Any]:
    """Queue races for the local Docker worker or a Cloud Run Job; one bad race does not stop the others."""
    db = firestore_helpers._get_fs()
    options = request.options.model_dump(exclude_none=True) if request.options else {}
    added = []
    errors = []
    seen_race_ids = set()

    for raw_id in request.race_ids:
        race_id = raw_id.strip()
        if not race_id:
            continue
        if race_id in seen_race_ids:
            errors.append({"race_id": race_id, "error": "Duplicate race_id in request"})
            continue
        seen_race_ids.add(race_id)
        try:
            validate_race_id(race_id)
        except HTTPException:
            errors.append({"race_id": race_id, "error": "Invalid race_id format"})
            continue
        try:
            assert_race_admitted(db, race_id, "queue")
            item = enqueue_race(db, race_id, options)
            added.append({key: item[key] for key in ("id", "race_id", "run_id", "status", "runner", "dispatch")})
        except HTTPException as exc:
            errors.append({"race_id": race_id, "error": exc.detail})
        except Exception:
            logger.exception("Failed to queue race %s", race_id)
            errors.append({"race_id": race_id, "error": "Failed to queue race; see server logs"})

    return {"added": added, "errors": errors}


@router.delete("/api/queue/finished", dependencies=[Depends(verify_token)])
def clear_finished_queue() -> Dict[str, Any]:
    """Delete completed/failed/cancelled queue items."""
    db = firestore_helpers._get_fs()
    removed = 0
    docs = db.collection(FIRESTORE_QUEUE_COLLECTION).where("status", "in", sorted(TERMINAL_STATUSES)).limit(500).stream()
    for doc in docs:
        doc.reference.delete()
        removed += 1
    return {"removed": removed}


@router.delete("/api/queue/pending", dependencies=[Depends(verify_token)])
def clear_pending_queue() -> Dict[str, Any]:
    """Cancel every queue item no worker has started; an item claimed meanwhile is left alone."""
    db = firestore_helpers._get_fs()
    removed = 0
    for doc in db.collection(FIRESTORE_QUEUE_COLLECTION).where("status", "==", "pending").limit(500).stream():
        outcome, data = stop_queue_item(db, doc, only={"pending"})
        if outcome != "updated":
            continue
        removed += 1
        if data.get("race_id"):
            firestore_helpers._settle_race_after_run_stop(db, str(data["race_id"]), data.get("run_id"), "idle")
    return {"removed": removed}


@router.delete("/api/queue/{item_id}", dependencies=[Depends(verify_token)])
def remove_queue_item(item_id: str, force: bool = False) -> Dict[str, Any]:
    """Cancel an active queue item or delete a finished one; ``force`` deletes it in any state."""
    db = firestore_helpers._get_fs()
    doc = db.collection(FIRESTORE_QUEUE_COLLECTION).document(item_id).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Queue item not found")
    data = doc.to_dict() or {}
    status = data.get("status", "")
    settled_status = "cancelled"

    if force:
        doc.reference.delete()
        action = "force_removed"
    elif status in TERMINAL_STATUSES:
        doc.reference.delete()
        return {"ok": True, "action": "removed", "id": item_id}
    else:
        outcome, latest = stop_queue_item(db, doc)
        require_stopped(outcome, latest, "Queue item")
        action = "cancelled"
        settled_status = "idle" if status == "pending" else "cancelled"
    if data.get("race_id"):
        firestore_helpers._settle_race_after_run_stop(db, str(data["race_id"]), data.get("run_id"), settled_status)
    return {"ok": True, "action": action, "id": item_id}
