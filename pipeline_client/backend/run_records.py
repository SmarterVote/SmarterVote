"""What the worker writes to ``pipeline_runs`` and ``races`` when a run starts and ends."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from shared.config import FIRESTORE_RACES_COLLECTION, FIRESTORE_RUNS_COLLECTION
from shared.firestore_guard import update_with_retry
from shared.run_health import RunFailureReason, RunHealthStatus
from shared.run_status import ACTIVE_RACE_STATUSES, TERMINAL_STATUSES

logger = logging.getLogger("pipeline_worker")


def failed_run_health(reason: RunFailureReason, summary: Optional[str]) -> Dict[str, Any]:
    return {
        "status": RunHealthStatus.FAILED.value,
        "reasons": [reason.value],
        "step_failures": [],
        "summary": summary or None,
    }


def start_run(
    db: Any, run_id: str, race_id: str, item_id: str, runner: str, options: Dict[str, Any], *, resumed: bool
) -> None:
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    run_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
    if resumed:
        run_ref.update({"status": "running", "queue_item_id": item_id, "activity_at": SERVER_TIMESTAMP})
        return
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
            "is_continuation": bool(options.get("is_continuation")),
            "options": options,
            "runner": runner,
            "debug_mode": bool(options.get("debug_mode")),
            "diagnostics_schema_version": 1,
        }
    )


def claim_race(db: Any, race_id: str, run_id: str) -> Optional[str]:
    """Mark the race running for ``run_id``, or return the id of the other active run that owns it."""
    race_ref = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id)
    claim = {"status": "running", "current_run_id": run_id, "race_id": race_id}

    def build(race: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        owned_by_other = race.get("current_run_id") not in (None, "", run_id) and race.get("status") in ACTIVE_RACE_STATUSES
        return None if owned_by_other else claim

    outcome, race = update_with_retry(db, race_ref, build)
    if outcome == "missing":
        race_ref.create(claim)
    elif outcome == "conflict":
        raise RuntimeError(f"Race {race_id} kept changing while run {run_id} claimed it")
    return str(race["current_run_id"]) if outcome == "skipped" else None


def release_race(db: Any, race_id: str, run_id: str, run_status: str, catalog_fields: Optional[Dict[str, Any]] = None) -> None:
    """Record how the run ended on its race, unless a newer run owns the race by now."""
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP, Increment  # type: ignore

    fields: Dict[str, Any] = {
        "race_id": race_id,
        "status": "draft" if run_status == "completed" else run_status,
        "current_run_id": None,
    }
    if run_status != "cancelled":
        fields.update(last_run_id=run_id, last_run_at=SERVER_TIMESTAMP, last_run_status=run_status, total_runs=Increment(1))
    fields.update(catalog_fields or {})
    race_ref = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id)
    try:
        outcome, _ = update_with_retry(db, race_ref, lambda race: fields if race.get("current_run_id") == run_id else None)
    except Exception:
        logger.exception("Could not record run %s on race %s", run_id, race_id)
        return
    if outcome != "updated":
        logger.info("Race %s not updated by run %s: %s", race_id, run_id, outcome)


def finish_run(db: Any, run_id: str, status: str, **fields: Any) -> None:
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    run_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
    try:
        run_ref.update({"status": status, "completed_at": SERVER_TIMESTAMP, "activity_at": SERVER_TIMESTAMP, **fields})
    except Exception:  # includes a run an admin deleted, which must stay deleted
        logger.exception("Could not record that run %s %s", run_id, status)


def fail_abandoned_run(db: Any, item: Dict[str, Any]) -> None:
    """Close the run and race of an item that used up its leases, keeping the result of a run that did finish."""
    run_id, race_id, error = item.get("run_id"), item.get("race_id"), item["error"]
    if not run_id:
        return
    try:
        run_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
        run = run_ref.get()
        status = (run.to_dict() or {}).get("status") if run.exists else None
        if status not in TERMINAL_STATUSES:
            status = "failed"
            if not run.exists:
                run_ref.set({"run_id": run_id, "race_id": race_id})
            health = failed_run_health(RunFailureReason.UNKNOWN_ERROR, error)
            finish_run(db, run_id, status, error=error, run_health=health)
        if race_id:
            release_race(db, race_id, run_id, status)
    except Exception:
        logger.warning("Could not close abandoned run %s", run_id, exc_info=True)
