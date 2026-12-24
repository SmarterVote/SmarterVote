"""A queue item that is leased again must not pay for work that was already done."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from pipeline_client.backend import queue_processor as qp
from pipeline_client.backend.handlers.agent import HandoffTriggered
from pipeline_client.backend.leases import claim_item

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "races-api"))

from fakes import FakeBucket, FakeDocument, FakeFirestore  # noqa: E402

RACE = "ga-senate-2026"


class TransactionalDocument(FakeDocument):
    def get(self, transaction=None):
        return super().get()


class Db(FakeFirestore):
    """The shared fake plus transactions and increments; ``fail_queue_writes`` simulates an outage."""

    fail_queue_writes = 0

    def write(self, path, data):
        before = (self.data(*path) or {}) if path in self.docs else {}
        plain = {k: (before.get(k) or 0) + v.value if type(v).__name__ == "Increment" else v for k, v in data.items()}
        super().write(path, plain)

    def collection(self, name):
        query = super().collection(name)
        query.document = lambda doc_id: TransactionalDocument(self, (name, doc_id))
        return query

    def transaction(self):
        def update(ref, data):
            if self.fail_queue_writes and data.get("status") in ("completed", "failed", "cancelled"):
                self.fail_queue_writes -= 1
                raise RuntimeError("firestore unavailable")
            ref.update(data)

        transaction = MagicMock()
        transaction.update.side_effect = update
        return transaction


@pytest.fixture
def world(monkeypatch):
    db, bucket = Db(), FakeBucket()
    db.write(("pipeline_queue", "item"), {"race_id": RACE, "run_id": "run", "status": "pending", "runner": "local"})
    db.docs[("pipeline_queue", "item")][0]["options"] = {"save_artifact": False, "force_fresh": True}
    db.write(("races", RACE), {"status": "queued", "current_run_id": "run", "published_at": "2026-01-01"})
    bucket.put(f"drafts/{RACE}.json", {"id": RACE, "title": "Georgia Senate", "candidates": [{"name": "A"}]})
    agent = AsyncMock(return_value={"run_health": {"status": "healthy", "reasons": []}})
    monkeypatch.setattr(qp, "_run_agent", agent)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    return db, bucket, agent


async def lease_and_process(db, bucket, owner="worker"):
    ref = db.collection("pipeline_queue").document("item")
    claimed = claim_item(db, ref, owner, "local")
    assert claimed is not None
    return await qp.process_claimed_item(db, bucket.client, "bucket", "item", claimed, owner)


def expire_lease(db):
    db.docs[("pipeline_queue", "item")][0]["lease_expires_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_short_outage_does_not_leave_a_finished_item_leasable(world):
    db, bucket, agent = world
    db.fail_queue_writes = 2
    assert await lease_and_process(db, bucket) is None
    assert db.data("pipeline_queue", "item")["status"] == "completed"
    assert agent.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_a_finished_run_is_closed_instead_of_run_again(world, fails):
    db, bucket, agent = world
    if fails:
        agent.side_effect = ValueError("no usable draft")
    db.fail_queue_writes = 1000
    await lease_and_process(db, bucket)
    assert db.data("pipeline_queue", "item")["status"] == "running"

    db.fail_queue_writes = 0
    expire_lease(db)
    await lease_and_process(db, bucket, "second worker")

    assert agent.await_count == 1
    item, race = db.data("pipeline_queue", "item"), db.data("races", RACE)
    assert item["status"] == ("failed" if fails else "completed") and item["lease_owner"] is None
    assert race["current_run_id"] is None and race["total_runs"] == 1
    assert race["status"] == ("failed" if fails else "draft")


@pytest.mark.asyncio
async def test_a_crash_between_the_saved_draft_and_the_final_write_is_closed_on_the_next_lease(world):
    db, bucket, agent = world
    claim_item(db, db.collection("pipeline_queue").document("item"), "dead worker", "local")
    db.write(("races", RACE), {"status": "running", "current_run_id": "run"})
    db.write(("pipeline_runs", "run"), {"status": "completed", "run_id": "run", "duration_ms": 5})
    expire_lease(db)

    assert await lease_and_process(db, bucket) is None

    agent.assert_not_awaited()
    race = db.data("races", RACE)
    assert (race["status"], race["current_run_id"], race["title"]) == ("draft", None, "Georgia Senate")


@pytest.mark.asyncio
async def test_a_crash_after_a_handoff_resumes_from_its_checkpoint(world):
    db, bucket, agent = world
    checkpoint = {"id": RACE, "candidates": [{"name": "A"}], "pipeline_state": {"done": ["discovery"]}}
    handoff = HandoffTriggered(["polling"], {"enabled_steps": ["polling"], "force_fresh": False}, checkpoint)
    agent.side_effect = [handoff, KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        await lease_and_process(db, bucket)

    expire_lease(db)
    agent.side_effect = None
    await lease_and_process(db, bucket, "second worker")

    options, existing = agent.await_args.args[2:]
    assert options["enabled_steps"] == ["polling"] and options["force_fresh"] is False
    assert existing == checkpoint
    assert db.data("pipeline_queue", "item")["status"] == "completed"


@pytest.mark.asyncio
async def test_a_lost_checkpoint_fails_the_item_instead_of_starting_over(world):
    db, bucket, agent = world
    item = db.docs[("pipeline_queue", "item")][0]
    item.update(is_continuation=True, existing_data_gcs_path="gs://bucket/checkpoints/run.json")
    await lease_and_process(db, bucket)
    agent.assert_not_awaited()
    assert "checkpoint" in db.data("pipeline_queue", "item")["error"].lower()


@pytest.mark.asyncio
async def test_an_item_whose_race_belongs_to_a_newer_run_spends_nothing(world):
    db, bucket, agent = world
    db.write(("races", RACE), {"status": "queued", "current_run_id": "newer"})
    await lease_and_process(db, bucket)
    agent.assert_not_awaited()
    assert db.data("pipeline_queue", "item")["status"] == "cancelled"
    assert db.data("races", RACE) == {"status": "queued", "current_run_id": "newer"}


@pytest.mark.asyncio
async def test_a_race_claimed_while_the_run_finishes_is_left_alone(world, monkeypatch):
    db, bucket, agent = world
    read = TransactionalDocument.get

    async def finish(*_args):
        def read_then_claim(self, transaction=None):
            snapshot = read(self)
            if self.path == ("races", RACE) and snapshot.to_dict()["current_run_id"] == "run":
                db.write(self.path, {"status": "queued", "current_run_id": "newer"})
            return snapshot

        monkeypatch.setattr(TransactionalDocument, "get", read_then_claim)
        return {}

    agent.side_effect = finish
    await lease_and_process(db, bucket)
    assert db.data("races", RACE) == {"status": "queued", "current_run_id": "newer"}


@pytest.mark.asyncio
async def test_an_abandoned_item_keeps_the_result_of_a_finished_run(world):
    db, bucket, _agent = world
    db.docs[("pipeline_queue", "item")][0].update(status="running", lease_attempts=99)
    db.write(("pipeline_runs", "run"), {"status": "completed"})
    assert claim_item(db, db.collection("pipeline_queue").document("item"), "me", "local") is None
    assert db.data("pipeline_runs", "run") == {"status": "completed"}
