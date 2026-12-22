"""Run one leased officials-research item. Its spend is counted in the Firestore ledger under the batch id."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from shared.config import FIRESTORE_QUEUE_COLLECTION, GCS_RACES_PREFIX
from shared.live_prices import fetch_live_prices
from shared.official_directory import OfficialRecord
from shared.official_estimate import models_used
from shared.official_queue import OfficialRunOptions
from shared.official_research import normalize_official_steps
from shared.run_health import RunFailureReason, classify_exception
from shared.spend_ledger import FirestoreSpendLedger, validate_batch_id

logger = logging.getLogger("pipeline_worker")

#: Shared by every item this process runs, so concurrent items wait for each other's calls to settle.
_ledgers: Dict[int, FirestoreSpendLedger] = {}


def _ledger(db: Any) -> FirestoreSpendLedger:
    return _ledgers.setdefault(id(db), FirestoreSpendLedger(db))


def _finished_in(draft: Dict[str, Any], batch_id: str, options: OfficialRunOptions) -> bool:
    state, metrics = draft.get("pipeline_state") or {}, draft.get("agent_metrics") or {}
    steps = normalize_official_steps(options.steps)
    return bool(state.get("complete")) and state.get("steps") == steps and metrics.get("batch_id") == batch_id


async def process_official_item(
    db: Any, gcs: Any, bucket_name: str, item_id: str, item: Dict[str, Any], lease_owner: str
) -> Optional[str]:
    """Returns the failure reason for the worker's provider-outage gate, or None."""
    from pipeline_client.agent.officials.engine import research_official
    from pipeline_client.agent.spend_guard import SpendGuard
    from pipeline_client.backend.leases import lease_lost, release_item, renewed_lease
    from pipeline_client.backend.queue_processor import load_gcs_json
    from pipeline_client.officials_store import GcsResearchStore

    item_ref = db.collection(FIRESTORE_QUEUE_COLLECTION).document(item_id)
    update: Dict[str, Any] = {"status": "failed"}
    reason: Optional[str] = RunFailureReason.UNKNOWN_ERROR.value
    with renewed_lease(db, item_ref, lease_owner, item_id):
        try:
            record = OfficialRecord.model_validate(item.get("record"))
            options = OfficialRunOptions.model_validate(item.get("options"))
            batch_id = validate_batch_id(item.get("batch_id"))
            store = GcsResearchStore(gcs, bucket_name)
            leased_before = bool(item.get("lease_attempts"))
            if leased_before:
                draft = await asyncio.to_thread(store.load_draft, record.slug) or {}
                if _finished_in(draft, batch_id, options):
                    logger.warning("Officials item %s already finished; closing it without running it", item_id)
                    spent = draft["agent_metrics"].get("cost_usd")
                    await release_item(db, item_ref, lease_owner, "completed", outcome="completed", spent_usd=spent)
                    return None
            baseline = None
            if options.baseline_race_id:
                baseline = load_gcs_json(gcs, bucket_name, f"{GCS_RACES_PREFIX}/{options.baseline_race_id}.json")
                if baseline is None:
                    raise ValueError(f"baseline race {options.baseline_race_id} is not published")
            prices = await asyncio.to_thread(fetch_live_prices)
            prices.require(models_used([record], options.steps).values())
            result = await research_official(
                record,
                steps=options.steps,
                store=store,
                guard=SpendGuard(
                    _ledger(db),
                    prices=prices,
                    batch_id=batch_id,
                    slug=record.slug,
                    batch_cap_usd=options.max_usd,
                    official_cap_usd=options.max_usd_per_official,
                ),
                baseline_race=baseline,
                fresh=options.fresh and not leased_before,
                on_log=lambda level, message: None,  # the engine already logs to the "pipeline" logger
                should_stop=lambda: lease_lost(item_id),
            )
            update = {
                "status": {"completed": "completed", "cancelled": "cancelled"}.get(result.status, "failed"),
                "outcome": result.status,
                "spent_usd": result.spent_usd,
            }
            if result.status == "completed":
                reason = None
            else:
                update["error"] = f"{result.detail}. A checkpoint was saved; queue {record.slug} again to continue."
                if result.status == "cancelled":
                    reason = RunFailureReason.CANCELLED.value
                elif result.error:
                    reason = classify_exception(result.error).value
        except Exception as exc:  # noqa: BLE001 - recorded on the item, like a failed race
            logger.exception("Officials item %s failed", item_id)
            update["error"] = f"{type(exc).__name__}: {exc}"
        await release_item(db, item_ref, lease_owner, **update)
    return reason
