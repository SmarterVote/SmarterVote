"""Catalog helpers for the race-record admin endpoints: Firestore state against storage and runs."""

import logging
from typing import Any, Dict

import firestore_helpers
import gcs_helpers
from fastapi import HTTPException, Request
from run_service import claim_is_live, run_is_terminal_or_missing, stop_queue_items, stop_run

from shared.config import FIRESTORE_RUNS_COLLECTION
from shared.race_catalog import build_draft_catalog_fields, build_race_summary_fields
from shared.run_status import ACTIVE_RACE_STATUSES, STALE_ACTIVE_RUN_SECONDS, coerce_datetime

# What the catalog holds for a race with no published copy, or no draft.
NO_PUBLISHED_FIELDS: Dict[str, Any] = {
    "published_at": None,
    "published_updated_utc": None,
    "published_contest_stage": None,
    "published_candidate_count": None,
    "published_quality_grade": None,
    "published_catalog_health": None,
}
CATALOG_ERROR = "Race catalog was not updated; recheck the race"
NO_DRAFT_FIELDS: Dict[str, Any] = {
    "draft_updated_at": None,
    "draft_updated_utc": None,
    "draft_contest_stage": None,
    "draft_candidate_count": None,
    "draft_quality_grade": None,
    "draft_catalog_health": None,
}


def _catalog_update_from_storage(race_id: str, race_data: Dict[str, Any] | None = None) -> Dict[str, Any] | None:
    """Catalog fields for the copies in storage, or None when there are none."""
    published_data = gcs_helpers._gcs_get_race_json(race_id, "races")
    draft_data = gcs_helpers._gcs_get_race_json(race_id, "drafts")
    if not isinstance(published_data, dict) and not isinstance(draft_data, dict):
        return None

    base_data = draft_data if isinstance(draft_data, dict) else published_data
    update: Dict[str, Any] = {
        "status": "published" if isinstance(published_data, dict) else "draft",
        "current_run_id": None,
        **build_race_summary_fields(race_id, base_data or {}),
    }

    if isinstance(published_data, dict):
        update.update(firestore_helpers._fs_build_published_catalog_fields(race_id, published_data))
    else:
        update.update(NO_PUBLISHED_FIELDS)

    if isinstance(draft_data, dict):
        update.update(build_draft_catalog_fields(race_id, draft_data))
        update["draft_updated_at"] = update["draft_updated_at"] or (race_data or {}).get("draft_updated_at")
    else:
        update.update(NO_DRAFT_FIELDS)

    return update


def _backfill_catalog_from_storage(race_id: str) -> Dict[str, Any] | None:
    update = _catalog_update_from_storage(race_id)
    if update is None:
        return None
    firestore_helpers._fs_update_race(race_id, update)
    return update


def _recheck_race_status(db: Any, race_id: str, race_data: Dict[str, Any]) -> tuple[Dict[str, Any], bool]:
    """Reconcile one race record with its run and storage; returns the race and whether it changed."""
    run_id = race_data.get("current_run_id")
    if race_data.get("status") in ACTIVE_RACE_STATUSES:
        if run_id and claim_is_live(db, race_data, expire_quiet_work=True):
            return race_data, False
        if run_id:
            error = f"Marked stale by recheck after {STALE_ACTIVE_RUN_SECONDS} seconds without activity"
            stop_run(db, db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id), "failed", error)
            stop_queue_items(db, "run_id", run_id, "failed", error)
        update = _catalog_update_from_storage(race_id, race_data) or {
            "status": "failed",
            "current_run_id": None,
            "last_run_status": "failed",
            "draft_updated_at": None,
            "published_at": None,
        }
    else:
        update = _catalog_update_from_storage(race_id, race_data) or {}
        if run_id and run_is_terminal_or_missing(db, str(run_id)):
            update["current_run_id"] = None
        elif run_id:
            update.pop("current_run_id", None)
        if not update:
            return race_data, False
    firestore_helpers._fs_update_race(race_id, update)
    return {**race_data, **update}, True


def _race_summary(data: Dict[str, Any], fallback_id: str) -> Dict[str, Any]:
    """Build the admin race summary shape expected by the web dashboard."""
    summary = build_race_summary_fields(fallback_id, data)
    return {
        "id": summary.get("race_id") or fallback_id,
        "title": summary.get("title"),
        "office": summary.get("office"),
        "jurisdiction": summary.get("jurisdiction"),
        "state": summary.get("state"),
        "contest_stage": summary.get("contest_stage") or "unknown",
        "election_date": summary.get("election_date") or "",
        "updated_utc": summary.get("updated_utc") or "",
        "candidates": summary.get("candidates") or [],
        "agent_metrics": summary.get("agent_metrics"),
    }


def _newer_iso(left: str | None, right: str | None) -> bool:
    left_at = coerce_datetime(left)
    right_at = coerce_datetime(right)
    if left_at and right_at:
        return left_at > right_at
    return bool(left and left != right)


def _apply_catalog_view(race: Dict[str, Any]) -> Dict[str, Any]:
    draft_exists = bool(race.get("draft_updated_at")) or race.get("status") == "draft"
    published_exists = bool(race.get("published_at")) or bool(race.get("published_updated_utc"))
    draft_updated = race.get("draft_updated_utc") or race.get("draft_updated_at")
    published_updated = race.get("published_updated_utc") or race.get("published_at")

    race["draft_exists"] = draft_exists
    race["published_exists"] = published_exists
    race["has_unpublished_changes"] = bool(
        draft_exists and (not published_exists or _newer_iso(draft_updated, published_updated))
    )

    # The stored status can lag behind the copies the catalog knows about.
    current_status = str(race.get("status") or "")
    if current_status not in ACTIVE_RACE_STATUSES:
        if published_exists:
            race["status"] = "published"
        elif draft_exists:
            race["status"] = "draft"
        elif current_status in ("published", "draft"):
            race["status"] = "empty"

    if published_exists:
        race["catalog_view"] = "published"
        race["contest_stage"] = race.get("published_contest_stage") or race.get("contest_stage") or "unknown"
        race["quality_grade"] = race.get("published_quality_grade")
        race["catalog_health"] = race.get("published_catalog_health") or race.get("catalog_health")
        if race.get("published_candidate_count") is not None:
            race["candidate_count"] = race.get("published_candidate_count")
        if published_updated:
            race["public_updated_utc"] = published_updated
    elif draft_exists:
        race["catalog_view"] = "draft"
        race["contest_stage"] = race.get("draft_contest_stage") or race.get("contest_stage") or "unknown"
        race["quality_grade"] = race.get("draft_quality_grade")
        race["catalog_health"] = race.get("draft_catalog_health") or race.get("catalog_health")
        if race.get("draft_candidate_count") is not None:
            race["candidate_count"] = race.get("draft_candidate_count")

    return race


def _assert_publishable_race(data: Dict[str, Any], race_id: str | None = None) -> None:
    """Block publishing drafts that the review gate explicitly failed."""
    try:
        gcs_helpers._assert_publishable_race(data, race_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc).replace("Race failed", "Draft failed")) from exc


def _update_summaries_index(updates: Dict[str, Any]) -> str | None:
    """Update races/summaries.json, returning an error string instead of raising.

    The race blobs have already changed, so a failure must not skip the catalog and cache updates.
    """
    try:
        gcs_helpers.update_gcs_summaries_json(updates)
    except Exception:
        logging.exception("races/summaries.json update failed for %s", sorted(updates))
        return "summaries.json update failed; see server logs"
    return None


def _change_response(
    race_id: str, action: str, summaries_error: str | None, catalog_updated: bool, retry: str, note: str = ""
) -> Dict[str, Any]:
    """The reply once a race was published, unpublished or deleted; 502 when the public index is stale."""
    catalog_error = {} if catalog_updated else {"catalog_error": CATALOG_ERROR}
    if summaries_error:
        raise HTTPException(
            status_code=502,
            detail={
                "message": f"Race {race_id} was {action} but races/summaries.json was not updated; {retry}",
                action: [race_id],
                "summaries_error": summaries_error,
                **catalog_error,
            },
        )
    return {"message": f"Race {race_id} {action}{note}", "id": race_id, **catalog_error}


def _clear_public_race_cache(request: Request) -> None:
    """Clear the public /races cache and rewrite the live feeds after a published race changed."""
    service = getattr(request.app.state, "publish_service", None)
    clear_cache = getattr(service, "clear_cache", None)
    if callable(clear_cache):
        clear_cache()
    # Imported here because routers.results imports this module.
    from routers.results import refresh_live_feeds

    refresh_live_feeds(service)
