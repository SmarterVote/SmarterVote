"""Race data in Cloud Storage: drafts, published races, retired versions and the public index files."""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import config
from google.api_core.exceptions import NotFound, PreconditionFailed

from shared.config import NON_RACE_CATALOG_IDS
from shared.election_results import validate_race_result
from shared.publish_gate import publish_blockers
from shared.race_catalog import (
    build_agent_metrics_summary,
    build_candidate_summaries,
    build_forecast_summary,
    extract_quality_grade,
)

_GCS_BUCKET = config.GCS_BUCKET
_WRITE_ATTEMPTS = 5

_gcs_admin_client = None


def _get_gcs_admin() -> Any:
    """Return a lazily-initialised GCS client, or None if the library is missing."""
    global _gcs_admin_client
    if _gcs_admin_client is None:
        try:
            from google.cloud import storage
        except ImportError:
            return None
        _gcs_admin_client = storage.Client()
    return _gcs_admin_client


def _bucket() -> Any:
    """The race-data bucket, or None when none is configured (local development)."""
    if not _GCS_BUCKET:
        return None
    client = _get_gcs_admin()
    if client is None:
        raise RuntimeError("GCS client is unavailable")
    return client.bucket(_GCS_BUCKET)


def _rewrite_json(bucket: Any, name: str, build: Callable[[Any], Any], replace_invalid: bool = False) -> Any:
    """Replace a JSON blob with ``build(current)``, rebuilding when another writer got there first.

    ``build`` gets None when the blob is absent, or holds invalid JSON and ``replace_invalid`` is set.
    """
    for _ in range(_WRITE_ATTEMPTS):
        blob = bucket.blob(name)
        current, generation = None, 0
        try:
            blob.reload()
            current, generation = json.loads(blob.download_as_text()), blob.generation
        except NotFound:
            pass
        except ValueError as exc:
            if not replace_invalid:
                raise RuntimeError(f"Existing {name} is invalid JSON") from exc
            generation = blob.generation
        data = build(current)
        try:
            blob.upload_from_string(
                json.dumps(data, indent=2), content_type="application/json", if_generation_match=generation
            )
            return data
        except PreconditionFailed:
            logging.info("%s changed concurrently; retrying", name)
    raise RuntimeError(f"{name} kept changing during the write")


def _gcs_list_race_ids(prefix: str, after: Optional[str] = None) -> Optional[List[str]]:
    """List every race ID (JSON filename stem) under a GCS prefix, or only those sorting after ``after``."""
    try:
        bucket = _bucket()
        if bucket is None:
            return None
        ids = []
        for blob in bucket.list_blobs(prefix=f"{prefix}/", start_offset=f"{prefix}/{after or ''}"):
            filename = blob.name.split("/")[-1]
            if not filename.endswith(".json"):
                continue
            race_id = filename[:-5]
            if (prefix == "races" and filename == "summaries.json") or race_id in NON_RACE_CATALOG_IDS:
                continue
            if after and race_id <= after:
                continue
            ids.append(race_id)
        return ids
    except Exception as exc:
        logging.warning("GCS list %s failed: %s", prefix, exc)
        return None


def _gcs_get_race_json(race_id: str, prefix: str) -> Optional[Dict[str, Any]]:
    """Fetch and parse a race JSON blob from GCS.

    Returns None only when the blob is genuinely absent (or holds invalid JSON).
    Transient provider errors propagate so callers never mistake an outage for
    a missing draft/published race.
    """
    bucket = _bucket()
    if bucket is None:
        return None
    blob = bucket.blob(f"{prefix}/{race_id}.json")
    try:
        if not blob.exists():
            return None
        return json.loads(blob.download_as_text())
    except NotFound:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logging.warning("GCS get %s/%s returned invalid JSON: %s", prefix, race_id, exc)
        return None


def _gcs_put_race_json(race_id: str, prefix: str, data: Dict[str, Any]) -> bool:
    """Upload a race JSON blob to GCS. Returns True on success."""
    try:
        bucket = _bucket()
        if bucket is None:
            return False
        bucket.blob(f"{prefix}/{race_id}.json").upload_from_string(json.dumps(data, indent=2), content_type="application/json")
        return True
    except Exception as exc:
        logging.warning("GCS put %s/%s failed: %s", prefix, race_id, exc)
        return False


def _gcs_delete_race_json(race_id: str, prefix: str) -> bool:
    """Delete a race JSON blob. Returns False only when it was absent; provider errors propagate."""
    bucket = _bucket()
    if bucket is None:
        return False
    try:
        bucket.blob(f"{prefix}/{race_id}.json").delete()
        return True
    except NotFound:
        return False


def _gcs_archive_active_if_present(race_id: str, src_prefix: str, source_label: str) -> bool:
    """Copy an active blob to ``retired/``. Returns False only when there is nothing to archive.

    Provider failures raise RuntimeError so destructive callers can stop.
    """
    bucket = _bucket()
    if bucket is None:
        return False
    try:
        src_blob = bucket.blob(f"{src_prefix}/{race_id}.json")
        if not src_blob.exists():
            return False
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bucket.copy_blob(src_blob, bucket, f"retired/{race_id}/{ts}-{source_label}.json")
        return True
    except Exception as exc:
        raise RuntimeError(f"Unable to archive {src_prefix}/{race_id}.json") from exc


def _gcs_list_versions(race_id: str) -> List[Dict[str, Any]]:
    """List a race's retired versions. Provider errors propagate, so an outage never reads as no history."""
    bucket = _bucket()
    if bucket is None:
        return []
    versions: List[Dict[str, Any]] = []
    for blob in bucket.list_blobs(prefix=f"retired/{race_id}/", max_results=500):
        filename = blob.name.split("/")[-1]
        if not filename.endswith(".json"):
            continue
        timestamp, dash, source = filename[:-5].rpartition("-")
        try:
            archived_at = datetime.strptime(timestamp or source, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            archived_at = None
        versions.append(
            {
                "filename": filename,
                "source": source if dash else "unknown",
                "archived_at": archived_at,
                "size_bytes": blob.size,
            }
        )
    return versions


def _summary_from_race_data(race_id: str, race_data: Dict[str, Any]) -> Dict[str, Any]:
    """Build one races/summaries.json entry; the single builder every index writer uses.

    ``id`` is the storage key, never the blob's own ``id``, so unpublish and delete find the entry.
    """
    return {
        "id": race_id,
        "title": race_data.get("title"),
        "office": race_data.get("office"),
        "jurisdiction": race_data.get("jurisdiction"),
        "state": race_data.get("state"),
        "contest_stage": race_data.get("contest_stage", "unknown"),
        "election_date": race_data.get("election_date", ""),
        "updated_utc": race_data.get("updated_utc", ""),
        "candidates": build_candidate_summaries(race_data),
        "quality_grade": extract_quality_grade(race_data),
        "agent_metrics": build_agent_metrics_summary(race_data),
        "forecast": build_forecast_summary(race_data),
    }


def update_gcs_summaries_json(updates: Dict[str, Optional[Dict[str, Any]]]) -> None:
    """Merge race data into races/summaries.json by race ID; None removes the entry."""
    bucket = _bucket()
    if bucket is None or not updates:
        return

    def build(current: Any) -> List[Dict[str, Any]]:
        rows = current if isinstance(current, list) else []
        kept = [row for row in rows if isinstance(row, dict) and row.get("id") not in updates]
        added = [_summary_from_race_data(race_id, data) for race_id, data in updates.items() if data is not None]
        return sorted(kept + added, key=lambda row: row.get("id", ""))

    _rewrite_json(bucket, "races/summaries.json", build)


def _assert_publishable_race(data: Dict[str, Any], race_id: Optional[str] = None) -> None:
    """Raise ValueError with the first reason ``data`` may not be published."""
    blockers = publish_blockers(data, race_id)
    if blockers:
        raise ValueError(blockers[0][1])


def _gcs_delete_published_draft(race_id: str, data: Dict[str, Any]) -> bool:
    """Delete drafts/{race_id}.json only while it still holds ``data``, the draft just published.

    Returns True when no draft remains, False when a newer one (e.g. from a finishing run) was kept.
    Provider errors propagate so the publish is reported as failed.
    """
    bucket = _bucket()
    if bucket is None:
        return True
    blob = bucket.blob(f"drafts/{race_id}.json")
    try:
        blob.reload()
        generation = blob.generation
        current = json.loads(blob.download_as_text(if_generation_match=generation))
    except NotFound:
        return True
    except PreconditionFailed:
        logging.info("Draft %s changed during publish; keeping the newer draft", race_id)
        return False
    except (json.JSONDecodeError, UnicodeDecodeError):
        current = None
    if current != data:
        logging.info("Draft %s differs from the published content; keeping the newer draft", race_id)
        return False
    try:
        blob.delete(if_generation_match=generation)
    except NotFound:
        return True
    except PreconditionFailed:
        logging.info("Draft %s changed during publish; keeping the newer draft", race_id)
        return False
    return True


def publish_race_to_gcs(race_id: str, data: Dict[str, Any]) -> bool:
    """Archive the current copies, write the published blob and delete the draft.

    Puts the live result into ``data`` when the draft's is older. Returns False when a newer draft,
    written during the publish, was kept.
    """
    _assert_publishable_race(data, race_id)
    bucket = _bucket()
    if bucket is None:
        raise RuntimeError(f"Cannot publish {race_id}: no GCS bucket is configured")
    draft = dict(data)  # as stored: the live result must not make it look like a newer draft
    _gcs_archive_active_if_present(race_id, "drafts", "draft")

    def build(published: Any) -> Dict[str, Any]:
        _gcs_archive_active_if_present(race_id, "races", "published")
        live = published.get("result") if isinstance(published, dict) else None
        if isinstance(live, dict) and not _is_newer_result(draft.get("result"), live):
            data["result"] = live
        return data

    _rewrite_json(bucket, f"races/{race_id}.json", build, replace_invalid=True)
    return _gcs_delete_published_draft(race_id, draft)


def _is_newer_result(result: Any, live: Dict[str, Any]) -> bool:
    return isinstance(result, dict) and str(result.get("as_of") or "") >= str(live.get("as_of") or "")


def publish_race_result(race_id: str) -> Dict[str, Any]:
    """Copy only the checked ``result`` block from the draft onto the published race.

    ``updated_utc`` stays put: the forecast drawer uses it to match its deploy-time payload.
    """
    draft = _gcs_get_race_json(race_id, "drafts")
    if not draft or not isinstance(draft.get("result"), dict):
        raise ValueError("The draft has no result to publish")

    def build(published: Any) -> Dict[str, Any]:
        if published is None:
            raise ValueError("Results can only be added to a published race")
        errors = validate_race_result(draft["result"], published, previous=published.get("result"))
        if errors:
            raise ValueError("; ".join(errors))
        return {**published, "result": draft["result"]}

    return _rewrite_json(_bucket(), f"races/{race_id}.json", build)


def set_draft_race_result(race_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Put a supplied result on the race's draft, after the checks ``publish_race_result`` runs.

    The results step's unread-counts check is skipped: the caller copies the
    counts from the named sources rather than a model reading pages. The
    roster and previous result come from the published race, as they do at
    publish time. With no active draft, the draft starts as a copy of the
    published race; only its ``result`` is ever published from here.
    """
    published = _gcs_get_race_json(race_id, "races")
    if not published:
        raise ValueError("Results can only be set on a published race")
    errors = validate_race_result(result, published, previous=published.get("result"))
    if errors:
        raise ValueError("; ".join(errors))
    draft = _gcs_get_race_json(race_id, "drafts")
    if draft:
        _gcs_archive_active_if_present(race_id, "drafts", "draft")
    else:
        draft = dict(published)
    draft["result"] = result
    if not _gcs_put_race_json(race_id, "drafts", draft):
        raise RuntimeError(f"Failed to write draft race blob for {race_id}")
    return draft


def update_results_index(entries: Dict[str, Dict[str, Any]]) -> None:
    """Merge rows into races/results.json."""
    bucket = _bucket()
    if bucket is None:
        raise RuntimeError("No GCS bucket is configured for races/results.json")

    def build(current: Any) -> Dict[str, Any]:
        rows = {row["id"]: row for row in (current or {}).get("races", []) if row.get("id")}
        rows.update(entries)
        return {"generated_at": datetime.now(timezone.utc).isoformat(), "races": [rows[key] for key in sorted(rows)]}

    _rewrite_json(bucket, "races/results.json", build)


def load_results_index() -> Dict[str, Any]:
    """The public results file, or an empty one before anything is published."""
    bucket = _bucket()
    blob = bucket.blob("races/results.json") if bucket is not None else None
    if blob is None or not blob.exists():
        return {"generated_at": None, "races": []}
    return json.loads(blob.download_as_text())


def _local_chamber_forecasts_path(draft: bool) -> Path:
    return Path(config.DATA_DIR) / ("chamber_forecasts_draft.json" if draft else "chamber_forecasts.json")


def save_chamber_forecasts(data: Dict[str, Any], draft: bool = False) -> None:
    """Save chamber forecasts to GCS, or to a local file when no bucket is configured."""
    text = json.dumps(data, indent=2)
    bucket = _bucket()
    if bucket is not None:
        blob = bucket.blob(f"{'drafts' if draft else 'races'}/chamber_forecasts.json")
        blob.upload_from_string(text, content_type="application/json")
        return
    path = _local_chamber_forecasts_path(draft)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def load_chamber_forecasts(draft: bool = False) -> Optional[Dict[str, Any]]:
    """Load chamber forecasts from GCS, else from the local file."""
    try:
        bucket = _bucket()
        if bucket is not None:
            blob = bucket.blob(f"{'drafts' if draft else 'races'}/chamber_forecasts.json")
            if blob.exists():
                return json.loads(blob.download_as_text())
        path = _local_chamber_forecasts_path(draft)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logging.warning("Error reading chamber forecasts: %s", exc)
    return None
