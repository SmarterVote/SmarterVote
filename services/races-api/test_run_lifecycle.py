"""Queueing, recheck, cancel and delete against an in-memory Firestore, with no helper mocked."""

from datetime import datetime, timedelta, timezone

import firestore_helpers
import gcs_helpers
import pytest
import run_service
from fakes import FakeBucket, FakeFirestore
from fastapi import HTTPException
from request_models import RaceQueueRequest, RunOptions
from routers import queue, runs
from routers.races_admin import race_runs, records

from shared.config import (
    FIRESTORE_QUEUE_COLLECTION,
    FIRESTORE_RACES_COLLECTION,
    FIRESTORE_RUN_LOGS_SUBCOLLECTION,
    FIRESTORE_RUNS_COLLECTION,
    NON_RACE_CATALOG_IDS,
)

RACE_ID = "ga-senate-2026"


@pytest.fixture
def db(monkeypatch):
    fake = FakeFirestore()
    monkeypatch.setattr(firestore_helpers, "_get_fs", lambda: fake)
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "")
    return fake


def _ago(**kwargs):
    return datetime.now(timezone.utc) - timedelta(**kwargs)


def _seed_run(db, *, race=None, item=None, run=None):
    db.collection(FIRESTORE_RACES_COLLECTION).document(RACE_ID).set(
        {"race_id": RACE_ID, "status": "queued", "current_run_id": "run-1", "updated_at": _ago(hours=5), **(race or {})}
    )
    if item is not None:
        db.collection(FIRESTORE_QUEUE_COLLECTION).document("item-1").set(
            {"id": "item-1", "race_id": RACE_ID, "run_id": "run-1", "status": "pending", "created_at": _ago(hours=5), **item}
        )
    if run is not None:
        db.collection(FIRESTORE_RUNS_COLLECTION).document("run-1").set({"run_id": "run-1", "race_id": RACE_ID, **run})


def _queue():
    return queue.queue_races(RaceQueueRequest(race_ids=[RACE_ID]))


def test_queueing_a_waiting_race_again_is_refused(db):
    """A pending item has no pipeline_runs doc until a worker claims it, and is still a paid run."""
    assert len(_queue()["added"]) == 1
    db.collection(FIRESTORE_RACES_COLLECTION).document(RACE_ID).update({"updated_at": _ago(hours=5)})

    assert _queue()["errors"] == [{"race_id": RACE_ID, "error": "Race is already queued"}]
    with pytest.raises(HTTPException) as refused:
        records.run_race_pipeline(RACE_ID)
    assert refused.value.status_code == 409
    assert len(db.all(FIRESTORE_QUEUE_COLLECTION)) == 1


def test_a_claim_whose_queue_item_is_not_written_yet_is_active(db):
    _seed_run(db, race={"updated_at": datetime.now(timezone.utc)})
    assert _queue()["errors"] == [{"race_id": RACE_ID, "error": "Race is already queued"}]


def test_a_dead_claim_is_replaced(db):
    _seed_run(db)
    assert len(_queue()["added"]) == 1
    assert db.data(FIRESTORE_RACES_COLLECTION, RACE_ID)["current_run_id"] != "run-1"


def test_recheck_never_fails_a_pending_item_on_age(db):
    _seed_run(db, item={"created_at": _ago(days=3)})
    race = records.recheck_race_status(RACE_ID)["race"]
    assert race["status"] == "queued"
    assert db.data(FIRESTORE_QUEUE_COLLECTION, "item-1")["status"] == "pending"


def test_recheck_leaves_a_claim_whose_queue_item_is_not_written_yet(db):
    _seed_run(db, race={"updated_at": datetime.now(timezone.utc)})
    assert records.recheck_race_status(RACE_ID)["race"]["status"] == "queued"


def test_recheck_fails_a_running_item_with_a_dead_lease(db):
    _seed_run(
        db,
        race={"status": "running"},
        item={"status": "running", "started_at": _ago(hours=5), "lease_expires_at": _ago(hours=4)},
        run={"status": "running", "activity_at": _ago(hours=4)},
    )
    assert records.recheck_race_status(RACE_ID)["race"]["status"] == "failed"
    assert db.data(FIRESTORE_QUEUE_COLLECTION, "item-1")["status"] == "failed"
    assert db.data(FIRESTORE_RUNS_COLLECTION, "run-1")["status"] == "failed"


def test_recheck_believes_the_newest_activity_timestamp(db):
    _seed_run(
        db,
        race={"status": "running"},
        item={"status": "running", "started_at": _ago(hours=5), "activity_at": _ago(minutes=5)},
        run={"status": "running", "started_at": _ago(hours=5), "activity_at": _ago(minutes=5)},
    )
    assert records.recheck_race_status(RACE_ID)["race"]["status"] == "running"


def test_reconcile_keeps_a_quiet_run_whose_continuation_is_waiting(db):
    _seed_run(db, item={"is_continuation": True}, run={"status": "running", "activity_at": _ago(hours=5)})
    assert runs.reconcile_active_runs() == {"checked": 1, "failed": 0, "cancelled": 0}
    assert db.data(FIRESTORE_QUEUE_COLLECTION, "item-1")["status"] == "pending"


def test_recheck_finds_the_draft_of_an_idle_race(db, monkeypatch):
    db.collection(FIRESTORE_RACES_COLLECTION).document(RACE_ID).set({"race_id": RACE_ID, "status": "idle"})
    draft = {"id": RACE_ID, "updated_utc": "2026-06-01T00:00:00Z", "candidates": []}
    monkeypatch.setattr(gcs_helpers, "_gcs_get_race_json", lambda _id, prefix: draft if prefix == "drafts" else None)
    assert records.recheck_race_status(RACE_ID)["race"]["status"] == "draft"


@pytest.mark.parametrize("batch", [True, False])
def test_a_failed_dispatch_leaves_a_published_race_published(db, monkeypatch, batch):
    def fail(_item_id):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(run_service, "dispatch_pipeline_job", fail)
    db.collection(FIRESTORE_RACES_COLLECTION).document(RACE_ID).set(
        {"race_id": RACE_ID, "status": "published", "published_at": "2026-01-01"}
    )
    if batch:
        request = RaceQueueRequest(race_ids=[RACE_ID], options={"runner": "cloud_run"})
        assert queue.queue_races(request)["errors"] == [{"race_id": RACE_ID, "error": "Cloud Run Job dispatch failed"}]
    else:
        with pytest.raises(HTTPException) as failed:
            records.run_race_pipeline(RACE_ID, RunOptions(runner="cloud_run"))
        assert failed.value.status_code == 503
    assert db.data(FIRESTORE_RACES_COLLECTION, RACE_ID)["status"] == "published"
    assert db.data(FIRESTORE_RACES_COLLECTION, RACE_ID)["current_run_id"] is None
    (item,) = db.all(FIRESTORE_QUEUE_COLLECTION)
    assert (item["status"], item["error"]) == ("failed", "Cloud Run Job dispatch failed")


def test_cancelling_a_race_ends_its_run_and_queue_item(db):
    _seed_run(db, race={"status": "running"}, item={"status": "running", "lease_owner": "w"}, run={"status": "running"})
    records.cancel_race(RACE_ID)
    for document in (db.data(FIRESTORE_RUNS_COLLECTION, "run-1"), db.data(FIRESTORE_QUEUE_COLLECTION, "item-1")):
        assert document["status"] == "cancelled"
        assert document["completed_at"]
    assert db.data(FIRESTORE_RACES_COLLECTION, RACE_ID)["status"] == "cancelled"


def test_deleting_a_race_run_deletes_its_logs(db):
    _seed_run(db, race={"status": "draft", "current_run_id": None}, run={"status": "completed"})
    db.collection(FIRESTORE_RUNS_COLLECTION).document("run-1").collection(FIRESTORE_RUN_LOGS_SUBCOLLECTION).document(
        "log-1"
    ).set({"message": "x"})
    race_runs.delete_race_run(RACE_ID, "run-1")
    assert not [path for path in db.docs if path[0] == FIRESTORE_RUNS_COLLECTION]


def test_race_listing_uses_the_counters_on_the_race_and_reads_no_runs(db):
    db.collection(FIRESTORE_RACES_COLLECTION).document("a").set({"race_id": "a", "total_runs": 3, "last_run_status": "failed"})
    db.collection(FIRESTORE_RACES_COLLECTION).document("b").set({"race_id": "b"})
    db.collection(FIRESTORE_RUNS_COLLECTION).document("run-1").set({"race_id": "b", "status": "completed"})
    listed = {race["race_id"]: race for race in records.list_all_races()["races"]}
    assert (listed["a"]["total_runs"], listed["a"]["last_run_status"]) == (3, "failed")
    assert listed["b"]["total_runs"] == 0
    assert db.reads == 2


def test_catalog_recheck_reads_one_page_and_covers_every_race_once(db, monkeypatch):
    bucket = FakeBucket()
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "bucket")
    monkeypatch.setattr(gcs_helpers, "_get_gcs_admin", lambda: bucket.client)
    # "a" sorts before "a-1", but "a.json" sorts after "a-1.json".
    for race_id in ("a", "a-1", "c", "stored-only"):
        bucket.put(f"races/{race_id}.json", {"id": race_id, "candidates": []})
    for race_id in ("a", "a-1", "b-catalog-only", "c", "chamber_forecasts"):
        db.collection(FIRESTORE_RACES_COLLECTION).document(race_id).set({"race_id": race_id, "status": "empty"})

    seen, cursor, pages = [], None, 0
    while True:
        db.reads = 0
        page = records.recheck_all_race_statuses(cursor=cursor, limit=2)
        assert db.reads <= 2 + 1 + len(NON_RACE_CATALOG_IDS)
        seen += [race["race_id"] for race in page["races"]]
        pages += 1
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert seen == ["a", "a-1", "b-catalog-only", "c", "stored-only"]
    assert (pages, cursor) == (3, None)
    assert db.data(FIRESTORE_RACES_COLLECTION, "stored-only")["status"] == "published"


def test_race_runs_read_only_the_page_asked_for(db):
    for hour in range(1, 6):
        db.write(
            ("pipeline_runs", f"run-{hour}"),
            {"race_id": RACE_ID, "started_at": _ago(hours=hour), "activity_at": _ago(hours=hour)},
        )
    body = race_runs.list_race_runs(RACE_ID, limit=2)
    assert [run["run_id"] for run in body["runs"]] == ["run-1", "run-2"]
    assert db.reads == 2


def test_race_runs_include_archived_and_legacy_runs_with_active_first(db):
    db.write(("races", RACE_ID, "runs", "archived"), {"status": "completed", "started_at": "2026-01-03T00:00:00Z"})
    db.write(("pipeline_runs", "legacy"), {"race_id": RACE_ID, "status": "completed", "started_at": "2026-01-02T00:00:00Z"})
    db.write(("pipeline_runs", "active"), {"race_id": RACE_ID, "status": "running", "activity_at": _ago(minutes=1)})
    body = race_runs.list_race_runs(RACE_ID)
    assert [run.get("run_id") for run in body["runs"]] == ["active", None, "legacy"]
