from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import firestore_helpers
import pytest
from fakes import FakeFirestore, FakeQuery
from fastapi import HTTPException
from routers import pipeline
from routers.research_program import _cost_by_race

NOW = datetime.now(timezone.utc)


@pytest.fixture
def db(monkeypatch):
    fake = FakeFirestore()
    monkeypatch.setattr(firestore_helpers, "_get_fs", lambda: fake)
    pipeline._cost_cache.clear()
    yield fake
    pipeline._cost_cache.clear()


def _run(db, run_id, hours_ago=1, **fields):
    db.write(
        ("pipeline_runs", run_id),
        {"run_id": run_id, "race_id": "a", "status": "completed", "activity_at": NOW - timedelta(hours=hours_ago), **fields},
    )


def _metric(db, run_id, hours_ago=1, **fields):
    timestamp = (NOW - timedelta(hours=hours_ago)).isoformat()
    db.write(("pipeline_metrics", run_id), {"run_id": run_id, "status": "completed", "timestamp": timestamp, **fields})


def _fail_queries(monkeypatch, *collections):
    stream = FakeQuery.stream

    def failing(query):
        if query.path[0] in collections:
            raise RuntimeError("unavailable")
        return stream(query)

    monkeypatch.setattr(FakeQuery, "stream", failing)


def test_recent_records_join_runs_with_their_costs(db):
    _run(db, "run-new", serper_calls=7, options={"enabled_steps": ["discovery"]})
    _metric(db, "run-new", cost_usd=0.0123, total_tokens=1200)
    _metric(db, "run-old", hours_ago=50, estimated_usd=0.01)

    body = pipeline.get_pipeline_metrics(limit=50)
    assert [record["run_id"] for record in body["records"]] == ["run-new", "run-old"]
    newest = body["records"][0]
    assert (newest["cost_usd"], newest["total_tokens"], newest["serper_calls"]) == (0.0123, 1200, 7)
    assert newest["workflow"] == "discovery"
    assert pipeline.get_pipeline_metrics(limit=1)["count"] == 1


def test_one_failing_collection_still_leaves_records(db, monkeypatch):
    _run(db, "run-1")
    _fail_queries(monkeypatch, "pipeline_metrics")
    assert [record["run_id"] for record in pipeline.get_pipeline_metrics()["records"]] == ["run-1"]


def test_a_storage_outage_is_a_503(db, monkeypatch):
    _fail_queries(monkeypatch, "pipeline_metrics", "pipeline_runs")
    for read in (pipeline.get_pipeline_metrics, pipeline.get_pipeline_metrics_summary):
        with pytest.raises(HTTPException) as failed:
            read()
        assert failed.value.status_code == 503


def test_summary_covers_every_run_once_and_the_asked_window(db):
    _run(db, "run-priced")
    _metric(db, "run-priced", cost_usd=0.25)
    _run(db, "run-unpriced-metric", hours_ago=48, agent_metrics={"cost_usd": 0.10})
    # Legacy runs have no activity_at.
    db.write(("pipeline_runs", "legacy"), {"run_id": "legacy", "status": "completed", "estimated_usd": 0.05})

    everything = pipeline.get_pipeline_metrics_summary()
    assert (everything["total_runs"], everything["total_usd"]) == (3, pytest.approx(0.40))

    reads = db.reads
    last_day = pipeline.get_pipeline_metrics_summary(hours=24)
    assert (last_day["total_runs"], last_day["total_usd"]) == (1, 0.25)
    assert db.reads - reads == 2


def test_summary_and_research_status_share_one_load(db):
    _run(db, "run-1", options={"enabled_steps": ["discovery"]})
    _metric(db, "run-1", cost_usd=0.24, workflow="unknown")
    pipeline.get_pipeline_metrics_summary()
    reads = db.reads

    by_race, by_workflow = _cost_by_race(db)
    assert by_race["a"]["by_workflow"] == by_workflow == {"discovery": 0.24}
    assert db.reads == reads


def test_cost_per_candidate_ignores_runs_without_a_candidate_count():
    summary = pipeline._compute_metrics_summary([{"cost_usd": 0.4, "candidate_count": 4}, {"cost_usd": 9.0}])
    assert (summary["avg_usd_per_candidate"], summary["runs_with_candidate_count"]) == (0.1, 1)


def test_costs_are_optional_for_research_status():
    assert _cost_by_race(MagicMock(collection=MagicMock(side_effect=RuntimeError("outage")))) == ({}, {})
