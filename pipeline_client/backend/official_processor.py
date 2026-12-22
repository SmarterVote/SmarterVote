"""Run one claimed officials-research queue item.

The item carries the official's directory record, its batch id and its caps, so
the worker needs no officials data. Money is counted in the Firestore ledger
under the batch id: a crashed item that is leased again continues from its
checkpoint and from what the batch had already spent.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from shared.config import FIRESTORE_QUEUE_COLLECTION, GCS_RACES_PREFIX
from shared.live_prices import fetch_live_prices
from shared.official_directory import OfficialRecord
from shared.official_estimate import models_used
from shared.official_queue import OfficialRunOptions
from shared.run_health import RunFailureReason, classify_exception
from shared.spend_ledger import FirestoreSpendLedger, validate_batch_id

logger = logging.getLogger("pipeline_worker")

#: Shared by every item this process runs, so concurrent items wait for each other's calls to settle.
_ledgers: Dict[int, FirestoreSpendLedger] = {}


def _ledger(db: Any) -> FirestoreSpendLedger:
    return _ledgers.setdefault(id(db), FirestoreSpendLedger(db))


async def process_official_item(
    db: Any, gcs: Any, bucket_name: str, item_id: str, item: Dict[str, Any], lease_owner: str
) -> Optional[str]:
    """Returns the failure reason for the worker's provider-outage gate, or None."""
    from pipeline_client.agent.officials.engine import research_official
    from pipeline_client.agent.spend_guard import SpendGuard
    from pipeline_client.backend import queue_processor as qp
    from pipeline_client.officials_store import GcsResearchStore

    item_ref = db.collection(FIRESTORE_QUEUE_COLLECTION).document(item_id)
    qp._LOST_LEASE_ITEMS.discard(item_id)
    lease_stop, lease_thread = qp._start_lease_heartbeat(db, item_ref, lease_owner, item_id)
    update: Dict[str, Any] = {"status": "failed"}
    reason: Optional[str] = RunFailureReason.UNKNOWN_ERROR.value
    try:
        record = OfficialRecord.model_validate(item.get("record"))
        options = OfficialRunOptions.model_validate(item.get("options"))
        baseline = None
        if options.baseline_race_id:
            baseline = qp._load_gcs_json(gcs, bucket_name, f"{GCS_RACES_PREFIX}/{options.baseline_race_id}.json")
            if baseline is None:
                raise ValueError(f"baseline race {options.baseline_race_id} is not published")
        prices = await asyncio.to_thread(fetch_live_prices)
        prices.require(models_used([record], options.steps).values())
        result = await research_official(
            record,
            steps=options.steps,
            store=GcsResearchStore(gcs, bucket_name),
            guard=SpendGuard(
                _ledger(db),
                prices=prices,
                batch_id=validate_batch_id(item.get("batch_id")),
                slug=record.slug,
                batch_cap_usd=options.max_usd,
                official_cap_usd=options.max_usd_per_official,
            ),
            baseline_race=baseline,
            # A second lease continues the first one's paid work.
            fresh=options.fresh and not item.get("lease_attempts"),
            on_log=lambda level, message: None,  # the engine already logs to the "pipeline" logger
            should_stop=lambda: item_id in qp._LOST_LEASE_ITEMS,
        )
        update = {
            "status": {"completed": "completed", "cancelled": "cancelled"}.get(result.status, "failed"),
            "outcome": result.status,
            "spent_usd": result.spent_usd,
        }
        if result.status != "completed":
            update["error"] = f"{result.detail}. A checkpoint was saved; queue {record.slug} again to continue."
        if result.status == "completed":
            reason = None
        elif result.status == "cancelled":
            reason = RunFailureReason.CANCELLED.value
        else:
            reason = classify_exception(result.error).value if result.error else reason
    except Exception as exc:  # noqa: BLE001 - recorded on the item, like a failed race
        logger.exception("Officials item %s failed", item_id)
        update["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        lease_stop.set()
        lease_thread.join(timeout=2)
        qp._LOST_LEASE_ITEMS.discard(item_id)
    qp._finalize_queue_item(
        db,
        item_ref,
        lease_owner,
        {
            **update,
            "completed_at": qp._now().isoformat(),
            "lease_owner": None,
            "lease_expires_at": None,
            "ttl_at": qp._queue_ttl_at(),
        },
    )
    return reason
