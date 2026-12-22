"""Draft delete, publish, unpublish, and batch-publish endpoints."""

import logging
from datetime import datetime, timezone
from typing import Any, Dict

import firestore_helpers
import gcs_helpers
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException, Request
from request_models import BatchPublishRequest, validate_race_id
from routers import races_admin as _races_admin_pkg
from routers.research_program import assert_race_admitted

from .helpers import NO_DRAFT_FIELDS, NO_PUBLISHED_FIELDS, _clear_public_race_cache, _update_summaries_index

router = APIRouter()
logger = logging.getLogger("races_api")


def _published_catalog_update(race_id: str, data: Dict[str, Any], draft_removed: bool) -> Dict[str, Any]:
    """Catalog fields after publishing; keeps the draft fields when a newer draft survived."""
    return {
        "status": "published",
        "current_run_id": None,
        **firestore_helpers._fs_build_published_catalog_fields(race_id, data),
        **(NO_DRAFT_FIELDS if draft_removed else {}),
    }


def _archive_or_503(race_id: str, prefix: str, label: str) -> None:
    try:
        gcs_helpers._gcs_archive_active_if_present(race_id, prefix, label)
    except RuntimeError as exc:
        logger.exception("Archiving %s/%s failed; delete aborted", prefix, race_id)
        raise HTTPException(status_code=503, detail=f"Could not archive the {label} copy; nothing was deleted") from exc


@router.delete("/api/races/{race_id}/draft", dependencies=[Depends(verify_token)])
def delete_draft_race(race_id: str) -> Dict[str, Any]:
    """Archive and delete a race's draft, then update its catalog record."""
    validate_race_id(race_id)
    _archive_or_503(race_id, "drafts", "draft")
    if not gcs_helpers._gcs_delete_race_json(race_id, "drafts"):
        raise HTTPException(status_code=404, detail="Draft not found")
    published = gcs_helpers._gcs_get_race_json(race_id, "races")
    update: Dict[str, Any] = {
        "status": "empty" if published is None else "published",
        **NO_DRAFT_FIELDS,
    }
    if published is not None:
        update.update(firestore_helpers._fs_build_published_catalog_fields(race_id, published))
    firestore_helpers._fs_update_race(race_id, update)
    return {"message": f"Draft {race_id} deleted", "id": race_id}


@router.post("/api/races/{race_id}/publish", dependencies=[Depends(verify_token)])
def publish_race(request: Request, race_id: str) -> Dict[str, Any]:
    """Publish a race (copy draft -> published in GCS)."""
    validate_race_id(race_id)
    assert_race_admitted(firestore_helpers._get_fs(), race_id, "publish")
    data = gcs_helpers._gcs_get_race_json(race_id, "drafts")
    if data is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    _races_admin_pkg._assert_publishable_race(data, race_id)
    draft_removed = gcs_helpers.publish_race_to_gcs(race_id, data)
    firestore_helpers._fs_update_race(race_id, _published_catalog_update(race_id, data, draft_removed))
    summaries_error = _update_summaries_index({race_id: data})
    _clear_public_race_cache(request)
    if summaries_error:
        raise HTTPException(
            status_code=502,
            detail={
                "message": f"Race {race_id} was published but races/summaries.json was not updated; retry the index update",
                "published": [race_id],
                "summaries_error": summaries_error,
            },
        )
    return {"message": f"Race {race_id} published", "id": race_id}


@router.post("/api/races/{race_id}/unpublish", dependencies=[Depends(verify_token)])
def unpublish_race(request: Request, race_id: str) -> Dict[str, Any]:
    """Take a race off the public site, leaving its draft, or the published copy as the draft.

    A retry after the blob is gone still removes the index entry before the 404,
    so a failed index update can be repaired.
    """
    validate_race_id(race_id)
    draft = gcs_helpers._gcs_get_race_json(race_id, "drafts")
    _archive_or_503(race_id, "races", "published")
    if draft is None:
        draft = gcs_helpers._gcs_get_race_json(race_id, "races")
        if draft is not None and not gcs_helpers._gcs_put_race_json(race_id, "drafts", draft):
            raise HTTPException(status_code=503, detail="Could not keep the published copy as a draft; nothing was deleted")
    if not gcs_helpers._gcs_delete_race_json(race_id, "races"):
        summaries_error = _update_summaries_index({race_id: None})
        if summaries_error is None:
            _clear_public_race_cache(request)
        raise HTTPException(status_code=404, detail="Published race not found")
    update: Dict[str, Any] = {
        "status": "empty" if draft is None else "draft",
        **NO_PUBLISHED_FIELDS,
        "draft_updated_at": None,
    }
    if draft is not None:
        update.update(firestore_helpers._fs_build_draft_catalog_fields(race_id, draft))
        update["draft_updated_at"] = update["draft_updated_at"] or datetime.now(timezone.utc).isoformat()
    firestore_helpers._fs_update_race(race_id, update)
    summaries_error = _update_summaries_index({race_id: None})
    _clear_public_race_cache(request)
    if summaries_error:
        raise HTTPException(
            status_code=502,
            detail={
                "message": f"Race {race_id} was unpublished but races/summaries.json was not updated; retry the unpublish",
                "unpublished": [race_id],
                "summaries_error": summaries_error,
            },
        )
    return {"message": f"Race {race_id} unpublished (draft retained)", "id": race_id}


@router.post("/api/races/publish", dependencies=[Depends(verify_token)])
def batch_publish_races(request: Request, payload: BatchPublishRequest) -> Dict[str, Any]:
    """Publish multiple races at once (draft -> published)."""
    published = []
    errors = []
    updates_for_gcs = {}
    for race_id in payload.race_ids:
        try:
            validate_race_id(race_id)
            assert_race_admitted(firestore_helpers._get_fs(), race_id, "publish")
            data = gcs_helpers._gcs_get_race_json(race_id, "drafts")
            if data is None:
                errors.append({"race_id": race_id, "error": "Draft not found"})
                continue
            _races_admin_pkg._assert_publishable_race(data, race_id)
            draft_removed = gcs_helpers.publish_race_to_gcs(race_id, data)
            updates_for_gcs[race_id] = data
            firestore_helpers._fs_update_race(race_id, _published_catalog_update(race_id, data, draft_removed))
            published.append(race_id)
        except HTTPException as exc:
            errors.append({"race_id": race_id, "error": exc.detail})
        except ValueError:
            # The publish gate reports through HTTPException; this came from storage, so keep its text server-side.
            logger.exception("Batch publish validation failed for %s", race_id)
            errors.append({"race_id": race_id, "error": "Publish validation failed; see server logs"})
        except Exception:
            logger.exception("Batch publish failed for %s", race_id)
            errors.append({"race_id": race_id, "error": "Publish failed; see server logs"})
    result: Dict[str, Any] = {"published": published, "errors": errors}
    if published:
        summaries_error = _update_summaries_index(updates_for_gcs)
        _clear_public_race_cache(request)
        if summaries_error:
            result["summaries_error"] = summaries_error
    return result
