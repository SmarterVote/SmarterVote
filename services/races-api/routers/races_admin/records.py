"""Race record (Firestore metadata) CRUD, status reconciliation, and run trigger endpoints."""

import asyncio
import ipaddress
import logging
import re
import socket
from datetime import datetime, timezone
from typing import Any, Dict
from urllib.parse import urlparse

import firestore_helpers
import gcs_helpers
import httpx
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException, Request
from request_models import AssetAuditRequest, RepairPlanRequest, RunOptions, validate_race_id
from routers.research_program import assert_race_admitted
from run_service import enqueue_race, stop_queue_items, stop_run

from shared.config import FIRESTORE_RACES_COLLECTION, FIRESTORE_RUNS_COLLECTION, NON_RACE_CATALOG_IDS
from shared.repair_planner import build_repair_plan, summarize_repair_plans
from shared.run_status import ACTIVE_RACE_STATUSES

from .helpers import (
    _apply_catalog_view,
    _backfill_catalog_from_storage,
    _clear_public_race_cache,
    _race_summary,
    _recheck_race_status,
    _update_summaries_index,
)

router = APIRouter()
logger = logging.getLogger("races_api")

_ASSET_PROBE_ERROR = "Asset probe failed"


@router.get("/api/races", dependencies=[Depends(verify_token)])
def list_all_races() -> Dict[str, Any]:
    """List all race records from Firestore (admin view with catalog metadata)."""
    db = firestore_helpers._get_fs()
    docs = db.collection(FIRESTORE_RACES_COLLECTION).limit(10000).stream()
    races = []
    for d in docs:
        plain = firestore_helpers._doc_to_plain(d)
        if plain is not None:
            race_id = str(plain.get("race_id") or d.id)
            if race_id in NON_RACE_CATALOG_IDS:
                continue
            plain["race_id"] = race_id
            races.append(plain)

    for race in races:
        _apply_catalog_view(race)
        # The worker maintains this counter; a record it never touched has none.
        race["total_runs"] = int(race.get("total_runs") or 0)
    return {"races": races}


@router.get("/api/races/drafts", dependencies=[Depends(verify_token)])
def list_draft_races() -> Dict[str, Any]:
    """List all draft race summaries from the Firestore race catalog."""
    db = firestore_helpers._get_fs()
    docs = db.collection(FIRESTORE_RACES_COLLECTION).limit(1000).stream()
    races = []
    for doc in docs:
        data = firestore_helpers._doc_to_plain(doc)
        if not data:
            continue
        race_id = str(data.get("race_id") or data.get("id") or doc.id)
        if race_id in NON_RACE_CATALOG_IDS:
            continue
        if not (data.get("draft_updated_at") or data.get("status") == "draft"):
            continue
        races.append(_race_summary(data, race_id))
    return {"races": races}


@router.post("/api/races/recheck", dependencies=[Depends(verify_token)])
def recheck_all_race_statuses(cursor: str | None = None, limit: int = 50) -> Dict[str, Any]:
    """Reconcile one bounded catalog page and return an opaque continuation cursor."""
    db = firestore_helpers._get_fs()
    limit = max(1, min(int(limit), 200))
    # One extra record tells whether another page follows.
    query = db.collection(FIRESTORE_RACES_COLLECTION).order_by("__name__")
    if cursor:
        query = query.start_after({"__name__": cursor})
    race_docs: Dict[str, Dict[str, Any]] = {}
    for doc in query.limit(limit + 1 + len(NON_RACE_CATALOG_IDS)).stream():
        race_data = firestore_helpers._doc_to_plain(doc) or {}
        race_id = str(race_data.get("race_id") or doc.id)
        if race_id not in NON_RACE_CATALOG_IDS:
            race_docs[race_id] = {**race_data, "race_id": race_id}
    storage_ids = {
        race_id for prefix in ("races", "drafts") for race_id in gcs_helpers._gcs_list_race_ids(prefix, after=cursor) or []
    }
    remaining = sorted(storage_ids | set(race_docs))
    page_ids = remaining[:limit]

    races: list[Dict[str, Any]] = []
    updated = 0
    for race_id in page_ids:
        if race_id in race_docs:
            race, changed = _recheck_race_status(db, race_id, race_docs[race_id])
        else:
            update = _backfill_catalog_from_storage(race_id)
            if update is None:
                continue
            race, changed = {"race_id": race_id, **update}, True
        races.append(race)
        updated += changed

    has_more = len(remaining) > limit
    next_cursor = page_ids[-1] if has_more else None
    return {
        "message": f"Rechecked {len(races)} races",
        "checked": len(races),
        "updated": updated,
        "races": races,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


@router.post("/api/races/repair-plan", dependencies=[Depends(verify_token)])
def plan_race_repairs(request: RepairPlanRequest) -> Dict[str, Any]:
    """Build bounded repair plans from the latest draft-or-published RaceJSON."""
    db = firestore_helpers._get_fs()
    plans = []
    missing_race_ids = []
    for race_id in request.race_ids:
        catalog_doc = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).get()
        catalog = firestore_helpers._doc_to_plain(catalog_doc) or {}
        _apply_catalog_view(catalog)
        race_data = gcs_helpers._gcs_get_race_json(race_id, "drafts")
        if not isinstance(race_data, dict):
            race_data = gcs_helpers._gcs_get_race_json(race_id, "races")
        if not isinstance(race_data, dict):
            missing_race_ids.append(race_id)
            continue
        plans.append(build_repair_plan(race_id, race_data, freshness=catalog.get("freshness")))
    return {**summarize_repair_plans(plans), "missing_race_ids": missing_race_ids}


def _asset_urls(race_data: Dict[str, Any]) -> list[tuple[str, str]]:
    assets: list[tuple[str, str]] = []
    for candidate in race_data.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("image_url"):
            assets.append(("image", str(candidate["image_url"])))
        for key in ("roster_sources", "donor_sources", "voting_sources", "summary_sources"):
            for source in candidate.get(key) or []:
                if isinstance(source, dict) and source.get("url"):
                    assets.append((key, str(source["url"])))
        for issue in (candidate.get("issues") or {}).values():
            if isinstance(issue, dict):
                for source in issue.get("sources") or []:
                    if isinstance(source, dict) and source.get("url"):
                        assets.append(("issue_source", str(source["url"])))
    forecast = race_data.get("forecast") or {}
    for url in forecast.get("source_urls") or []:
        assets.append(("forecast_source", str(url)))
    return list(dict.fromkeys(assets))


def _safe_public_asset_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.casefold()
    if host in {"localhost", "metadata.google.internal"} or host.endswith((".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


async def _host_resolves_public(url: str) -> bool:
    host = urlparse(url).hostname
    if not host:
        return False
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    resolved = {entry[4][0] for entry in addresses}
    return bool(resolved) and all(ipaddress.ip_address(address).is_global for address in resolved)


# One request may name 200 races x 300 URLs.
_ASSET_PROBE_CONCURRENCY = 16


_GENERIC_BINARY_CONTENT_TYPES = frozenset({"binary/octet-stream", "application/octet-stream"})
_IMAGE_EXTENSION = re.compile(r"\.(?:jpe?g|png|gif|webp|avif)(?:[?#]|$)", re.IGNORECASE)


# Statuses live pages give an anonymous HEAD: auth walls, bot blocks, rate limits and paywalls (402).
_BOT_BLOCKED_STATUSES = frozenset({401, 402, 403, 405, 429})


async def _probe_asset(client: httpx.AsyncClient, kind: str, url: str) -> Dict[str, Any]:
    if not _safe_public_asset_url(url) or not await _host_resolves_public(url):
        return {"kind": kind, "url": url, "status": "blocked", "reachable": False}
    try:
        response = await client.head(url, follow_redirects=False)
        content_type = response.headers.get("content-type", "").split(";")[0].lower()
        reachable = response.status_code < 400 or response.status_code in _BOT_BLOCKED_STATUSES
        image_valid = (
            None
            if kind != "image" or response.status_code in _BOT_BLOCKED_STATUSES or not content_type
            else content_type.startswith("image/")
        )
        if image_valid is False and content_type in _GENERIC_BINARY_CONTENT_TYPES:
            # Some CDNs serve real JPEGs as octet-stream, and browsers sniff them; otherwise the type is unknown.
            image_valid = True if _IMAGE_EXTENSION.search(url) else None
        content_length = int(response.headers.get("content-length") or 0) or None
        thumbnail_match = re.search(r"(?:^|[-_/])(\d{2,4})x(\d{2,4})(?:[-_.?/]|$)", url, re.IGNORECASE) or re.search(
            r"/thumbs/(\d{2,4})/(\d{2,4})/", url, re.IGNORECASE
        )
        declared_min_side = min(int(thumbnail_match.group(1)), int(thumbnail_match.group(2))) if thumbnail_match else None
        suspicious_thumbnail = declared_min_side is not None and declared_min_side < 150
        # Declared dimensions beat byte size: a well-compressed 200x300 JPEG is often under 10 KB.
        small_payload = declared_min_side is None and content_length is not None and content_length < 10_000
        image_quality = None
        if kind == "image" and image_valid is False:
            image_quality = "invalid_content_type"
        elif kind == "image" and image_valid is True and (suspicious_thumbnail or small_payload):
            image_quality = "suspicious_small"
        elif kind == "image" and image_valid is True:
            image_quality = "content_type_valid"
        return {
            "kind": kind,
            "url": url,
            "status": "rate_limited" if response.status_code == 429 else "reachable" if reachable else "broken",
            "reachable": reachable,
            "http_status": response.status_code,
            "content_type": content_type or None,
            "content_length": content_length,
            "image_content_type_valid": image_valid,
            "image_quality": image_quality,
            "redirect_location": response.headers.get("location"),
        }
    except (httpx.HTTPError, ValueError):
        logger.exception("Asset probe failed for %s %s", kind, url)
        return {"kind": kind, "url": url, "status": "error", "reachable": False, "error": _ASSET_PROBE_ERROR}


@router.post("/api/races/asset-audit", dependencies=[Depends(verify_token)])
async def audit_race_assets(request: AssetAuditRequest) -> Dict[str, Any]:
    """Probe bounded race assets without downloading their bodies; optionally persist results."""
    # Storage and Firestore clients are synchronous; keep them off the event loop.
    db = await asyncio.to_thread(firestore_helpers._get_fs)
    audited_at = datetime.now(timezone.utc).isoformat()
    results = []
    semaphore = asyncio.Semaphore(_ASSET_PROBE_CONCURRENCY)

    async def bounded_probe(client: httpx.AsyncClient, kind: str, url: str) -> Dict[str, Any]:
        async with semaphore:
            return await _probe_asset(client, kind, url)

    def load_race(race_id: str) -> Any:
        race_data = gcs_helpers._gcs_get_race_json(race_id, "drafts")
        if not isinstance(race_data, dict):
            race_data = gcs_helpers._gcs_get_race_json(race_id, "races")
        return race_data

    async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "SmarterVote asset auditor/1.0"}) as client:
        for race_id in request.race_ids:
            race_data = await asyncio.to_thread(load_race, race_id)
            if not isinstance(race_data, dict):
                results.append({"race_id": race_id, "missing": True})
                continue
            assets = _asset_urls(race_data)[: request.max_urls_per_race]
            probes = await asyncio.gather(*(bounded_probe(client, kind, url) for kind, url in assets))
            result = {
                "race_id": race_id,
                "audited_at": audited_at,
                "asset_count": len(probes),
                "reachable_count": sum(bool(probe.get("reachable")) for probe in probes),
                "broken_count": sum(not bool(probe.get("reachable")) for probe in probes),
                "invalid_image_count": sum(probe.get("image_content_type_valid") is False for probe in probes),
                "suspicious_image_count": sum(probe.get("image_quality") == "suspicious_small" for probe in probes),
                "assets": probes,
            }
            results.append(result)
            if request.persist:
                await asyncio.to_thread(
                    db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).set,
                    {"asset_audit": result, "asset_audited_at": audited_at},
                    merge=True,
                )
    return {"results": results, "persisted": request.persist}


@router.get("/api/races/{race_id}", dependencies=[Depends(verify_token)])
def get_race_record(race_id: str) -> Dict[str, Any]:
    """Get a single race record from Firestore."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    doc = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).get()
    data = firestore_helpers._doc_to_plain(doc)
    if data is None:
        raise HTTPException(status_code=404, detail="Race not found")
    if not data.get("race_id"):
        data["race_id"] = race_id
    _apply_catalog_view(data)
    return data


@router.delete("/api/races/{race_id}", dependencies=[Depends(verify_token)])
def delete_race_record(request: Request, race_id: str) -> Dict[str, Any]:
    """Archive active artifacts, then delete the race record and active blobs."""
    validate_race_id(race_id)
    try:
        for prefix, label in (("races", "published"), ("drafts", "draft")):
            gcs_helpers._gcs_archive_active_if_present(race_id, prefix, label)
    except RuntimeError as exc:
        logger.exception("Archiving active artifacts failed for %s; delete aborted", race_id)
        raise HTTPException(
            status_code=503, detail="Could not archive active artifact; race was not deleted; see server logs"
        ) from exc
    gcs_helpers._gcs_delete_race_json(race_id, "races")
    gcs_helpers._gcs_delete_race_json(race_id, "drafts")
    # The blobs are gone, so an index failure must not skip the catalog delete; a retry repairs the index.
    summaries_error = _update_summaries_index({race_id: None})
    try:
        firestore_helpers._get_fs().collection(FIRESTORE_RACES_COLLECTION).document(race_id).delete()
    except Exception as exc:
        logging.warning("Firestore delete race %s failed: %s", race_id, exc)
    _clear_public_race_cache(request)
    if summaries_error:
        raise HTTPException(
            status_code=502,
            detail={
                "message": f"Race {race_id} was deleted but races/summaries.json was not updated; retry the delete",
                "deleted": [race_id],
                "summaries_error": summaries_error,
            },
        )
    return {"message": f"Race {race_id} deleted", "id": race_id}


@router.post("/api/races/{race_id}/cancel", dependencies=[Depends(verify_token)])
def cancel_race(race_id: str) -> Dict[str, Any]:
    """Cancel a queued or running race by updating Firestore state."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    race_doc = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).get()
    if not race_doc.exists:
        raise HTTPException(status_code=404, detail="Race not found")
    race_data = race_doc.to_dict() or {}
    if race_data.get("status") not in ACTIVE_RACE_STATUSES:
        raise HTTPException(status_code=400, detail="Race is not queued or running")

    stop_queue_items(db, "race_id", race_id)
    run_id = race_data.get("current_run_id")
    if run_id:
        stop_run(db, db.collection(FIRESTORE_RUNS_COLLECTION).document(run_id), "cancelled")
    firestore_helpers._settle_race_after_run_stop(db, race_id, run_id, "cancelled")
    return {"message": f"Race {race_id} cancelled"}


@router.post("/api/races/{race_id}/recheck", dependencies=[Depends(verify_token)])
def recheck_race_status(race_id: str) -> Dict[str, Any]:
    """Re-derive race status from GCS storage state and backfill missing race docs."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    race_doc = db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).get()
    if not race_doc.exists:
        update = _backfill_catalog_from_storage(race_id)
        if update is None:
            raise HTTPException(status_code=404, detail="Race not found")
        return {"message": f"Race {race_id} rechecked", "race": {"race_id": race_id, **update}}
    race_data = {**(firestore_helpers._doc_to_plain(race_doc) or {}), "race_id": race_id}
    latest, _changed = _recheck_race_status(db, race_id, race_data)
    return {"message": f"Race {race_id} rechecked", "race": latest}


@router.post("/api/races/{race_id}/run", dependencies=[Depends(verify_token)])
def run_race_pipeline(race_id: str, options: RunOptions | None = None) -> Dict[str, Any]:
    """Queue one pipeline run for a race."""
    validate_race_id(race_id)
    db = firestore_helpers._get_fs()
    assert_race_admitted(db, race_id, "research")
    item = enqueue_race(db, race_id, options.model_dump(exclude_none=True) if options else {})
    return {"run_id": item["run_id"], "status": "queued", **{key: item[key] for key in ("race_id", "runner", "dispatch")}}
