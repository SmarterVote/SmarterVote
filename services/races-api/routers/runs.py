"""Run list, detail, log, cancel and delete endpoints."""

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict

import firestore_helpers
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException
from pipeline_diagnostics import build_diagnostics_bundle
from run_service import cancel_run as cancel_active_run
from run_service import delete_runs, run_is_terminal_or_missing, stop_queue_items, stop_run

from shared.config import (
    FIRESTORE_QUEUE_COLLECTION,
    FIRESTORE_RACES_COLLECTION,
    FIRESTORE_RUN_LOGS_SUBCOLLECTION,
    FIRESTORE_RUNS_COLLECTION,
)
from shared.run_status import (
    ACTIVE_STATUSES,
    INACTIVE_RACE_STATUSES,
    STALE_ACTIVE_RUN_SECONDS,
    TERMINAL_STATUSES,
    coerce_datetime,
    has_live_lease,
    is_stale,
    latest_activity_at,
    log_sort_key,
)

router = APIRouter()
logger = logging.getLogger("races_api")


def _run_sort_key(run: Dict[str, Any]) -> tuple[datetime, str]:
    activity_at = latest_activity_at(run) or datetime.min.replace(tzinfo=timezone.utc)
    return (activity_at, str(run.get("run_id") or ""))


def _derive_logical_duration(run: Dict[str, Any]) -> Dict[str, Any]:
    """Use logical run timestamps instead of the final invocation duration."""
    started_at = coerce_datetime(run.get("started_at"))
    completed_at = coerce_datetime(run.get("completed_at"))
    if started_at and completed_at and completed_at >= started_at:
        run["duration_ms"] = int((completed_at - started_at).total_seconds() * 1000)
    return run


def _ensure_run_health_default(run: Dict[str, Any]) -> Dict[str, Any]:
    """Fill in an "unknown" verdict for unfinished runs and records older than the field."""
    if not isinstance(run.get("run_health"), dict):
        run["run_health"] = {
            "status": "unknown",
            "reasons": [],
            "step_failures": [],
            "summary": (
                None if run.get("status") in ACTIVE_STATUSES | {"continued"} else "Run predates health-verdict tracking"
            ),
        }
    return run


def _collapse_continuation_chains(runs: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Present legacy continuation documents as one logical run."""
    by_id = {str(run.get("run_id")): run for run in runs if run.get("run_id")}
    parent_by_child = {
        str(run["continuation_run_id"]): str(run["run_id"])
        for run in runs
        if run.get("run_id") and run.get("continuation_run_id")
    }

    def root_id(run_id: str) -> str:
        seen: set[str] = set()
        current = run_id
        while current in parent_by_child and current not in seen:
            seen.add(current)
            current = parent_by_child[current]
        return current

    groups: Dict[str, list[Dict[str, Any]]] = {}
    for run_id, run in by_id.items():
        groups.setdefault(root_id(run_id), []).append(run)

    collapsed: list[Dict[str, Any]] = []
    for logical_run_id, group in groups.items():
        ordered = sorted(group, key=_run_sort_key)
        terminal = [run for run in ordered if run.get("status") != "continued"]
        representative = dict((terminal or ordered)[-1])
        if not terminal:
            next_run_id = representative.get("continuation_run_id")
            representative["status"] = "running"
            if next_run_id:
                representative["run_id"] = str(next_run_id)
        starts = [coerce_datetime(run.get("started_at")) for run in group]
        starts = [value for value in starts if value is not None]
        ends = [coerce_datetime(run.get("completed_at") or run.get("continued_at")) for run in group]
        ends = [value for value in ends if value is not None]
        representative["logical_run_id"] = logical_run_id
        representative["continuation_count"] = max(
            int(representative.get("continuation_count") or 0),
            len(group) - 1,
        )
        invocation_run_ids = [str(run["run_id"]) for run in ordered]
        if representative.get("run_id") not in invocation_run_ids:
            invocation_run_ids.append(str(representative["run_id"]))
        representative["invocation_run_ids"] = invocation_run_ids
        if starts:
            representative["started_at"] = min(starts).isoformat()
        if starts and ends:
            representative["duration_ms"] = int((max(ends) - min(starts)).total_seconds() * 1000)
        collapsed.append(_derive_logical_duration(representative))
    return collapsed


def _has_live_queue_lease(db: Any, run_id: str, now: datetime) -> bool:
    """Return True when the run's queue item is leased by a worker or still waiting for one."""
    try:
        docs = db.collection(FIRESTORE_QUEUE_COLLECTION).where("run_id", "==", run_id).limit(20).stream()
        items = [doc.to_dict() or {} for doc in docs]
    except Exception:
        logger.exception("Unable to verify queue lease for run %s; preserving active state", run_id)
        return True
    return any(item.get("status") == "pending" or has_live_lease(item, now) for item in items)


def _project_active_run(db: Any, run: Dict[str, Any], now: datetime) -> Dict[str, Any] | None:
    """Project active state for a GET response without mutating Firestore."""
    run_id = run.get("run_id")
    if not run_id or run.get("status") not in ACTIVE_STATUSES:
        return run

    race_id = run.get("race_id") or (run.get("payload") or {}).get("race_id")

    if race_id:
        try:
            race_doc = db.collection(FIRESTORE_RACES_COLLECTION).document(str(race_id)).get()
            race_data = firestore_helpers._doc_to_plain(race_doc)
        except Exception:
            logger.exception("Unable to read race %s while normalizing run %s", race_id, run_id)
            race_data = None
        if race_data:
            race_status = race_data.get("status")
            current_run_id = race_data.get("current_run_id")
            if race_status in INACTIVE_RACE_STATUSES and current_run_id and current_run_id != run_id:
                if run_is_terminal_or_missing(db, str(current_run_id)):
                    return run
                return None

    if is_stale(run, now) and not _has_live_queue_lease(db, str(run_id), now):
        return None

    return run


def _reconcile_active_run(db: Any, run: Dict[str, Any], now: datetime) -> str | None:
    """Persist stale/superseded state from an explicit mutation endpoint."""
    run_id = str(run.get("run_id") or "")
    if not run_id or run.get("status") not in ACTIVE_STATUSES:
        return None
    race_id = run.get("race_id") or (run.get("payload") or {}).get("race_id")
    status: str | None = None
    error: str | None = None
    if race_id:
        race_doc = db.collection(FIRESTORE_RACES_COLLECTION).document(str(race_id)).get()
        race_data = firestore_helpers._doc_to_plain(race_doc) or {}
        current_run_id = race_data.get("current_run_id")
        if (
            race_data.get("status") in INACTIVE_RACE_STATUSES
            and current_run_id
            and current_run_id != run_id
            and not run_is_terminal_or_missing(db, str(current_run_id))
        ):
            status = "cancelled"
            error = f"Superseded by race current_run_id {current_run_id}"
    if status is None and is_stale(run, now) and not _has_live_queue_lease(db, run_id, now):
        status = "failed"
        error = f"Reconciled stale run after {STALE_ACTIVE_RUN_SECONDS} seconds without activity"
    if status is None:
        return None

    outcome, _ = stop_run(db, db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id), status, error)
    if outcome != "updated":
        return None
    stop_queue_items(db, "run_id", run_id, status, error)
    return status


# New run docs all carry ``activity_at``, so the set without it only shrinks and is safe to cache briefly.
_LEGACY_RUNS_CACHE_SECONDS = int(os.getenv("LEGACY_RUNS_CACHE_SECONDS", "600"))
_legacy_runs_cache: Dict[tuple[int, int], tuple[float, Any, list[Dict[str, Any]]]] = {}


def _invalidate_legacy_runs_cache() -> None:
    _legacy_runs_cache.clear()


def _legacy_runs_without_activity(db: Any, runs_ref: Any, limit: int) -> list[Dict[str, Any]]:
    """Return run docs that lack ``activity_at`` (so the canonical query skips them)."""
    key = (id(db), limit)
    cached = _legacy_runs_cache.get(key)
    now = time.monotonic()
    if cached and cached[1] is db and now - cached[0] < _LEGACY_RUNS_CACHE_SECONDS:
        return [dict(run) for run in cached[2]]
    docs = runs_ref.order_by("started_at", direction="DESCENDING").limit(limit).stream()
    legacy = [r for r in (firestore_helpers._doc_to_plain(d) for d in docs) if r is not None and not r.get("activity_at")]
    if len(_legacy_runs_cache) > 16:
        _legacy_runs_cache.clear()
    _legacy_runs_cache[key] = (now, db, legacy)
    return [dict(run) for run in legacy]


@router.get("/runs", dependencies=[Depends(verify_token)])
def list_runs(limit: int = 50) -> Dict[str, Any]:
    """List recent pipeline runs, newest first.

    Runs without ``activity_at`` are only read when the newer ones do not fill the page.
    """
    limit = max(1, min(limit, 500))

    db = firestore_helpers._get_fs()
    runs_ref = db.collection(FIRESTORE_RUNS_COLLECTION)
    try:
        docs = runs_ref.order_by("activity_at", direction="DESCENDING").limit(limit).stream()
        runs = [r for r in (firestore_helpers._doc_to_plain(d) for d in docs) if r is not None]
    except Exception:
        logger.exception("Unable to query canonical run activity timestamps")
        runs = []
    if len(runs) < limit:
        try:
            runs.extend(_legacy_runs_without_activity(db, runs_ref, limit))
        except Exception:
            logger.exception("Unable to query legacy run timestamps")

    active_docs = db.collection(FIRESTORE_RUNS_COLLECTION).where("status", "in", sorted(ACTIVE_STATUSES)).limit(500).stream()
    active_runs = [firestore_helpers._doc_to_plain(d) for d in active_docs]
    active_runs = [r for r in active_runs if r is not None]
    now = datetime.now(timezone.utc)
    active_runs = [r for r in (_project_active_run(db, r, now) for r in active_runs) if r is not None]

    merged: Dict[str, Dict[str, Any]] = {}
    for run in runs + active_runs:
        run_id = run.get("run_id")
        if run_id:
            merged[str(run_id)] = run

    ordered = sorted(_collapse_continuation_chains(list(merged.values())), key=_run_sort_key, reverse=True)
    ordered = [_ensure_run_health_default(r) for r in ordered]
    active = sum(1 for r in active_runs if r.get("status") in ACTIVE_STATUSES)
    return {"runs": ordered[:limit], "active_count": active, "total_count": len(ordered)}


@router.get("/runs/active", dependencies=[Depends(verify_token)])
def list_active_runs() -> Dict[str, Any]:
    """List currently running or pending pipeline runs."""
    db = firestore_helpers._get_fs()
    docs = db.collection(FIRESTORE_RUNS_COLLECTION).where("status", "in", sorted(ACTIVE_STATUSES)).limit(500).stream()
    runs = [firestore_helpers._doc_to_plain(d) for d in docs]
    runs = [r for r in runs if r is not None]
    now = datetime.now(timezone.utc)
    runs = [r for r in (_project_active_run(db, r, now) for r in runs) if r is not None]
    runs = [_ensure_run_health_default(r) for r in runs]
    return {"runs": runs, "count": len(runs)}


@router.post("/runs/reconcile", dependencies=[Depends(verify_token)])
def reconcile_active_runs() -> Dict[str, Any]:
    """Explicitly reconcile stale/superseded active runs."""
    db = firestore_helpers._get_fs()
    docs = db.collection(FIRESTORE_RUNS_COLLECTION).where("status", "in", sorted(ACTIVE_STATUSES)).limit(500).stream()
    runs = [r for r in (firestore_helpers._doc_to_plain(doc) for doc in docs) if r is not None]
    now = datetime.now(timezone.utc)
    outcomes = [_reconcile_active_run(db, run, now) for run in runs]
    return {
        "checked": len(runs),
        "failed": outcomes.count("failed"),
        "cancelled": outcomes.count("cancelled"),
    }


@router.get("/runs/{run_id}", dependencies=[Depends(verify_token)])
def get_run(run_id: str) -> Dict[str, Any]:
    """Get details of a specific run from Firestore."""
    db = firestore_helpers._get_fs()
    doc = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id).get()
    data = firestore_helpers._doc_to_plain(doc)
    if data is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _ensure_run_health_default(_derive_logical_duration(data))


@router.get("/runs/{run_id}/diagnostics", dependencies=[Depends(verify_token)])
def get_run_diagnostics(run_id: str) -> Dict[str, Any]:
    """Export a sanitized bundle suitable for offline pipeline diagnosis."""
    db = firestore_helpers._get_fs()
    bundle = build_diagnostics_bundle(run_id, db)
    if bundle is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return bundle


@router.get("/runs/{run_id}/logs", dependencies=[Depends(verify_token)])
def get_run_logs(
    run_id: str,
    since: int = 0,
    limit: int = 1000,
    cursor: str | None = None,
    tail: bool = False,
) -> Dict[str, Any]:
    """Return one page of logs, oldest first.

    Poll forward with ``cursor`` set to the last ``next_cursor``. ``tail=true`` returns the newest ``limit``
    entries, ``truncated`` when older ones exist. ``since`` (a numeric offset) reads the whole log every time.
    """
    db = firestore_helpers._get_fs()
    logs_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id).collection(FIRESTORE_RUN_LOGS_SUBCOLLECTION)
    limit = max(1, min(limit, 5000))

    if tail:
        docs = list(logs_ref.order_by("__name__", direction="DESCENDING").limit(limit).stream())
        docs.reverse()
        entries = []
        for doc in docs:
            entry = firestore_helpers._doc_to_plain(doc)
            if entry is not None:
                entry.setdefault("id", str(getattr(doc, "id", "")))
                entries.append(entry)
        return {
            "logs": entries,
            "total": len(entries),
            "next_cursor": str(getattr(docs[-1], "id", "")) if docs else None,
            "has_more": False,
            "truncated": len(docs) == limit,
        }

    if cursor is not None or since == 0:
        query = logs_ref.order_by("__name__")
        if cursor:
            query = query.start_after({"__name__": cursor})
        docs = list(query.limit(limit).stream())
        entries = []
        for doc in docs:
            entry = firestore_helpers._doc_to_plain(doc)
            if entry is not None:
                entry.setdefault("id", str(getattr(doc, "id", "")))
                entries.append(entry)
        next_cursor = str(getattr(docs[-1], "id", cursor or "")) if docs else cursor
        return {
            "logs": entries,
            "total": since + len(entries),
            "next_cursor": next_cursor,
            "has_more": len(docs) == limit,
        }

    entries = [firestore_helpers._doc_to_plain(doc) for doc in logs_ref.stream()]
    entries = [entry for entry in entries if entry is not None]
    entries.sort(key=log_sort_key)
    sliced = entries[since : since + limit] if since < len(entries) else []
    return {"logs": sliced, "total": len(entries), "next_cursor": None, "has_more": False}


@router.delete("/runs", dependencies=[Depends(verify_token)])
def prune_runs() -> Dict[str, Any]:
    """Delete up to 500 finished runs and their logs."""
    db = firestore_helpers._get_fs()
    runs_ref = db.collection(FIRESTORE_RUNS_COLLECTION)
    docs = list(runs_ref.where("status", "in", sorted(TERMINAL_STATUSES)).limit(500).stream())

    delete_runs(db, [doc.reference for doc in docs])
    _invalidate_legacy_runs_cache()
    return {"message": f"Pruned {len(docs)} finished runs", "count": len(docs)}


@router.post("/runs/{run_id}/cancel", dependencies=[Depends(verify_token)])
def cancel_run(run_id: str) -> Dict[str, Any]:
    """Cancel an active run. Never deletes: a finished run gets a 409, so a stale button cannot lose its history."""
    db = firestore_helpers._get_fs()
    doc_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
    return cancel_active_run(db, doc_ref, run_id)


@router.delete("/runs/{run_id}", dependencies=[Depends(verify_token)])
def cancel_or_delete_run(run_id: str, cancel_only: bool = False) -> Dict[str, Any]:
    """Cancel an active run or delete a finished one; ``cancel_only`` refuses the delete with a 409."""
    db = firestore_helpers._get_fs()
    doc_ref = db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id)
    doc = doc_ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Run not found")
    data = doc.to_dict() or {}
    status = data.get("status", "")
    if status in ACTIVE_STATUSES:
        return cancel_active_run(db, doc_ref, run_id, snapshot=doc)
    if cancel_only:
        raise HTTPException(status_code=409, detail=f"Run is not active (status: {status or 'unknown'})")
    delete_runs(db, [doc_ref])
    _invalidate_legacy_runs_cache()
    return {"message": "Run deleted", "run_id": run_id}
