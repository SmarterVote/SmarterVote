"""Per-race run history endpoints (list/get/cancel-or-delete a run for one race)."""

import logging
from typing import Any, Dict, List

import firestore_helpers
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException
from request_models import validate_race_id
from routers.runs import _invalidate_legacy_runs_cache
from run_service import cancel_run, delete_runs

from shared.config import FIRESTORE_RACE_RUNS_SUBCOLLECTION, FIRESTORE_RACES_COLLECTION, FIRESTORE_RUNS_COLLECTION
from shared.run_status import ACTIVE_STATUSES

router = APIRouter()
logger = logging.getLogger("races_api")

_MAX_UNORDERED_RUNS = 500


def _run_belongs_to_race(run_data: Dict[str, Any], race_id: str) -> bool:
    """A canonical pipeline_runs doc is only addressable under its own race's path."""
    return str(run_data.get("race_id") or "") == race_id


def _canonical_runs(db: Any, race_id: str, limit: int) -> List[Dict[str, Any]]:
    query = db.collection(FIRESTORE_RUNS_COLLECTION).where("race_id", "==", race_id)
    try:
        docs = list(query.order_by("activity_at", direction="DESCENDING").limit(limit).stream())
    except Exception:
        # The composite index is still building.
        logger.exception("Unable to query runs of %s by activity", race_id)
        docs = []
    if len(docs) < limit:
        # The ordered query skips legacy runs, which have no ``activity_at``.
        docs = list(query.limit(_MAX_UNORDERED_RUNS).stream())
    return [{"run_id": doc.id, **data} for doc in docs if (data := firestore_helpers._doc_to_plain(doc))]


@router.get("/api/races/{race_id}/runs", dependencies=[Depends(verify_token)])
def list_race_runs(race_id: str, limit: int = 20) -> Dict[str, Any]:
    """List archived and canonical runs for a specific race from Firestore."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    limit = max(1, min(limit, 100))
    sub_docs = (
        db.collection(FIRESTORE_RACES_COLLECTION)
        .document(race_id)
        .collection(FIRESTORE_RACE_RUNS_SUBCOLLECTION)
        .order_by("started_at", direction="DESCENDING")
        .limit(limit)
        .stream()
    )
    runs_by_id: Dict[str, Dict[str, Any]] = {}
    for d in sub_docs:
        data = firestore_helpers._doc_to_plain(d)
        if data:
            runs_by_id[str(data.get("run_id") or getattr(d, "id", ""))] = data

    for data in _canonical_runs(db, race_id, limit):
        runs_by_id[str(data["run_id"])] = data

    runs = list(runs_by_id.values())
    runs.sort(
        key=lambda run: (
            run.get("status") in ACTIVE_STATUSES,
            str(run.get("started_at") or run.get("created_at") or ""),
        ),
        reverse=True,
    )
    return {"runs": runs[:limit], "count": len(runs[:limit])}


@router.get("/api/races/{race_id}/runs/{run_id}", dependencies=[Depends(verify_token)])
def get_race_run(race_id: str, run_id: str) -> Dict[str, Any]:
    """Get details of a specific run for a race."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    doc = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id).get()
    data = firestore_helpers._doc_to_plain(doc)
    if data and _run_belongs_to_race(data, race_id):
        return data
    doc = (
        db.collection(FIRESTORE_RACES_COLLECTION)
        .document(race_id)
        .collection(FIRESTORE_RACE_RUNS_SUBCOLLECTION)
        .document(run_id)
        .get()
    )
    data = firestore_helpers._doc_to_plain(doc)
    if data is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return data


@router.delete("/api/races/{race_id}/runs/{run_id}", dependencies=[Depends(verify_token)])
def delete_race_run(race_id: str, run_id: str) -> Dict[str, Any]:
    """Cancel or delete a run for a race."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    run_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
    run_doc = run_ref.get()
    if run_doc.exists and _run_belongs_to_race(run_doc.to_dict() or {}, race_id):
        if (run_doc.to_dict() or {}).get("status") in ACTIVE_STATUSES:
            return cancel_run(db, run_ref, run_id, snapshot=run_doc)
        delete_runs(db, [run_ref])
        _invalidate_legacy_runs_cache()
        return {"message": "Run deleted", "run_id": run_id}
    sub_ref = (
        db.collection(FIRESTORE_RACES_COLLECTION)
        .document(race_id)
        .collection(FIRESTORE_RACE_RUNS_SUBCOLLECTION)
        .document(run_id)
    )
    if sub_ref.get().exists:
        sub_ref.delete()
        return {"message": "Run deleted", "run_id": run_id}
    raise HTTPException(status_code=404, detail="Run not found")
