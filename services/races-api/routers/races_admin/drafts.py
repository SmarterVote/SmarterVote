"""Draft delete, publish, unpublish, and batch-publish endpoints."""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Tuple

import firestore_helpers
import gcs_helpers
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException, Request
from request_models import BatchPublishRequest, validate_race_id
from routers.research_program import assert_race_admitted

from shared.race_catalog import build_draft_catalog_fields

from .helpers import (
    CATALOG_ERROR,
    NO_DRAFT_FIELDS,
    NO_PUBLISHED_FIELDS,
    _assert_publishable_race,
    _change_response,
    _clear_public_race_cache,
    _update_summaries_index,
)

router = APIRouter()
logger = logging.getLogger("races_api")


def _archive_or_503(race_id: str, prefix: str, label: str) -> None:
    try:
        gcs_helpers._gcs_archive_active_if_present(race_id, prefix, label)
    except RuntimeError as exc:
        logger.exception("Archiving %s/%s failed; delete aborted", prefix, race_id)
        raise HTTPException(status_code=503, detail=f"Could not archive the {label} copy; nothing was deleted") from exc


def _publish_draft(race_id: str) -> Tuple[Dict[str, Any], bool]:
    """Publish one draft; returns the published race and whether its catalog record was updated."""
    validate_race_id(race_id)
    assert_race_admitted(firestore_helpers._get_fs(), race_id, "publish")
    data = gcs_helpers._gcs_get_race_json(race_id, "drafts")
    if data is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    _assert_publishable_race(data, race_id)
    draft_removed = gcs_helpers.publish_race_to_gcs(race_id, data)
    update = {
        "status": "published",
        "current_run_id": None,
        **firestore_helpers._fs_build_published_catalog_fields(race_id, data),
        **(NO_DRAFT_FIELDS if draft_removed else {}),
    }
    return data, firestore_helpers._fs_update_race(race_id, update)


@router.delete("/api/races/{race_id}/draft", dependencies=[Depends(verify_token)])
def delete_draft_race(race_id: str) -> Dict[str, Any]:
    """Archive and delete a race's draft, then update its catalog record."""
    validate_race_id(race_id)
    _archive_or_503(race_id, "drafts", "draft")
    if not gcs_helpers._gcs_delete_race_json(race_id, "drafts"):
        raise HTTPException(status_code=404, detail="Draft not found")
    published = gcs_helpers._gcs_get_race_json(race_id, "races")
    update: Dict[str, Any] = {"status": "empty" if published is None else "published", **NO_DRAFT_FIELDS}
    if published is not None:
        update.update(firestore_helpers._fs_build_published_catalog_fields(race_id, published))
    catalog_updated = firestore_helpers._fs_update_race(race_id, update)
    return {
        "message": f"Draft {race_id} deleted",
        "id": race_id,
        **({} if catalog_updated else {"catalog_error": CATALOG_ERROR}),
    }


@router.post("/api/races/{race_id}/publish", dependencies=[Depends(verify_token)])
def publish_race(request: Request, race_id: str) -> Dict[str, Any]:
    """Publish a race (copy draft -> published in GCS)."""
    data, catalog_updated = _publish_draft(race_id)
    summaries_error = _update_summaries_index({race_id: data})
    _clear_public_race_cache(request)
    return _change_response(race_id, "published", summaries_error, catalog_updated, retry="retry the index update")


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
        if _update_summaries_index({race_id: None}) is None:
            _clear_public_race_cache(request)
        raise HTTPException(status_code=404, detail="Published race not found")
    update: Dict[str, Any] = {
        "status": "empty" if draft is None else "draft",
        **NO_PUBLISHED_FIELDS,
        "draft_updated_at": None,
    }
    if draft is not None:
        update.update(build_draft_catalog_fields(race_id, draft))
        update["draft_updated_at"] = update["draft_updated_at"] or datetime.now(timezone.utc).isoformat()
    catalog_updated = firestore_helpers._fs_update_race(race_id, update)
    summaries_error = _update_summaries_index({race_id: None})
    _clear_public_race_cache(request)
    return _change_response(
        race_id, "unpublished", summaries_error, catalog_updated, retry="retry the unpublish", note=" (draft retained)"
    )


@router.post("/api/races/publish", dependencies=[Depends(verify_token)])
def batch_publish_races(request: Request, payload: BatchPublishRequest) -> Dict[str, Any]:
    """Publish multiple races at once (draft -> published)."""
    published: Dict[str, Dict[str, Any]] = {}
    errors = []
    stale_catalog = []
    for race_id in payload.race_ids:
        try:
            published[race_id], catalog_updated = _publish_draft(race_id)
            if not catalog_updated:
                stale_catalog.append(race_id)
        except HTTPException as exc:
            errors.append({"race_id": race_id, "error": exc.detail})
        except ValueError:
            # The publish gate reports through HTTPException; this came from storage, so keep its text server-side.
            logger.exception("Batch publish validation failed for %s", race_id)
            errors.append({"race_id": race_id, "error": "Publish validation failed; see server logs"})
        except Exception:
            logger.exception("Batch publish failed for %s", race_id)
            errors.append({"race_id": race_id, "error": "Publish failed; see server logs"})
    result: Dict[str, Any] = {"published": list(published), "errors": errors}
    if published:
        summaries_error = _update_summaries_index(published)
        _clear_public_race_cache(request)
        if summaries_error:
            result["summaries_error"] = summaries_error
    if stale_catalog:
        result["catalog_error"] = f"{CATALOG_ERROR}: {', '.join(stale_catalog)}"
    return result
