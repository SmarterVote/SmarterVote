"""Firestore helpers for the races-api admin backend."""

import logging
import os
from typing import Any, Callable, Dict, Optional

from fastapi import HTTPException

from shared.config import FIRESTORE_RACES_COLLECTION
from shared.firestore_guard import update_if_unchanged, update_with_retry
from shared.race_catalog import build_race_summary_fields, build_versioned_catalog_fields
from shared.run_status import ACTIVE_RACE_STATUSES

_FIRESTORE_PROJECT = os.getenv("FIRESTORE_PROJECT") or os.getenv("PROJECT_ID")

# Module-level singleton — tests reset this to None to force re-creation.
_fs_db = None


def _get_fs() -> Any:
    """Return a lazily-initialised Firestore client, or raise 503 if unavailable."""
    global _fs_db
    if _fs_db is not None:
        return _fs_db
    try:
        from google.cloud import firestore  # type: ignore

        _fs_db = firestore.Client(project=_FIRESTORE_PROJECT) if _FIRESTORE_PROJECT else firestore.Client()
        return _fs_db
    except Exception as exc:
        logging.exception("Firestore client initialization failed")
        raise HTTPException(status_code=503, detail="Firestore unavailable") from exc


def _ts_to_str(v: Any) -> Any:
    """Convert Firestore/datetime timestamps to ISO strings."""
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def _strip_quality_score(value: Any) -> Any:
    """Remove legacy race-level quality_score fields from Firestore payloads."""
    if isinstance(value, dict):
        return {k: _strip_quality_score(v) for k, v in value.items() if k != "quality_score"}
    if isinstance(value, list):
        return [_strip_quality_score(v) for v in value]
    return value


def _doc_to_plain(doc: Any) -> Optional[Dict[str, Any]]:
    """Convert a Firestore DocumentSnapshot to a JSON-serialisable dict, or None."""
    if not doc.exists:
        return None
    raw = doc.to_dict() or {}
    plain = {k: _ts_to_str(v) for k, v in raw.items()}
    return _strip_quality_score(plain)


def _fs_update_race(race_id: str, fields: Dict[str, Any]) -> None:
    """Merge fields into the races/{race_id} Firestore document (best-effort)."""
    try:
        from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

        fields = _strip_quality_score(dict(fields))
        fields.setdefault("updated_at", SERVER_TIMESTAMP)
        if fields.get("race_id") is None:
            fields["race_id"] = race_id
        _get_fs().collection(FIRESTORE_RACES_COLLECTION).document(race_id).set(fields, merge=True)
    except Exception as exc:
        logging.warning("Firestore race update %s failed: %s", race_id, exc)


def _fs_build_draft_catalog_fields(race_id: str, race_data: Dict[str, Any]) -> Dict[str, Any]:
    fields = build_race_summary_fields(race_id, race_data)
    fields.update(build_versioned_catalog_fields("draft", race_data))
    fields["draft_updated_at"] = race_data.get("updated_utc")
    return fields


def _fs_build_published_catalog_fields(race_id: str, race_data: Dict[str, Any]) -> Dict[str, Any]:
    fields = build_race_summary_fields(race_id, race_data)
    fields.update(build_versioned_catalog_fields("published", race_data))
    fields["published_at"] = race_data.get("updated_utc")
    return fields


def _claim_race_for_run(
    db: Any, race_id: str, run_id: str, is_live: Callable[[Dict[str, Any]], bool] | None = None, attempts: int = 3
) -> str | None:
    """Atomically mark ``races/{race_id}`` queued for ``run_id``.

    The "already queued/running?" check and the claim are one conditional write (``create()``, or an
    update guarded by the snapshot's ``last_update_time``), so two requests cannot both enqueue a paid run.
    ``is_live(race)`` may say an active race's run is dead, which lets this claim replace it.

    Returns None when claimed, otherwise the reason the race was not claimed.
    """
    from google.api_core import exceptions as gexc  # type: ignore
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    race_ref = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id)
    fields: Dict[str, Any] = {"status": "queued", "current_run_id": run_id, "updated_at": SERVER_TIMESTAMP}
    for _ in range(attempts):
        snapshot = race_ref.get()
        if getattr(snapshot, "exists", False) is not True:
            try:
                race_ref.create({**fields, "race_id": race_id})
                return None
            except gexc.Conflict:  # AlreadyExists: another request created it first
                continue
        data = snapshot.to_dict() or {}
        if data.get("status") in ACTIVE_RACE_STATUSES and (is_live is None or is_live(data)):
            return f"Race is already {data.get('status')}"
        if update_if_unchanged(db, race_ref, snapshot, fields):
            return None
    return "Race changed concurrently; retry"


def _settle_race_after_run_stop(db: Any, race_id: str, run_id: str | None, default_status: str) -> str:
    """Return a race to its published or draft copy, else ``default_status``, after its run stopped.

    Only touches a race still queued or running for ``run_id`` (or with no run pointer), so stopping a
    superseded run never clobbers a newer one. Returns the ``update_with_retry`` outcome.
    """
    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    def build(race_data: Dict[str, Any]) -> Dict[str, Any] | None:
        if race_data.get("status") not in ACTIVE_RACE_STATUSES:
            return None
        current = race_data.get("current_run_id")
        if run_id and current and str(current) != str(run_id):
            return None
        return {
            "status": (
                "published"
                if race_data.get("published_at")
                else "draft"
                if race_data.get("draft_updated_at")
                else default_status
            ),
            "current_run_id": None,
            "updated_at": SERVER_TIMESTAMP,
        }

    race_ref = db.collection(FIRESTORE_RACES_COLLECTION).document(str(race_id))
    try:
        outcome, _ = update_with_retry(db, race_ref, build)
    except Exception as exc:
        logging.warning("Firestore race settle %s failed: %s", race_id, exc)
        return "error"
    if outcome == "conflict":
        logging.warning("Race %s changed concurrently while settling stopped run %s", race_id, run_id)
    return outcome
