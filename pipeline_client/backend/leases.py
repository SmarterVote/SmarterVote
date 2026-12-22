"""Queue-item leases: claim, renew while the work runs, and release with a terminal status."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, Optional

from pipeline_client.backend.run_records import fail_abandoned_run
from shared.run_status import has_live_lease, queue_ttl_at

logger = logging.getLogger("pipeline_worker")

_LEASE_SECONDS = max(60, int(os.getenv("WORKER_LEASE_SECONDS", "300")))
_LEASE_RENEW_SECONDS = max(15, min(int(os.getenv("WORKER_LEASE_RENEW_SECONDS", "60")), _LEASE_SECONDS // 2))
# An item whose lease expired this often crashed or hung every worker that took it.
_MAX_LEASE_ATTEMPTS = max(1, int(os.getenv("WORKER_MAX_LEASE_ATTEMPTS", "3")))
# About half an hour. Giving up leaves finished work leasable, so another worker could pay for it again.
_RELEASE_RETRY_SECONDS = (1, 5, 15, 30, *[60] * 29)

_lost_leases: set[str] = set()


def lease_lost(item_id: Optional[str]) -> bool:
    """True once this process found that it no longer holds the item: cancelled, deleted or taken over."""
    return item_id in _lost_leases


def claim_item(db: Any, item_ref: Any, lease_owner: str, expected_runner: str) -> Optional[Dict[str, Any]]:
    """Atomically lease an item that is pending, or running under an expired lease.

    Returns the item as it was before the claim, or None when there is nothing to do.
    """
    from google.cloud import firestore as _fs  # type: ignore
    from google.cloud.firestore_v1 import Increment  # type: ignore

    abandoned: Dict[str, Any] = {}

    @_fs.transactional
    def _claim(transaction, ref):
        abandoned.clear()
        doc = ref.get(transaction=transaction)
        data = (doc.to_dict() or {}) if getattr(doc, "exists", False) else {}
        now = datetime.now(timezone.utc)
        status = data.get("status")
        if data.get("runner") != expected_runner or status not in ("pending", "running") or has_live_lease(data, now):
            return None
        attempts = int(data.get("lease_attempts") or 0)
        if status == "running" and attempts >= _MAX_LEASE_ATTEMPTS:
            error = (
                f"Abandoned after {attempts} expired lease(s): every worker that leased this item "
                "stopped renewing it (crash, OOM or hang) before it finished"
            )
            transaction.update(ref, {**_released("failed", now), "error": error, "failed_at": now.isoformat()})
            abandoned.update(data, error=error)
            return None
        transaction.update(
            ref,
            {
                "status": "running",
                "lease_owner": lease_owner,
                "lease_expires_at": now + timedelta(seconds=_LEASE_SECONDS),
                "lease_renewed_at": now.isoformat(),
                "lease_attempts": Increment(1),
                "started_at" if status == "pending" else "recovered_at": now.isoformat(),
            },
        )
        return data

    item_id = getattr(item_ref, "id", "?")
    try:
        claimed = _claim(db.transaction(), item_ref)
    except Exception as exc:
        logger.warning("Claim failed for queue item %s: %s", item_id, exc)
        return None
    if abandoned:
        logger.error("Queue item %s (race %s) failed: %s", item_id, abandoned.get("race_id", "?"), abandoned["error"])
        fail_abandoned_run(db, abandoned)
    return claimed


def _released(status: str, now: datetime) -> Dict[str, Any]:
    return {"status": status, "lease_owner": None, "lease_expires_at": None, "ttl_at": queue_ttl_at(now)}


def update_leased_item(db: Any, item_ref: Any, lease_owner: str, fields: Dict[str, Any]) -> str:
    """Write ``fields`` if ``lease_owner`` still holds the item.

    Returns ``ok``, ``missing`` (force-removed by an admin), ``cancelled``, ``lost`` (another worker holds it) or
    ``error`` (the write failed).
    """
    from google.cloud import firestore as _fs  # type: ignore

    @_fs.transactional
    def _update(transaction, ref):
        doc = ref.get(transaction=transaction)
        if not getattr(doc, "exists", False):
            return "missing"
        data = doc.to_dict() or {}
        if data.get("status") == "cancelled" and fields.get("status") != "cancelled":
            return "cancelled"
        if data.get("lease_owner") not in (None, lease_owner):
            return "lost"
        transaction.update(ref, fields)
        return "ok"

    item_id = getattr(item_ref, "id", "?")
    try:
        outcome = _update(db.transaction(), item_ref)
    except Exception as exc:
        logger.warning("Update failed for queue item %s: %s", item_id, exc)
        return "error"
    if outcome != "ok":
        logger.warning("Skipped an update of queue item %s: it is %s", item_id, outcome)
    return outcome


async def release_item(db: Any, item_ref: Any, lease_owner: str, status: str, **fields: Any) -> str:
    """Write the item's terminal status, riding out an outage; returns the ``update_leased_item`` outcome."""
    now = datetime.now(timezone.utc)
    fields = {**_released(status, now), "completed_at": now.isoformat(), **fields}
    outcome = await asyncio.to_thread(update_leased_item, db, item_ref, lease_owner, fields)
    for delay in _RELEASE_RETRY_SECONDS:
        if outcome != "error":
            break
        await asyncio.sleep(delay)
        outcome = await asyncio.to_thread(update_leased_item, db, item_ref, lease_owner, fields)
    return outcome


def _renew(db: Any, item_ref: Any, lease_owner: str) -> bool:
    from google.cloud import firestore as _fs  # type: ignore
    from google.cloud.firestore_v1 import Increment  # type: ignore

    @_fs.transactional
    def _update(transaction, ref):
        doc = ref.get(transaction=transaction)
        data = (doc.to_dict() or {}) if getattr(doc, "exists", False) else {}
        if data.get("status") != "running" or data.get("lease_owner") != lease_owner:
            return False
        now = datetime.now(timezone.utc)
        transaction.update(
            ref,
            {
                "lease_expires_at": now + timedelta(seconds=_LEASE_SECONDS),
                "lease_renewed_at": now.isoformat(),
                "lease_renewals": Increment(1),
            },
        )
        return True

    return _update(db.transaction(), item_ref)


@contextmanager
def renewed_lease(db: Any, item_ref: Any, lease_owner: str, item_id: str) -> Iterator[None]:
    """Keep the lease alive from a background thread; ``lease_lost`` turns true if it is taken away."""
    stop = threading.Event()

    def _heartbeat() -> None:
        while not stop.wait(_LEASE_RENEW_SECONDS):
            try:
                if not _renew(db, item_ref, lease_owner):
                    logger.info("Queue item %s is no longer leased here", item_id)
                    _lost_leases.add(item_id)
                    return
            except Exception:
                logger.exception("Failed to renew queue lease")

    _lost_leases.discard(item_id)
    thread = threading.Thread(target=_heartbeat, name="worker-lease-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)
        _lost_leases.discard(item_id)
