"""Admin endpoints for research on sitting officials: plan, queue, review, publish.

Queued items are run by the local Docker worker (``runner="officials"``), which
saves private drafts to ``official_drafts/``. Only the publish endpoint writes
``officials/``, which the site is built from.
"""

import logging
import uuid
from functools import lru_cache
from typing import Any, Dict, List, Optional

import firestore_helpers
import gcs_helpers
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from shared.config import (
    FIRESTORE_QUEUE_COLLECTION,
    GCS_OFFICIAL_DRAFTS_PREFIX,
    GCS_OFFICIALS_PREFIX,
    OFFICIAL_QUEUE_KIND,
    OFFICIALS_RUNNER,
)
from shared.live_prices import LivePriceError, try_live_prices
from shared.official_directory import OfficialsDirectory
from shared.official_estimate import default_cap_usd, estimate_batch, models_used
from shared.official_queue import MAX_OFFICIALS_PER_BATCH, OfficialRunOptions
from shared.official_research import assert_publishable, normalize_official_steps, validate_official_slug
from shared.spend_ledger import FirestoreSpendLedger, new_batch_id

router = APIRouter()
logger = logging.getLogger("races_api")


class OfficialQueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slugs: List[str] = Field(min_length=1, max_length=MAX_OFFICIALS_PER_BATCH)
    steps: List[str]
    max_usd: float = Field(gt=0, le=1000, allow_inf_nan=False, description="Most the whole batch may spend.")
    max_usd_per_official: Optional[float] = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    dry_run: bool = True
    fresh: bool = False
    #: slug -> published race whose research on the same person may be reused.
    baselines: Dict[str, str] = Field(default_factory=dict)

    _steps = field_validator("steps")(normalize_official_steps)

    @field_validator("slugs")
    @classmethod
    def _slugs(cls, value: List[str]) -> List[str]:
        return list(dict.fromkeys(validate_official_slug(slug) for slug in value))


def _slug_or_400(slug: str) -> str:
    try:
        return validate_official_slug(slug)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid official slug") from exc


@lru_cache(maxsize=1)
def _load_directory() -> OfficialsDirectory:
    return OfficialsDirectory.load()


def _directory() -> OfficialsDirectory:
    try:
        return _load_directory()
    except (FileNotFoundError, ValueError) as exc:
        logger.exception("Officials data is unavailable")
        raise HTTPException(status_code=503, detail="Officials data is unavailable") from exc


def _active_slugs(db: Any) -> set:
    docs = db.collection(FIRESTORE_QUEUE_COLLECTION).where("status", "in", ["pending", "running"]).limit(500).stream()
    items = [doc.to_dict() or {} for doc in docs]
    return {item.get("slug") for item in items if item.get("kind") == OFFICIAL_QUEUE_KIND}


@router.get("/api/officials/budget", dependencies=[Depends(verify_token)])
def get_officials_budget() -> Dict[str, Any]:
    """What officials research has spent and what its total cap leaves."""
    return FirestoreSpendLedger(firestore_helpers._get_fs()).summary()


@router.post("/api/officials/queue", dependencies=[Depends(verify_token)])
def queue_officials(request: OfficialQueueRequest) -> Dict[str, Any]:
    """Estimate a batch, and queue it when ``dry_run`` is false."""
    directory = _directory()
    unknown = [slug for slug in request.slugs if slug not in directory.records]
    if unknown:
        raise HTTPException(status_code=404, detail=f"No sitting official: {', '.join(unknown)}")
    if set(request.baselines) - set(request.slugs):
        raise HTTPException(status_code=422, detail="baselines may only name officials in slugs")
    records = [directory.records[slug] for slug in request.slugs]
    try:
        options = {
            record.slug: OfficialRunOptions(
                steps=request.steps,
                max_usd=request.max_usd,
                max_usd_per_official=request.max_usd_per_official or default_cap_usd(record),
                fresh=request.fresh,
                baseline_race_id=request.baselines.get(record.slug),
            )
            for record in records
        }
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid baseline race id") from exc

    prices, problem = try_live_prices()
    try:
        if prices:
            prices.require(models_used(records, request.steps).values())
    except LivePriceError as exc:
        prices, problem = None, str(exc)
    if prices is None and not request.dry_run:
        raise HTTPException(status_code=503, detail=f"Not queued: {problem}")
    plan = {
        **estimate_batch(records, request.steps, prices=prices, cap_usd=request.max_usd_per_official),
        "max_usd": request.max_usd,
        "live_prices": prices is not None,
    }
    if request.dry_run:
        return {"dry_run": True, "plan": plan, "queued": []}

    from google.cloud.firestore_v1 import SERVER_TIMESTAMP  # type: ignore

    db = firestore_helpers._get_fs()
    budget = FirestoreSpendLedger(db).summary()
    if budget["left_usd"] <= 0:
        raise HTTPException(status_code=409, detail="The officials research budget is used up")
    busy = _active_slugs(db) & set(request.slugs)
    if busy:
        raise HTTPException(status_code=409, detail=f"Already queued or running: {', '.join(sorted(busy))}")
    batch_id = new_batch_id()
    queued = []
    for record in records:
        item_id = str(uuid.uuid4())
        # No run_id or race_id: this item has no race record or pipeline_runs document.
        db.collection(FIRESTORE_QUEUE_COLLECTION).document(item_id).set(
            {
                "id": item_id,
                "kind": OFFICIAL_QUEUE_KIND,
                "runner": OFFICIALS_RUNNER,
                "slug": record.slug,
                "record": record.model_dump(mode="json"),
                "options": options[record.slug].model_dump(mode="json"),
                "batch_id": batch_id,
                "status": "pending",
                "created_at": SERVER_TIMESTAMP,
            }
        )
        queued.append({"id": item_id, "slug": record.slug})
    return {"dry_run": False, "plan": plan, "batch_id": batch_id, "budget": budget, "queued": queued}


@router.get("/api/officials/drafts", dependencies=[Depends(verify_token)])
def list_official_drafts() -> Dict[str, Any]:
    """Slugs with a draft, and slugs that are published."""
    drafts = gcs_helpers._gcs_list_race_ids(GCS_OFFICIAL_DRAFTS_PREFIX)
    published = gcs_helpers._gcs_list_race_ids(GCS_OFFICIALS_PREFIX)
    if drafts is None or published is None:
        raise HTTPException(status_code=503, detail="Storage unavailable")
    return {"drafts": sorted(drafts), "published": sorted(published)}


@router.get("/api/officials/drafts/{slug}", dependencies=[Depends(verify_token)])
def get_official_draft(slug: str) -> Dict[str, Any]:
    """One draft, with what still blocks publishing it."""
    draft = gcs_helpers._gcs_get_race_json(_slug_or_400(slug), GCS_OFFICIAL_DRAFTS_PREFIX)
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    try:
        assert_publishable(draft, slug)
        blocker = None
    except ValueError as exc:
        blocker = _reason(exc)
    return {"draft": draft, "publishable": blocker is None, "blocker": blocker}


def _reason(exc: ValueError) -> str:
    if isinstance(exc, ValidationError):
        first = exc.errors()[0]
        return f"Draft does not match the schema: {'.'.join(map(str, first['loc']))}: {first['msg']}"
    return str(exc)


@router.post("/api/officials/{slug}/publish", dependencies=[Depends(verify_token)])
def publish_official(slug: str) -> Dict[str, Any]:
    """Publish a reviewed draft. The site shows it after its next deploy."""
    draft = gcs_helpers._gcs_get_race_json(_slug_or_400(slug), GCS_OFFICIAL_DRAFTS_PREFIX)
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    try:
        document = assert_publishable(draft, slug)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_reason(exc)) from exc
    record = _directory().records.get(slug)
    if record is None or (record.name, record.office_label) != (document.name, document.office_label):
        raise HTTPException(status_code=409, detail="The draft is about someone who no longer holds this office")
    gcs_helpers._gcs_archive_active_if_present(slug, GCS_OFFICIALS_PREFIX, "official")
    # The validated document, not the draft: internal pipeline fields never leave the draft.
    if not gcs_helpers._gcs_put_race_json(slug, GCS_OFFICIALS_PREFIX, document.model_dump(mode="json")):
        raise HTTPException(status_code=502, detail="Could not write the published file")
    return {"message": f"{slug} published", "slug": slug}


@router.post("/api/officials/{slug}/unpublish", dependencies=[Depends(verify_token)])
def unpublish_official(slug: str) -> Dict[str, Any]:
    """Remove a published file. The draft and an archived copy stay."""
    _slug_or_400(slug)
    if not gcs_helpers._gcs_archive_active_if_present(slug, GCS_OFFICIALS_PREFIX, "official"):
        raise HTTPException(status_code=404, detail="Not published")
    if not gcs_helpers._gcs_delete_race_json(slug, GCS_OFFICIALS_PREFIX):
        raise HTTPException(status_code=502, detail="Could not remove the published file")
    return {"message": f"{slug} unpublished", "slug": slug}
