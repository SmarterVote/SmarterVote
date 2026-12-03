"""Tests for the races-api admin endpoints added in the pipeline-client migration.

Uses FastAPI TestClient with mocked Firestore/GCS dependencies.
Auth is bypassed by patching `verify_token` to return an empty dict.
"""

import asyncio
import json
import logging
import os

# ---------------------------------------------------------------------------
# Ensure the races-api source directory is on sys.path so we can import `main`
# ---------------------------------------------------------------------------
import pathlib
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

RACES_API_DIR = pathlib.Path(__file__).parent.parent / "services" / "races-api"
if str(RACES_API_DIR) not in sys.path:
    sys.path.insert(0, str(RACES_API_DIR))

# Pre-import helper modules so patches target the correct module objects.
import firestore_helpers  # noqa: E402
import gcs_helpers  # noqa: E402


def test_cloud_run_queue_dispatch_records_operation():
    from routers.queue import _dispatch_if_cloud_run

    db = MagicMock()
    item_ref = MagicMock()
    db.collection.return_value.document.return_value = item_ref
    item = {"id": "item-1", "race_id": "az-senate-2026", "runner": "cloud_run"}

    with patch(
        "routers.queue.dispatch_pipeline_job",
        return_value={"operation_name": "operations/job-1", "metadata": {}},
    ):
        result = _dispatch_if_cloud_run(db, item)

    assert result["dispatch_status"] == "submitted"
    assert result["operation_name"] == "operations/job-1"
    item_ref.update.assert_called_once_with(result)


def test_pipeline_metrics_prefers_exact_provider_cost():
    from routers.pipeline import _compute_metrics_summary, _normalize_pipeline_run

    record = _normalize_pipeline_run(
        {
            "race_id": "ar-senate-2026",
            "status": "completed",
            "estimated_usd": 0.02,
            "llm_cost_usd": 0.01134567,
            "search_cost_usd": 0.001,
            "cost_usd": 0.01234567,
            "cost_source": "provider",
            "duration_ms": 7000,
            "logical_duration_ms": 29000,
            "continuation_count": 2,
            "candidate_count": 2,
            "cheap_mode": True,
            "options": {"enabled_steps": ["discovery"]},
        },
        "run-exact",
    )

    assert record["cost_usd"] == pytest.approx(0.01234567)
    assert record["llm_cost_usd"] == pytest.approx(0.01134567)
    assert record["search_cost_usd"] == pytest.approx(0.001)
    assert record["cost_source"] == "provider"
    assert record["duration_s"] == 29
    assert record["continuation_count"] == 2
    assert record["workflow"] == "discovery"
    assert record["enabled_steps"] == ["discovery"]
    assert _compute_metrics_summary([record])["total_usd"] == pytest.approx(0.0123)


@pytest.mark.asyncio
async def test_pipeline_metrics_merges_recent_runs_with_metric_records():
    from routers.pipeline import get_pipeline_metrics

    run_doc = _make_existing_doc(
        {
            "run_id": "run-current",
            "race_id": "ar-senate-2026",
            "status": "completed",
            "started_at": "2026-06-01T00:00:00Z",
            "duration_ms": 5000,
            "serper_calls": 7,
            "options": {"enabled_steps": ["discovery"]},
        }
    )
    metric_doc = _make_existing_doc(
        {
            "run_id": "run-current",
            "race_id": "ar-senate-2026",
            "status": "completed",
            "timestamp": "2026-06-01T00:00:05Z",
            "estimated_usd": 0.02,
            "cost_usd": 0.01234567,
            "cost_source": "provider",
            "total_tokens": 1200,
        }
    )
    stale_metric_doc = _make_existing_doc(
        {
            "run_id": "run-stale",
            "race_id": "old-race",
            "status": "completed",
            "timestamp": "2026-05-01T00:00:00Z",
            "estimated_usd": 0.01,
        }
    )

    metrics_coll = MagicMock()
    metrics_coll.order_by.return_value = metrics_coll
    metrics_coll.limit.return_value = metrics_coll
    metrics_coll.stream.return_value = iter([stale_metric_doc, metric_doc])

    runs_coll = MagicMock()
    runs_coll.order_by.return_value = runs_coll
    runs_coll.limit.return_value = runs_coll
    runs_coll.stream.return_value = iter([run_doc])

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: metrics_coll if name == "pipeline_metrics" else runs_coll

    with patch("firestore_helpers._get_fs", return_value=db):
        body = await get_pipeline_metrics(limit=50)

    by_id = {record["run_id"]: record for record in body["records"]}
    assert by_id["run-current"]["cost_usd"] == pytest.approx(0.01234567)
    assert by_id["run-current"]["total_tokens"] == 1200
    assert by_id["run-current"]["serper_calls"] == 7
    assert by_id["run-current"]["workflow"] == "discovery"
    assert by_id["run-stale"]["estimated_usd"] == pytest.approx(0.01)


def test_pipeline_metric_merge_keeps_run_workflow_metadata():
    from routers.pipeline import _merge_run_metric

    merged = _merge_run_metric(
        {"race_id": "ar-senate-2026", "workflow": "issues", "enabled_steps": ["issues", "review"]},
        {"race_id": "ar-senate-2026", "workflow": "unknown", "cost_usd": 0.42},
    )

    assert merged["workflow"] == "issues"
    assert merged["enabled_steps"] == ["issues", "review"]
    assert merged["cost_usd"] == pytest.approx(0.42)


@pytest.mark.asyncio
async def test_pipeline_metrics_preserves_runs_when_cost_collection_fails():
    from routers.pipeline import get_pipeline_metrics

    metrics_coll = MagicMock()
    metrics_coll.order_by.return_value = metrics_coll
    metrics_coll.limit.return_value = metrics_coll
    metrics_coll.stream.side_effect = RuntimeError("metrics index unavailable")
    run_doc = _make_existing_doc(
        {
            "run_id": "run-current",
            "race_id": "az-senate-2026",
            "status": "completed",
            "started_at": "2026-07-01T00:00:00Z",
        }
    )
    runs_coll = MagicMock()
    runs_coll.order_by.return_value = runs_coll
    runs_coll.limit.return_value = runs_coll
    runs_coll.stream.return_value = iter([run_doc])
    db = MagicMock()
    db.collection.side_effect = lambda name: metrics_coll if name == "pipeline_metrics" else runs_coll

    with patch("firestore_helpers._get_fs", return_value=db):
        body = await get_pipeline_metrics(limit=50)

    assert body["count"] == 1
    assert body["records"][0]["run_id"] == "run-current"


@pytest.mark.asyncio
async def test_pipeline_metrics_summary_unions_runs_and_cost_records():
    from routers.pipeline import get_pipeline_metrics_summary

    metric_doc = _make_existing_doc(
        {
            "run_id": "run-priced",
            "timestamp": "2026-07-01T00:00:00Z",
            "status": "completed",
            "cost_usd": 0.25,
        }
    )
    priced_run_doc = _make_existing_doc(
        {
            "run_id": "run-priced",
            "started_at": "2026-07-01T00:00:00Z",
            "status": "completed",
        }
    )
    recent_run_doc = _make_existing_doc(
        {
            "run_id": "run-recent",
            "started_at": "2026-07-02T00:00:00Z",
            "status": "completed",
            "agent_metrics": {"cost_usd": 0.10},
        }
    )
    metrics_coll = MagicMock()
    metrics_coll.order_by.return_value = metrics_coll
    metrics_coll.limit.return_value = metrics_coll
    metrics_coll.stream.return_value = iter([metric_doc])
    runs_coll = MagicMock()
    runs_coll.limit.return_value = runs_coll
    runs_coll.stream.return_value = iter([priced_run_doc, recent_run_doc])
    db = MagicMock()
    db.collection.side_effect = lambda name: metrics_coll if name == "pipeline_metrics" else runs_coll

    with patch("firestore_helpers._get_fs", return_value=db):
        body = await get_pipeline_metrics_summary()

    assert body["total_runs"] == 2
    assert body["total_usd"] == pytest.approx(0.35)


@pytest.mark.asyncio
async def test_pipeline_metrics_reports_production_storage_outage():
    from fastapi import HTTPException
    from routers.pipeline import get_pipeline_metrics

    collection = MagicMock()
    collection.order_by.return_value = collection
    collection.limit.return_value = collection
    collection.stream.side_effect = RuntimeError("firestore unavailable")
    db = MagicMock()
    db.collection.return_value = collection
    production_store = MagicMock()
    production_store._client = object()

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("pipeline_client.backend.pipeline_metrics.get_pipeline_metrics_store", return_value=production_store),
        pytest.raises(HTTPException) as raised,
    ):
        await get_pipeline_metrics(limit=50)

    assert raised.value.status_code == 503


def test_collapse_continuation_chain_reports_one_logical_run():
    from routers.runs import _collapse_continuation_chains

    runs = [
        {
            "run_id": "run-root",
            "status": "continued",
            "started_at": "2026-06-14T20:00:00+00:00",
            "continued_at": "2026-06-14T20:08:00+00:00",
            "continuation_run_id": "run-child",
        },
        {
            "run_id": "run-child",
            "status": "completed",
            "started_at": "2026-06-14T20:08:01+00:00",
            "completed_at": "2026-06-14T20:12:00+00:00",
        },
    ]

    collapsed = _collapse_continuation_chains(runs)

    assert len(collapsed) == 1
    assert collapsed[0]["run_id"] == "run-child"
    assert collapsed[0]["logical_run_id"] == "run-root"
    assert collapsed[0]["status"] == "completed"
    assert collapsed[0]["continuation_count"] == 1
    assert collapsed[0]["duration_ms"] == 12 * 60 * 1000


def test_collapse_in_progress_continuation_chain_reports_running_next_invocation():
    from routers.runs import _collapse_continuation_chains

    runs = [
        {
            "run_id": "run-root",
            "status": "continued",
            "started_at": "2026-06-14T20:00:00+00:00",
            "continuation_run_id": "run-child",
        }
    ]

    collapsed = _collapse_continuation_chains(runs)

    assert len(collapsed) == 1
    assert collapsed[0]["run_id"] == "run-child"
    assert collapsed[0]["logical_run_id"] == "run-root"
    assert collapsed[0]["status"] == "running"
    assert collapsed[0]["invocation_run_ids"] == ["run-root", "run-child"]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch):
    """FastAPI TestClient with auth disabled and mocked cloud dependencies."""
    monkeypatch.setenv("SKIP_AUTH", "true")
    monkeypatch.setenv("ADMIN_API_KEY", "test-key")

    # Patch cloud helpers at their actual module locations (routers import them there).
    with (
        patch("firestore_helpers._get_fs", side_effect=_make_mock_fs),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        import main as app_module
        from fastapi.testclient import TestClient

        # Reset the Firestore singleton so each test gets a fresh mock.
        firestore_helpers._fs_db = None
        yield TestClient(app_module.app)


# Store created per test call to make assertions possible
_fs_instances: list = []


def _make_mock_fs():
    db = _build_empty_firestore_mock()
    _fs_instances.append(db)
    return db


def _build_empty_firestore_mock() -> MagicMock:
    """Return a minimal Firestore mock that returns empty collections by default."""
    db = MagicMock()

    def _stream(*a, **kw):
        return iter([])

    def _make_coll(name):
        coll = MagicMock()
        coll.stream.return_value = iter([])
        coll.document.return_value = _make_missing_doc_ref()
        coll.order_by.return_value = coll
        coll.limit.return_value = coll
        coll.where.return_value = coll
        return coll

    db.collection.side_effect = _make_coll
    return db


def _make_missing_doc_ref() -> MagicMock:
    ref = MagicMock()
    doc = MagicMock()
    doc.exists = False
    doc.to_dict.return_value = {}
    ref.get.return_value = doc
    return ref


def _make_existing_doc(data: dict) -> MagicMock:
    doc = MagicMock()
    doc.exists = True
    doc.to_dict.return_value = dict(data)
    return doc


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# /steps
# ---------------------------------------------------------------------------


def test_list_steps(client):
    resp = client.get("/steps")
    assert resp.status_code == 200
    body = resp.json()
    assert "steps" in body
    assert "discovery" in body["steps"]
    assert body["step_details"][0] == {"id": "discovery", "label": "Discovery", "weight": 12}
    assert "polling" in body["steps"]
    assert "voter_resources" in body["steps"]


# ---------------------------------------------------------------------------
# /api/queue — GET returns empty list when Firestore is empty
# ---------------------------------------------------------------------------


def test_get_queue_empty(client):
    resp = client.get("/api/queue")
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["pending"] == 0
    assert body["running"] is False


def test_reconcile_queue_persists_projected_terminal_state():
    """The explicit queue mutation opts into persistence and reports changes."""
    from routers import queue

    queue_doc = _make_existing_doc({"id": "item-1", "run_id": "run-1", "status": "running"})
    query = MagicMock()
    query.where.return_value = query
    query.limit.return_value = query
    query.stream.return_value = iter([queue_doc])
    db = MagicMock()
    db.collection.return_value = query

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch.object(
            queue,
            "_normalize_terminal_run_items",
            return_value=[{"id": "item-1", "run_id": "run-1", "status": "completed"}],
        ) as normalize,
    ):
        result = queue.reconcile_queue()

    assert result == {"checked": 1, "changed": 1}
    normalize.assert_called_once_with(
        db,
        [{"id": "item-1", "run_id": "run-1", "status": "running"}],
        persist=True,
    )


def test_get_queue_caps_large_queue_listing_to_500_records():
    """Queue listing stays bounded even when Firestore has more than 1,000 records."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    docs = [
        _make_existing_doc(
            {
                "id": f"item-{index:04d}",
                "race_id": f"race-{index:04d}",
                "run_id": f"run-{index:04d}",
                "status": "completed",
                "created_at": f"2026-01-01T00:{index % 60:02d}:00+00:00",
            }
        )
        for index in range(500)
    ]

    queue_coll = MagicMock()
    queue_coll.order_by.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter(docs)

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: queue_coll if name == "pipeline_queue" else MagicMock()

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/queue?limit=1001")

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["items"]) == 500
    queue_coll.limit.assert_called_once_with(500)


def test_get_queue_does_not_count_continuation_parent_as_running():
    """Continuation ancestors should not inflate active run counts."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    parent_doc = _make_existing_doc(
        {
            "id": "item-parent",
            "race_id": "az-senate-2026",
            "run_id": "run-parent",
            "status": "running",
            "created_at": "2026-05-06T00:00:00+00:00",
        }
    )
    child_doc = _make_existing_doc(
        {
            "id": "item-child",
            "race_id": "az-senate-2026",
            "run_id": "run-child",
            "status": "running",
            "parent_run_id": "run-parent",
            "is_continuation": True,
            "created_at": "2026-05-06T00:10:00+00:00",
        }
    )
    queue_coll = MagicMock()
    queue_coll.order_by.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([parent_doc, child_doc])

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: queue_coll if name == "pipeline_queue" else MagicMock()

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/queue")

    assert resp.status_code == 200
    body = resp.json()
    by_id = {item["id"]: item for item in body["items"]}
    assert by_id["item-parent"]["status"] == "continued"
    assert by_id["item-child"]["status"] == "running"
    assert body["running"] is True
    assert sum(1 for item in body["items"] if item["status"] == "running") == 1


# ---------------------------------------------------------------------------
# /api/races/queue — POST queues a valid race ID
# ---------------------------------------------------------------------------


def test_get_queue_hides_active_item_when_run_is_terminal():
    """Queue listing projects terminal state without mutating Firestore."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    stale_queue_doc = _make_existing_doc(
        {
            "id": "item-stale",
            "race_id": "ga-senate-2026",
            "run_id": "run-completed",
            "status": "running",
            "created_at": "2026-05-15T00:18:00+00:00",
        }
    )
    stale_ref = MagicMock()

    completed_run_doc = _make_existing_doc(
        {
            "run_id": "run-completed",
            "race_id": "ga-senate-2026",
            "status": "completed",
            "completed_at": "2026-05-15T00:48:00+00:00",
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = completed_run_doc

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.order_by.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([stale_queue_doc])
    queue_coll.document.return_value = stale_ref

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: queue_coll if name == "pipeline_queue" else runs_coll

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/queue?active_only=true")

    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["running"] is False
    stale_ref.update.assert_not_called()


def test_get_queue_hides_superseded_active_item_when_race_is_inactive():
    """A race that already moved to draft under another run should not keep an old queue item active."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    stale_queue_doc = _make_existing_doc(
        {
            "id": "item-stale",
            "race_id": "ga-senate-2026",
            "run_id": "run-stale",
            "status": "running",
            "created_at": "2026-05-15T00:18:00+00:00",
        }
    )
    stale_ref = MagicMock()

    active_run_doc = _make_existing_doc(
        {
            "run_id": "run-stale",
            "race_id": "ga-senate-2026",
            "status": "running",
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = active_run_doc

    race_doc = _make_existing_doc(
        {
            "race_id": "ga-senate-2026",
            "status": "draft",
            "current_run_id": "run-completed",
        }
    )
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.order_by.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([stale_queue_doc])
    queue_coll.document.return_value = stale_ref

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    def _coll(name):
        if name == "pipeline_queue":
            return queue_coll
        if name == "pipeline_runs":
            return runs_coll
        return races_coll

    db = _build_empty_firestore_mock()
    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/queue?active_only=true")

    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["running"] is False
    stale_ref.update.assert_not_called()


def test_get_queue_keeps_active_item_when_race_current_run_is_stale_terminal():
    """A GET keeps the active item without clearing a stale race pointer."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    queue_doc = _make_existing_doc(
        {
            "id": "item-new",
            "race_id": "ga-senate-2026",
            "run_id": "run-new",
            "status": "running",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    queue_ref = MagicMock()

    def _run_document(run_id):
        ref = MagicMock()
        status = "cancelled" if run_id == "run-old" else "running"
        ref.get.return_value = _make_existing_doc({"run_id": run_id, "status": status})
        return ref

    race_ref = MagicMock()
    race_ref.get.return_value = _make_existing_doc(
        {"race_id": "ga-senate-2026", "status": "cancelled", "current_run_id": "run-old"}
    )

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.order_by.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([queue_doc])
    queue_coll.document.return_value = queue_ref

    runs_coll = MagicMock()
    runs_coll.document.side_effect = _run_document

    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_queue":
            return queue_coll
        if name == "pipeline_runs":
            return runs_coll
        return races_coll

    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update_race,
    ):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/queue?active_only=true")

    assert resp.status_code == 200
    body = resp.json()
    assert [item["run_id"] for item in body["items"]] == ["run-new"]
    queue_ref.update.assert_not_called()
    mock_update_race.assert_not_called()


def test_active_runs_hides_stale_run_without_writing():
    """Global active run listing projects old crashed runs without writes."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    stale_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    run_doc = _make_existing_doc(
        {
            "run_id": "run-stale",
            "race_id": "ga-senate-2026",
            "status": "running",
            "started_at": stale_at,
            "progress_updated_at": stale_at,
        }
    )
    run_ref = MagicMock()
    runs_coll = MagicMock()
    runs_coll.where.return_value = runs_coll
    runs_coll.limit.return_value = runs_coll
    runs_coll.stream.return_value = iter([run_doc])
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-stale", "status": "running"}
    queue_doc.reference = MagicMock()
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.side_effect = lambda: iter([queue_doc])

    races_coll = MagicMock()
    races_coll.document.return_value = _make_missing_doc_ref()

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs/active")

    assert resp.status_code == 200
    assert resp.json() == {"runs": [], "count": 0}
    run_ref.update.assert_not_called()
    queue_doc.reference.update.assert_not_called()


def test_reconcile_runs_persists_explicit_outcomes():
    """The explicit run mutation reports each reconciled terminal outcome."""
    from routers import runs

    docs = [
        _make_existing_doc({"run_id": "run-failed", "status": "running"}),
        _make_existing_doc({"run_id": "run-cancelled", "status": "pending"}),
        _make_existing_doc({"run_id": "run-live", "status": "running"}),
    ]
    query = MagicMock()
    query.where.return_value = query
    query.limit.return_value = query
    query.stream.return_value = iter(docs)
    db = MagicMock()
    db.collection.return_value = query

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch.object(runs, "_reconcile_active_run", side_effect=["failed", "cancelled", None]) as reconcile,
    ):
        result = runs.reconcile_active_runs()

    assert result == {"checked": 3, "failed": 1, "cancelled": 1}
    assert reconcile.call_count == 3


def test_live_queue_lease_protects_quiet_run_from_stale_reconciliation():
    """A long model call can be quiet while its worker lease is still healthy."""
    from routers import runs

    now = datetime.now(timezone.utc)
    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {
        "status": "running",
        "lease_expires_at": now + timedelta(minutes=4),
    }
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.side_effect = lambda: iter([queue_doc])
    db = MagicMock()
    db.collection.return_value = queue_coll

    assert runs._has_live_queue_lease(db, "run-quiet", now) is True


def test_race_recheck_treats_unexpired_queue_lease_as_fresh():
    from routers import races_admin

    now = datetime.now(timezone.utc)
    assert races_admin._active_doc_is_fresh(
        {
            "status": "running",
            "progress_updated_at": now - timedelta(hours=3),
            "lease_expires_at": now + timedelta(minutes=4),
        },
        now,
    )


def test_active_runs_hides_superseded_inactive_race_run():
    """Old active runs should not appear after the race has published under another run."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_doc = _make_existing_doc(
        {
            "run_id": "run-stale",
            "race_id": "ga-senate-2026",
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    run_ref = MagicMock()
    runs_coll = MagicMock()
    runs_coll.where.return_value = runs_coll
    runs_coll.limit.return_value = runs_coll
    runs_coll.stream.return_value = iter([run_doc])
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-stale", "status": "running"}
    queue_doc.reference = MagicMock()
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.side_effect = lambda: iter([queue_doc])

    race_ref = MagicMock()
    race_ref.get.return_value = _make_existing_doc(
        {"race_id": "ga-senate-2026", "status": "published", "current_run_id": "run-completed"}
    )
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs/active")

    assert resp.status_code == 200
    assert resp.json() == {"runs": [], "count": 0}
    run_ref.update.assert_not_called()
    queue_doc.reference.update.assert_not_called()


def test_active_runs_keeps_run_when_race_current_run_is_stale_terminal():
    """A stale terminal current_run_id should not cause /runs/active to cancel the live run."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_doc = _make_existing_doc(
        {
            "run_id": "run-new",
            "race_id": "ga-senate-2026",
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    new_run_ref = MagicMock()
    old_run_ref = MagicMock()
    old_run_ref.get.return_value = _make_existing_doc({"run_id": "run-old", "status": "cancelled"})

    runs_coll = MagicMock()
    runs_coll.where.return_value = runs_coll
    runs_coll.limit.return_value = runs_coll
    runs_coll.stream.return_value = iter([run_doc])
    runs_coll.document.side_effect = lambda run_id: old_run_ref if run_id == "run-old" else new_run_ref

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.return_value = iter([])

    race_ref = MagicMock()
    race_ref.get.return_value = _make_existing_doc(
        {"race_id": "ga-senate-2026", "status": "published", "current_run_id": "run-old"}
    )
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update_race,
    ):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs/active")

    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["runs"][0]["run_id"] == "run-new"
    new_run_ref.update.assert_not_called()
    mock_update_race.assert_not_called()


def test_list_runs_merges_active_runs_missing_from_recent_query():
    """The dashboard run list should count active continuations even if recent ordering misses them."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    recent_doc = _make_existing_doc(
        {
            "run_id": "run-old",
            "race_id": "old-race-2026",
            "status": "completed",
            "started_at": "2026-04-01T00:00:00+00:00",
        }
    )
    active_doc = _make_existing_doc(
        {
            "run_id": "run-active",
            "race_id": "ga-senate-2026",
            "status": "running",
            "progress_updated_at": datetime.now(timezone.utc).isoformat(),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    recent_query = MagicMock()
    recent_query.limit.return_value = recent_query
    recent_query.stream.return_value = iter([recent_doc])

    active_query = MagicMock()
    active_query.limit.return_value = active_query
    active_query.stream.return_value = iter([active_doc])

    runs_coll = MagicMock()
    runs_coll.order_by.return_value = recent_query
    runs_coll.where.return_value = active_query
    runs_coll.document.return_value = MagicMock()

    races_coll = MagicMock()
    races_coll.document.return_value = _make_missing_doc_ref()

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.return_value = iter([])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "races":
            return races_coll
        if name == "pipeline_queue":
            return queue_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs?limit=10")

    assert resp.status_code == 200
    body = resp.json()
    assert body["active_count"] == 1
    assert body["total_count"] == 2
    assert [run["run_id"] for run in body["runs"]] == ["run-active", "run-old"]


def test_list_runs_uses_canonical_activity_timestamp_for_recent_updates():
    """Runs tab should use one canonical activity query plus a legacy fallback."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    old_started_doc = _make_existing_doc(
        {
            "run_id": "run-started-old",
            "race_id": "old-race-2026",
            "status": "completed",
            "started_at": "2026-04-01T00:00:00+00:00",
            "completed_at": "2026-04-01T00:30:00+00:00",
        }
    )
    recently_completed_doc = _make_existing_doc(
        {
            "run_id": "run-completed-new",
            "race_id": "ar-governor-2026",
            "status": "completed",
            "started_at": "2026-04-01T00:00:00+00:00",
            "completed_at": "2026-05-18T12:00:00+00:00",
            "activity_at": "2026-05-18T12:00:00+00:00",
        }
    )
    recently_progressed_doc = _make_existing_doc(
        {
            "run_id": "run-progress-new",
            "race_id": "ga-senate-2026",
            "status": "running",
            "started_at": "2026-04-01T00:00:00+00:00",
            "progress_updated_at": "2026-05-18T12:01:00+00:00",
            "activity_at": "2026-05-18T12:01:00+00:00",
        }
    )

    def _query_for_order(field, **_kwargs):
        query = MagicMock()
        query.limit.return_value = query
        if field == "activity_at":
            query.stream.return_value = iter([recently_progressed_doc, recently_completed_doc])
        elif field == "started_at":
            query.stream.return_value = iter([old_started_doc])
        else:
            query.stream.return_value = iter([])
        return query

    active_query = MagicMock()
    active_query.stream.return_value = iter([recently_progressed_doc])

    runs_coll = MagicMock()
    runs_coll.order_by.side_effect = _query_for_order
    runs_coll.where.return_value = active_query
    runs_coll.document.return_value = MagicMock()

    races_coll = MagicMock()
    races_coll.document.return_value = _make_missing_doc_ref()

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.return_value = iter([])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "races":
            return races_coll
        if name == "pipeline_queue":
            return queue_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs?limit=10")

    assert resp.status_code == 200
    body = resp.json()
    assert [run["run_id"] for run in body["runs"]] == [
        "run-progress-new",
        "run-completed-new",
        "run-started-old",
    ]


def test_queue_race_success():
    """POST /api/races/queue with SKIP_AUTH writes to Firestore and returns added list."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    db = _build_empty_firestore_mock()

    queue_doc_ref = MagicMock()

    coll_queue = MagicMock()
    coll_queue.document.return_value = queue_doc_ref
    coll_queue.stream.return_value = iter([])
    coll_queue.order_by.return_value = coll_queue

    races_doc_ref = MagicMock()
    races_doc_ref.set.side_effect = lambda *a, **kw: None

    coll_races = MagicMock()
    coll_races.document.return_value = races_doc_ref

    def _coll(name):
        if name == "pipeline_queue":
            return coll_queue
        return coll_races

    db.collection.side_effect = _coll

    import sys

    # Reimport in a clean environment
    if "main" in sys.modules:
        import main as app_module

        firestore_helpers._fs_db = None  # reset singleton
    else:
        import main as app_module

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post(
            "/api/races/queue",
            json={"race_ids": ["ga-senate-2026"]},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["added"]) == 1
    assert body["added"][0]["race_id"] == "ga-senate-2026"
    assert body["errors"] == []


def test_queue_multiple_races_creates_independent_queue_items():
    """Batch queueing should create one queue document and run_id per race."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    db = _build_empty_firestore_mock()
    queue_docs: dict[str, dict] = {}
    race_updates: dict[str, dict] = {}

    def _queue_document(doc_id):
        ref = MagicMock()
        ref.set.side_effect = lambda data, **_kw: queue_docs.__setitem__(doc_id, data)
        return ref

    coll_queue = MagicMock()
    coll_queue.document.side_effect = _queue_document
    coll_queue.stream.return_value = iter([])
    coll_queue.order_by.return_value = coll_queue

    def _race_document(race_id):
        ref = MagicMock()
        ref.set.side_effect = lambda data, **_kw: race_updates.__setitem__(race_id, data)
        # A missing race doc is claimed atomically with create().
        ref.create.side_effect = lambda data, **_kw: race_updates.__setitem__(race_id, data)
        return ref

    coll_races = MagicMock()
    coll_races.document.side_effect = _race_document

    def _coll(name):
        if name == "pipeline_queue":
            return coll_queue
        if name == "races":
            return coll_races
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post(
            "/api/races/queue",
            json={"race_ids": ["ar-senate-2026", "ga-governor-2026"], "options": {"cheap_mode": True}},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert [item["race_id"] for item in body["added"]] == ["ar-senate-2026", "ga-governor-2026"]
    assert len(queue_docs) == 2
    assert len({doc["run_id"] for doc in queue_docs.values()}) == 2
    assert {doc["race_id"] for doc in queue_docs.values()} == {"ar-senate-2026", "ga-governor-2026"}
    assert race_updates["ar-senate-2026"]["current_run_id"] != race_updates["ga-governor-2026"]["current_run_id"]


def test_queue_rejects_duplicate_race_ids_in_same_batch():
    """A batch should not create two active queue docs for the same race."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post(
            "/api/races/queue",
            json={"race_ids": ["ar-senate-2026", "ar-senate-2026"]},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["added"]) == 1
    assert body["errors"] == [{"race_id": "ar-senate-2026", "error": "Duplicate race_id in request"}]


def test_queue_rejects_already_running_race():
    """Do not queue a race already marked queued/running."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    running_doc = _make_existing_doc({"race_id": "ar-senate-2026", "status": "running"})
    running_ref = MagicMock()
    running_ref.get.return_value = running_doc

    coll_races = MagicMock()
    coll_races.document.return_value = running_ref

    coll_queue = MagicMock()
    coll_queue.stream.return_value = iter([])
    coll_queue.order_by.return_value = coll_queue

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return coll_races
        if name == "pipeline_queue":
            return coll_queue
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/queue", json={"race_ids": ["ar-senate-2026"]})

    assert resp.status_code == 200
    body = resp.json()
    assert body["added"] == []
    assert body["errors"] == [{"race_id": "ar-senate-2026", "error": "Race is already running"}]


def test_queue_allows_requeue_when_running_status_is_stale_terminal_run():
    """Queue endpoint should self-heal stale running metadata and allow requeue."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    running_doc = _make_existing_doc(
        {
            "race_id": "ar-senate-2026",
            "status": "running",
            "current_run_id": "run-old",
            "draft_updated_at": "2026-05-18T00:59:45.686753+00:00",
        }
    )
    running_ref = MagicMock()
    running_ref.get.return_value = running_doc

    run_doc = _make_existing_doc({"run_id": "run-old", "status": "cancelled"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc

    queue_lookup_coll = MagicMock()
    queue_lookup_coll.where.return_value = queue_lookup_coll
    queue_lookup_coll.stream.return_value = iter([])

    queue_doc_ref = MagicMock()
    queue_create_coll = MagicMock()
    queue_create_coll.document.return_value = queue_doc_ref

    coll_races = MagicMock()
    coll_races.document.return_value = running_ref

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return coll_races
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            # queue endpoint uses .where(...).stream() and then .document(...).set(...)
            queue_lookup_coll.document.return_value = queue_doc_ref
            return queue_lookup_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update,
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/queue", json={"race_ids": ["ar-senate-2026"]})

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["added"]) == 1
    assert body["errors"] == []
    updates = [c.args for c in mock_update.call_args_list]
    assert any(args[0] == "ar-senate-2026" and args[1].get("status") == "draft" for args in updates)
    # The queued claim is a conditional (last_update_time) write on the race doc.
    claim = running_ref.update.call_args
    assert claim.args[0]["status"] == "queued"
    assert "option" in claim.kwargs


def test_single_race_run_rejects_already_running_race():
    """The single-race run endpoint should enforce the same active-race guard as batch queueing."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    running_doc = _make_existing_doc({"race_id": "ar-senate-2026", "status": "running"})
    running_ref = MagicMock()
    running_ref.get.return_value = running_doc

    coll_races = MagicMock()
    coll_races.document.return_value = running_ref

    queue_doc_ref = MagicMock()
    coll_queue = MagicMock()
    coll_queue.document.return_value = queue_doc_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return coll_races
        if name == "pipeline_queue":
            return coll_queue
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/ar-senate-2026/run", json={"cheap_mode": True})

    assert resp.status_code == 409
    assert resp.json()["detail"] == "Race is already running"
    queue_doc_ref.set.assert_not_called()


def test_single_race_run_allows_when_running_status_is_stale_terminal_run():
    """Single-race run endpoint should self-heal stale running metadata and proceed."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    running_doc = _make_existing_doc(
        {
            "race_id": "ar-senate-2026",
            "status": "running",
            "current_run_id": "run-old",
            "draft_updated_at": "2026-05-18T00:59:45.686753+00:00",
        }
    )
    running_ref = MagicMock()
    running_ref.get.return_value = running_doc

    run_doc = _make_existing_doc({"run_id": "run-old", "status": "cancelled"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc

    queue_lookup_coll = MagicMock()
    queue_lookup_coll.where.return_value = queue_lookup_coll
    queue_lookup_coll.stream.return_value = iter([])

    queue_doc_ref = MagicMock()
    queue_create_coll = MagicMock()
    queue_create_coll.document.return_value = queue_doc_ref

    coll_races = MagicMock()
    coll_races.document.return_value = running_ref

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return coll_races
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            queue_lookup_coll.document.return_value = queue_doc_ref
            return queue_lookup_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update,
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/ar-senate-2026/run", json={"cheap_mode": True})

    assert resp.status_code == 200
    assert resp.json()["status"] == "queued"
    updates = [c.args for c in mock_update.call_args_list]
    assert any(args[0] == "ar-senate-2026" and args[1].get("status") == "draft" for args in updates)
    # The queued claim is a conditional (last_update_time) write on the race doc.
    claim = running_ref.update.call_args
    assert claim.args[0]["status"] == "queued"
    assert "option" in claim.kwargs


def test_run_options_accept_cloud_function_review_fields():
    """Production races-api RunOptions should accept all UI/agent option fields."""
    from request_models import RunOptions

    opts = RunOptions(
        cheap_mode=False,
        save_artifact=True,
        enabled_steps=["review", "iteration"],
        # Model fields are validated against shared/model_catalog.py.
        research_model="deepseek/deepseek-v4.1-flash",
        claude_model="anthropic/claude-haiku-4.5",
        gemini_model="google/gemini-3.5-flash-lite",
        grok_model="x-ai/grok-4.3",
        review_providers=[" claude ", "gemini", "claude"],
    )

    dumped = opts.model_dump(exclude_none=True)
    assert dumped["save_artifact"] is True
    assert dumped["gemini_model"] == "google/gemini-3.5-flash-lite"
    assert dumped["grok_model"] == "x-ai/grok-4.3"
    assert dumped["review_providers"] == ["claude", "gemini"]


def test_run_options_normalize_and_validate_pipeline_controls():
    """Production RunOptions should enforce the same controls as the agent handler."""
    from pydantic import ValidationError
    from request_models import RunOptions

    opts = RunOptions(
        enabled_steps=[" discovery ", "issues", "issues", "review"],
        candidate_names=[" Alice ", "", "Alice"],
        baseline_source="published",
    )
    assert opts.enabled_steps == ["discovery", "issues", "review"]
    assert opts.candidate_names == ["Alice"]
    assert opts.baseline_source == "published"

    with pytest.raises(ValidationError):
        RunOptions(baseline_source="draft")

    with pytest.raises(ValidationError):
        RunOptions(enabled_steps=["not-a-step"])

    with pytest.raises(ValidationError):
        RunOptions(enabled_steps=["iteration"])

    with pytest.raises(ValidationError):
        RunOptions(max_candidates=0)

    with pytest.raises(ValidationError):
        RunOptions(model_overrides={"review": "bad-role"})

    with pytest.raises(ValidationError):
        RunOptions(review_providers=[])


def test_repair_plan_request_deduplicates_and_bounds_races():
    from pydantic import ValidationError
    from request_models import RepairPlanRequest

    request = RepairPlanRequest(race_ids=["ca-house-01-2026", "ca-house-01-2026"])
    assert request.race_ids == ["ca-house-01-2026"]

    with pytest.raises(ValidationError):
        RepairPlanRequest(race_ids=[])

    with pytest.raises(ValidationError):
        RepairPlanRequest(race_ids=["INVALID RACE"])


# ---------------------------------------------------------------------------
# /api/races/queue — invalid race_id rejected
# ---------------------------------------------------------------------------


def test_queue_race_invalid_id():
    """POST /api/races/queue with an invalid race_id returns error, not exception."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    db = _build_empty_firestore_mock()

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.post(
            "/api/races/queue",
            json={"race_ids": ["../../../etc/passwd"]},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["added"] == []
    assert len(body["errors"]) == 1
    assert "invalid" in body["errors"][0]["error"].lower()


def test_list_drafts_returns_summaries_not_ids():
    """The web dashboard expects /api/races/drafts to return Firestore catalog summaries."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    draft_doc = _make_existing_doc(
        {
            "race_id": "az-senate-2026",
            "title": "Arizona Senate 2026",
            "office": "U.S. Senate",
            "jurisdiction": "Arizona",
            "state": "AZ",
            "election_date": "2026-11-03",
            "updated_utc": "2026-05-01T00:00:00Z",
            "status": "draft",
            "draft_updated_at": "2026-05-01T00:00:00Z",
            "candidates": [
                {
                    "name": "Alice Example",
                    "party": "D",
                    "incumbent": False,
                    "image_url": "https://example.com/a.jpg",
                }
            ],
        }
    )

    coll_races = MagicMock()
    coll_races.limit.return_value = coll_races
    coll_races.stream.return_value = iter([draft_doc])
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: coll_races if name == "races" else MagicMock()

    from fastapi.testclient import TestClient

    with (patch("firestore_helpers._get_fs", return_value=db),):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/drafts")

    assert resp.status_code == 200
    body = resp.json()
    assert body["races"][0]["id"] == "az-senate-2026"
    assert body["races"][0]["title"] == "Arizona Senate 2026"
    assert body["races"][0]["candidates"][0]["name"] == "Alice Example"


def test_list_races_uses_firestore_catalog_state_for_draft_flags():
    """Race list should expose draft/published flags from the Firestore catalog."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    stale_doc = _make_existing_doc(
        {
            "race_id": "ga-senate-2026",
            "status": "published",
            "published_at": "2026-04-01T00:00:00Z",
            "published_updated_utc": "2026-04-01T00:00:00Z",
            "published_candidate_count": 3,
            "published_quality_grade": "B",
        }
    )
    active_draft_doc = _make_existing_doc(
        {
            "race_id": "az-senate-2026",
            "status": "published",
            "draft_updated_at": "2026-05-01T00:00:00Z",
            "draft_updated_utc": "2026-05-01T00:00:00Z",
            "draft_candidate_count": 4,
            "draft_quality_grade": "A",
            "published_at": "2026-04-01T00:00:00Z",
            "published_updated_utc": "2026-04-01T00:00:00Z",
            "published_candidate_count": 3,
            "published_quality_grade": "B",
        }
    )
    coll_races = MagicMock()
    coll_races.limit.return_value = coll_races
    coll_races.stream.return_value = iter([stale_doc, active_draft_doc])
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: coll_races if name == "races" else MagicMock()

    from fastapi.testclient import TestClient

    with (patch("firestore_helpers._get_fs", return_value=db),):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races")

    assert resp.status_code == 200
    by_id = {race["race_id"]: race for race in resp.json()["races"]}
    assert by_id["ga-senate-2026"]["status"] == "published"
    assert by_id["ga-senate-2026"]["draft_exists"] is False
    assert by_id["ga-senate-2026"]["published_exists"] is True
    assert by_id["az-senate-2026"]["status"] == "published"
    assert by_id["az-senate-2026"]["draft_exists"] is True
    assert by_id["az-senate-2026"]["published_exists"] is True


def test_list_races_ignores_non_race_catalog_documents():
    os.environ["SKIP_AUTH"] = "true"

    import main as app_module

    firestore_helpers._fs_db = None
    race_doc = _make_existing_doc({"race_id": "ga-senate-2026", "status": "published"})
    aggregate_doc = _make_existing_doc({"race_id": "chamber_forecasts", "status": "published"})
    coll_races = MagicMock()
    coll_races.limit.return_value = coll_races
    coll_races.stream.return_value = iter([race_doc, aggregate_doc])
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: coll_races if name == "races" else MagicMock()

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        response = TestClient(app_module.app).get("/api/races")

    assert response.status_code == 200
    assert [race["race_id"] for race in response.json()["races"]] == ["ga-senate-2026"]


def test_list_races_normalizes_empty_status_when_catalog_shows_draft():
    """Race list should surface draft status when draft metadata exists even if Firestore status is stale."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    stale_doc = _make_existing_doc(
        {
            "race_id": "ri-senate-2026",
            "status": "empty",
            "draft_updated_at": "2026-06-13T23:14:48.340000+00:00",
            "draft_updated_utc": "2026-06-13T23:14:48.340000+00:00",
            "draft_candidate_count": 2,
            "draft_quality_grade": "A",
            "published_at": None,
            "published_updated_utc": None,
        }
    )
    coll_races = MagicMock()
    coll_races.limit.return_value = coll_races
    coll_races.stream.return_value = iter([stale_doc])
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: coll_races if name == "races" else MagicMock()

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races")

    assert resp.status_code == 200
    race = resp.json()["races"][0]
    assert race["race_id"] == "ri-senate-2026"
    assert race["status"] == "draft"
    assert race["draft_exists"] is True
    assert race["published_exists"] is False


def test_repair_plan_endpoint_uses_latest_race_data_without_queueing():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    race_doc = _make_existing_doc(
        {
            "race_id": "ca-house-05-2026",
            "status": "published",
            "published_at": "2026-07-01T00:00:00Z",
            "published_updated_utc": "2026-07-01T00:00:00Z",
            "freshness": "stale",
        }
    )
    races_collection = MagicMock()
    races_collection.document.return_value.get.return_value = race_doc
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_collection if name == "races" else MagicMock()
    race_data = {
        "id": "ca-house-05-2026",
        "candidates": [{"name": "Alice", "issues": {}, "image_url": None}],
    }

    def get_race_json(_race_id, folder):
        return None if folder == "drafts" else race_data

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", side_effect=get_race_json),
    ):
        response = TestClient(app_module.app).post(
            "/api/races/repair-plan",
            json={"race_ids": ["ca-house-05-2026"]},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["race_count"] == 1
    assert body["repair_count"] == 1
    assert body["plans"][0]["race_id"] == "ca-house-05-2026"
    assert body["plans"][0]["estimate_kind"] == "static_ceiling"


@pytest.mark.asyncio
async def test_asset_probe_blocks_private_targets_and_validates_image_content_type():
    from routers.races_admin.records import _probe_asset, _safe_public_asset_url

    assert _safe_public_asset_url("http://127.0.0.1/private") is False
    assert _safe_public_asset_url("http://metadata.google.internal/") is False

    response = MagicMock()
    response.status_code = 200
    response.headers = {"content-type": "image/jpeg", "content-length": "1234"}
    client = MagicMock()
    client.head = AsyncMock(return_value=response)

    with patch("routers.races_admin.records._host_resolves_public", AsyncMock(return_value=True)):
        result = await _probe_asset(client, "image", "https://example.com/photo.jpg")

    assert result["reachable"] is True
    assert result["image_content_type_valid"] is True
    assert result["content_length"] == 1234

    response.status_code = 429
    response.headers = {"content-type": "text/html", "content-length": "1974"}
    with patch("routers.races_admin.records._host_resolves_public", AsyncMock(return_value=True)):
        limited = await _probe_asset(client, "image", "https://example.com/photo.jpg")
    assert limited["status"] == "rate_limited"
    assert limited["reachable"] is True
    assert limited["image_content_type_valid"] is None
    assert limited["image_quality"] is None

    # Gannett papers answer an anonymous HEAD with a 402 paywall; the page is live.
    response.status_code = 402
    response.headers = {"content-type": "text/html", "content-length": "254"}
    with patch("routers.races_admin.records._host_resolves_public", AsyncMock(return_value=True)):
        paywalled = await _probe_asset(client, "source", "https://www.registerguard.com/story/news/politics/x/")
    assert paywalled["reachable"] is True


@pytest.mark.asyncio
async def test_asset_probe_judges_declared_thumbnail_size_before_byte_size():
    from routers.races_admin.records import _probe_asset

    response = MagicMock()
    response.status_code = 200
    response.headers = {"content-type": "image/jpeg", "content-length": "8388"}
    client = MagicMock()
    client.head = AsyncMock(return_value=response)

    async def probe(url):
        with patch("routers.races_admin.records._host_resolves_public", AsyncMock(return_value=True)):
            return await _probe_asset(client, "image", url)

    bp_thumb = "https://s3.amazonaws.com/ballotpedia-api4/files/thumbs/200/300/Cory_Booker.jpg"
    assert (await probe(bp_thumb))["image_quality"] == "content_type_valid"
    assert (await probe("https://example.com/headshot-100x100.jpg"))["image_quality"] == "suspicious_small"
    assert (await probe("https://example.com/headshot.jpg"))["image_quality"] == "suspicious_small"


@pytest.mark.asyncio
async def test_asset_probe_accepts_octet_stream_image_with_image_extension():
    from routers.races_admin.records import _probe_asset

    response = MagicMock()
    response.status_code = 200
    response.headers = {"content-type": "binary/octet-stream", "content-length": "29130"}
    client = MagicMock()
    client.head = AsyncMock(return_value=response)

    async def probe(url):
        with patch("routers.races_admin.records._host_resolves_public", AsyncMock(return_value=True)):
            return await _probe_asset(client, "image", url)

    jpg = await probe("https://assets.civicengine.com/uploads/candidate/headshot/942926/942926.jpg")
    assert jpg["image_content_type_valid"] is True
    assert jpg["image_quality"] == "content_type_valid"
    unknown = await probe("https://example.com/photo")
    assert unknown["image_content_type_valid"] is None
    assert unknown["image_quality"] is None
    response.headers = {"content-type": "text/html", "content-length": "29130"}
    assert (await probe("https://example.com/photo.jpg"))["image_quality"] == "invalid_content_type"


def test_list_races_exposes_public_and_draft_quality_separately():
    """Admin/MCP records should keep draft and published catalog metadata separate."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "ar-governor-2026",
            "status": "published",
            "draft_updated_at": "2026-05-18T02:22:28Z",
            "draft_updated_utc": "2026-05-18T02:22:28Z",
            "draft_candidate_count": 4,
            "draft_quality_grade": "A",
            "published_at": "2026-04-06T16:44:20Z",
            "published_updated_utc": "2026-04-06T16:44:20Z",
            "published_candidate_count": 3,
            "published_quality_grade": None,
        }
    )
    coll_races = MagicMock()
    coll_races.limit.return_value = coll_races
    coll_races.stream.return_value = iter([race_doc])
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: coll_races if name == "races" else MagicMock()

    from fastapi.testclient import TestClient

    with (patch("firestore_helpers._get_fs", return_value=db),):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races")

    assert resp.status_code == 200
    race = resp.json()["races"][0]
    assert race["quality_grade"] is None
    assert race["published_quality_grade"] is None
    assert race["draft_quality_grade"] == "A"
    assert race["candidate_count"] == 3
    assert race["published_candidate_count"] == 3
    assert race["draft_candidate_count"] == 4
    assert race["has_unpublished_changes"] is True


def test_list_races_derives_run_counts_from_pipeline_runs():
    """The races table run count should reflect canonical pipeline_runs docs, not stale race metadata."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "nh-senate-2026",
            "status": "published",
            "total_runs": 0,
            "last_run_status": None,
        }
    )
    races_coll = MagicMock()
    races_coll.limit.return_value = races_coll
    races_coll.stream.return_value = iter([race_doc])

    run_docs = [
        _make_existing_doc(
            {
                "run_id": "run-old",
                "race_id": "nh-senate-2026",
                "status": "failed",
                "completed_at": "2026-05-17T01:00:00+00:00",
            }
        ),
        _make_existing_doc(
            {
                "run_id": "run-new",
                "race_id": "nh-senate-2026",
                "status": "completed",
                "completed_at": "2026-05-17T02:00:00+00:00",
            }
        ),
    ]
    runs_coll = MagicMock()
    runs_coll.stream.return_value = iter(run_docs)

    db = _build_empty_firestore_mock()

    def _collection(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        return MagicMock()

    db.collection.side_effect = _collection

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_list_race_ids", side_effect=lambda prefix: ["nh-senate-2026"] if prefix == "races" else []),
    ):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races")

    assert resp.status_code == 200
    race = resp.json()["races"][0]
    assert race["total_runs"] == 2
    assert race["last_run_id"] == "run-new"
    assert race["last_run_status"] == "completed"


def test_explicit_recheck_reconciles_stale_running_metadata():
    """The mutation endpoint should reconcile stale running metadata."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "ar-senate-2026",
            "status": "running",
            "current_run_id": "run-old",
            "draft_updated_at": "2026-05-18T00:59:45.686753+00:00",
        }
    )
    race_ref = MagicMock()
    race_ref.get.side_effect = [
        race_doc,
        _make_existing_doc({"race_id": "ar-senate-2026", "status": "draft", "current_run_id": None}),
    ]

    races_coll = MagicMock()
    races_coll.limit.return_value = races_coll
    races_coll.stream.return_value = iter([race_doc])
    races_coll.document.return_value = race_ref

    run_doc = _make_existing_doc({"run_id": "run-old", "status": "cancelled"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref
    runs_coll.stream.return_value = iter([])

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.return_value = iter([])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        return MagicMock()

    db.collection.side_effect = _coll

    def _gcs_get(race_id, prefix):
        if race_id == "ar-senate-2026" and prefix == "drafts":
            return {"id": race_id}
        return None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("gcs_helpers._gcs_list_race_ids", side_effect=lambda prefix: ["ar-senate-2026"] if prefix == "drafts" else []),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/recheck?limit=50")

    assert resp.status_code == 200
    race = resp.json()["races"][0]
    assert race["status"] == "draft"
    assert race["current_run_id"] is None
    assert mock_update.called


def test_get_race_record_does_not_reconcile_by_default():
    """Single race fetch must not mutate stale running metadata."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "ar-senate-2026",
            "status": "running",
            "current_run_id": "run-old",
            "draft_updated_at": "2026-05-18T00:59:45.686753+00:00",
        }
    )
    race_ref = MagicMock()
    race_ref.get.side_effect = [
        race_doc,
        _make_existing_doc({"race_id": "ar-senate-2026", "status": "draft", "current_run_id": None}),
    ]

    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    run_doc = _make_existing_doc({"run_id": "run-old", "status": "cancelled"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.return_value = iter([])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        return MagicMock()

    db.collection.side_effect = _coll

    def _gcs_get(race_id, prefix):
        if race_id == "ar-senate-2026" and prefix == "drafts":
            return {"id": race_id}
        return None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/ar-senate-2026")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"
    assert body["current_run_id"] == "run-old"
    assert not mock_update.called


def test_recheck_marks_stale_running_race_failed():
    """A dead Cloud Function should not leave a race permanently running."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    stale_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    race_doc = _make_existing_doc(
        {
            "race_id": "az-senate-2026",
            "status": "running",
            "current_run_id": "run-stale",
        }
    )
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    run_doc = _make_existing_doc(
        {
            "run_id": "run-stale",
            "race_id": "az-senate-2026",
            "status": "running",
            "progress_updated_at": stale_at,
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-stale", "status": "running", "started_at": stale_at}
    queue_doc.reference = MagicMock()
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.side_effect = lambda: iter([queue_doc])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        return MagicMock()

    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_archive_active_if_present", return_value=False),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/az-senate-2026/recheck")

    assert resp.status_code == 200
    run_update = run_ref.update.call_args.args[0]
    assert run_update["status"] == "failed"
    queue_update = queue_doc.reference.update.call_args.args[0]
    assert queue_update["status"] == "failed"
    race_update = mock_update.call_args.args[1]
    assert race_update["status"] == "failed"
    assert race_update["current_run_id"] is None


def test_recheck_clears_stale_current_run_on_inactive_race():
    """Recheck should clean inactive race records whose current_run_id points to a terminal run."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "az-senate-2026",
            "status": "published",
            "current_run_id": "run-old",
        }
    )
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    run_ref = MagicMock()
    run_ref.get.return_value = _make_existing_doc({"run_id": "run-old", "status": "cancelled"})
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        return MagicMock()

    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/az-senate-2026/recheck")

    assert resp.status_code == 200
    mock_update.assert_called_once_with("az-senate-2026", {"current_run_id": None})


def test_recheck_all_marks_stale_running_races_failed():
    """Bulk recheck should reconcile every race record, not just one race."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    stale_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    race_docs = [
        _make_existing_doc({"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-az"}),
        _make_existing_doc({"race_id": "ga-governor-2026", "status": "draft"}),
    ]

    race_refs: dict[str, MagicMock] = {}

    def _race_document(race_id):
        if race_id not in race_refs:
            ref = MagicMock()
            doc_data = next((d.to_dict() for d in race_docs if d.to_dict().get("race_id") == race_id), {})
            ref.get.return_value = _make_existing_doc(doc_data)
            race_refs[race_id] = ref
        return race_refs[race_id]

    races_coll = MagicMock()
    races_coll.limit.return_value = races_coll
    races_coll.stream.return_value = iter(race_docs)
    races_coll.document.side_effect = _race_document

    run_doc = _make_existing_doc(
        {
            "run_id": "run-az",
            "race_id": "az-senate-2026",
            "status": "running",
            "progress_updated_at": stale_at,
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-az", "status": "running", "started_at": stale_at}
    queue_doc.reference = MagicMock()
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.side_effect = lambda: iter([queue_doc])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        return MagicMock()

    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", return_value=None),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/recheck")

    assert resp.status_code == 200
    body = resp.json()
    assert body["checked"] == 2
    assert body["updated"] == 1
    run_ref.update.assert_called()
    queue_doc.reference.update.assert_called()
    queue_update = queue_doc.reference.update.call_args.args[0]
    assert queue_update["status"] == "failed"
    assert queue_update["ttl_at"] > datetime.now(timezone.utc)
    assert mock_update.call_args.args[0] == "az-senate-2026"
    assert mock_update.call_args.args[1]["status"] == "failed"


def test_recheck_clears_stale_current_run_for_cancelled_race():
    """Recheck should clear stale run pointers on inactive/cancelled race records."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "co-senate-2026",
            "status": "cancelled",
            "current_run_id": "run-cancelled-old",
        }
    )
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    run_doc = _make_existing_doc(
        {
            "run_id": "run-cancelled-old",
            "race_id": "co-senate-2026",
            "status": "cancelled",
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        return MagicMock()

    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/co-senate-2026/recheck")

    assert resp.status_code == 200
    mock_update.assert_called_once_with("co-senate-2026", {"current_run_id": None})


def test_recheck_all_clears_stale_current_run_for_inactive_race():
    """Bulk recheck should clear stale pointers even when race status is already inactive."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_docs = [
        _make_existing_doc({"race_id": "co-senate-2026", "status": "cancelled", "current_run_id": "run-old"}),
        _make_existing_doc({"race_id": "ar-governor-2026", "status": "draft"}),
    ]

    race_refs: dict[str, MagicMock] = {}

    def _race_document(race_id):
        if race_id not in race_refs:
            ref = MagicMock()
            doc_data = next((d.to_dict() for d in race_docs if d.to_dict().get("race_id") == race_id), {})
            ref.get.return_value = _make_existing_doc(doc_data)
            race_refs[race_id] = ref
        return race_refs[race_id]

    races_coll = MagicMock()
    races_coll.limit.return_value = races_coll
    races_coll.stream.return_value = iter(race_docs)
    races_coll.document.side_effect = _race_document

    run_doc = _make_existing_doc(
        {
            "run_id": "run-old",
            "race_id": "co-senate-2026",
            "status": "failed",
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return runs_coll
        return MagicMock()

    db.collection.side_effect = _coll

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/recheck")

    assert resp.status_code == 200
    body = resp.json()
    assert body["checked"] == 2
    assert body["updated"] == 1
    mock_update.assert_called_once_with("co-senate-2026", {"current_run_id": None})


def test_recheck_all_uses_bounded_cursor_pages():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    docs = []
    for race_id in ("race-a", "race-b", "race-c"):
        doc = _make_existing_doc({"race_id": race_id, "status": "published"})
        doc.id = race_id
        docs.append(doc)
    races_coll = MagicMock()
    races_coll.limit.return_value.stream.return_value = iter(docs)
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_list_race_ids", return_value=[]),
        patch(
            "routers.races_admin.records._recheck_race_status",
            side_effect=lambda _db, race_id, race: (race, race_id == "race-b"),
        ),
    ):
        response = TestClient(app_module.app).post("/api/races/recheck?limit=2")

    assert response.status_code == 200
    assert response.json()["checked"] == 2
    assert response.json()["updated"] == 1
    assert response.json()["has_more"] is True
    assert response.json()["next_cursor"] == "race-b"


def test_recheck_reconciles_empty_race_to_draft_when_draft_exists():
    """Recheck should correct inactive status drift from empty to draft based on storage."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc(
        {
            "race_id": "ar-senate-2026",
            "status": "empty",
            "current_run_id": None,
            "draft_updated_at": "2026-05-18T00:59:45.686753+00:00",
        }
    )
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    def _gcs_get(race_id, prefix):
        if race_id != "ar-senate-2026":
            return None
        if prefix == "drafts":
            return {"id": race_id}
        return None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/ar-senate-2026/recheck")

    assert resp.status_code == 200
    assert mock_update.call_args.args[0] == "ar-senate-2026"
    update = mock_update.call_args.args[1]
    assert update["status"] == "draft"
    assert update["current_run_id"] is None
    assert update["draft_updated_at"] == "2026-05-18T00:59:45.686753+00:00"
    assert update["published_at"] is None


def test_recheck_all_reconciles_empty_to_draft_from_storage():
    """Bulk recheck should also reconcile inactive storage drift for empty races."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_docs = [
        _make_existing_doc(
            {
                "race_id": "ar-senate-2026",
                "status": "empty",
                "current_run_id": None,
                "draft_updated_at": "2026-05-18T00:59:45.686753+00:00",
            }
        ),
        _make_existing_doc({"race_id": "co-senate-2026", "status": "draft", "current_run_id": None}),
    ]

    race_refs: dict[str, MagicMock] = {}

    def _race_document(race_id):
        if race_id not in race_refs:
            ref = MagicMock()
            doc_data = next((d.to_dict() for d in race_docs if d.to_dict().get("race_id") == race_id), {})
            ref.get.return_value = _make_existing_doc(doc_data)
            race_refs[race_id] = ref
        return race_refs[race_id]

    races_coll = MagicMock()
    races_coll.limit.return_value = races_coll
    races_coll.stream.return_value = iter(race_docs)
    races_coll.document.side_effect = _race_document

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    def _gcs_get(race_id, prefix):
        if race_id == "ar-senate-2026" and prefix == "drafts":
            return {"id": race_id}
        return None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/recheck")

    assert resp.status_code == 200
    body = resp.json()
    assert body["checked"] == 2
    assert body["updated"] == 1
    assert mock_update.call_args.args[0] == "ar-senate-2026"
    update = mock_update.call_args.args[1]
    assert update["status"] == "draft"
    assert update["current_run_id"] is None
    assert update["draft_updated_at"] == "2026-05-18T00:59:45.686753+00:00"
    assert update["published_at"] is None


def test_recheck_all_backfills_catalog_for_gcs_only_race():
    """Bulk recheck should create a Firestore catalog record for races that already exist only in GCS."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    races_coll = MagicMock()
    races_coll.limit.return_value = races_coll
    races_coll.stream.return_value = iter([])

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    def _gcs_get(race_id, prefix):
        if race_id != "az-senate-2026":
            return None
        if prefix == "races":
            return {
                "id": race_id,
                "title": "Arizona Senate 2026",
                "office": "U.S. Senate",
                "jurisdiction": "Arizona",
                "state": "AZ",
                "election_date": "2026-11-03",
                "updated_utc": "2026-05-01T00:00:00Z",
                "candidates": [{"name": "Alice Example"}],
            }
        return None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_list_race_ids", side_effect=lambda prefix: ["az-senate-2026"] if prefix == "races" else []),
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/recheck")

    assert resp.status_code == 200
    body = resp.json()
    assert body["checked"] == 1
    assert body["updated"] == 1
    update = mock_update.call_args.args[1]
    assert mock_update.call_args.args[0] == "az-senate-2026"
    assert update["status"] == "published"
    assert update["title"] == "Arizona Senate 2026"
    assert update["published_updated_utc"] == "2026-05-01T00:00:00Z"
    assert update["draft_updated_at"] is None


def test_recheck_single_backfills_missing_firestore_record_from_storage():
    """Single-race recheck should create a missing Firestore catalog record from storage."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    race_ref = MagicMock()
    race_ref.get.return_value = MagicMock(exists=False)
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    def _gcs_get(race_id, prefix):
        if race_id != "ga-senate-2026":
            return None
        if prefix == "drafts":
            return {
                "id": race_id,
                "title": "Georgia Senate 2026",
                "office": "U.S. Senate",
                "jurisdiction": "Georgia",
                "state": "GA",
                "election_date": "2026-11-03",
                "updated_utc": "2026-06-01T00:00:00Z",
                "candidates": [{"name": "Pat Example"}],
                "validation_grade": {"grade": "A", "passed": True},
            }
        return None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/ga-senate-2026/recheck")

    assert resp.status_code == 200
    race = resp.json()["race"]
    assert race["status"] == "draft"
    assert race["title"] == "Georgia Senate 2026"
    assert race["draft_quality_grade"] == "A"
    update = mock_update.call_args.args[1]
    assert update["draft_updated_utc"] == "2026-06-01T00:00:00Z"


def test_publish_race_clears_draft_timestamp():
    """Publishing should clear draft metadata so the UI no longer shows a stale publishable draft."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    draft_json = {"id": "ar-senate-2026", "title": "Arkansas Senate 2026", "candidates": [{"name": "Alice"}]}

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=draft_json),
        patch("gcs_helpers._publish_race_gcs"),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/ar-senate-2026/publish")

    assert resp.status_code == 200
    update = mock_update.call_args.args[1]
    assert update["status"] == "published"
    assert update["draft_updated_at"] is None
    assert update["current_run_id"] is None


def test_publish_race_rejects_failed_validation_grade():
    """A draft that failed review should not be publishable."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    draft_json = {
        "id": "nh-senate-2026",
        "title": "New Hampshire Senate 2026",
        "candidates": [{"name": "Alice"}],
        "validation_grade": {"grade": "C", "score": 75, "passed": False},
    }

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=draft_json),
        patch("gcs_helpers._publish_race_gcs") as mock_publish,
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/nh-senate-2026/publish")

    assert resp.status_code == 409
    assert "failed validation" in resp.json()["detail"]
    mock_publish.assert_not_called()
    mock_update.assert_not_called()


def test_gcs_publish_helper_rejects_failed_validation_grade():
    """The lower-level publish helper should also reject failed-review data."""
    failed_race = {
        "id": "nh-senate-2026",
        "validation_grade": {"grade": "C", "score": 75, "passed": False},
    }

    with (
        patch("gcs_helpers._gcs_archive_active_if_present") as mock_archive,
        patch("gcs_helpers._gcs_put_race_json") as mock_put,
        patch("gcs_helpers._gcs_delete_race_json") as mock_delete,
        pytest.raises(ValueError, match="failed validation"),
    ):
        gcs_helpers.publish_race_to_gcs("nh-senate-2026", failed_race)

    mock_archive.assert_not_called()
    mock_put.assert_not_called()
    mock_delete.assert_not_called()


def test_gcs_publish_helper_rejects_incomplete_pipeline_state():
    incomplete_race = {
        "id": "nh-senate-2026",
        "pipeline_state": {
            "complete": False,
            "remaining_candidates": ["Alice"],
            "remaining_steps": ["issues", "review"],
        },
    }

    with pytest.raises(ValueError, match="operationally incomplete"):
        gcs_helpers.publish_race_to_gcs("nh-senate-2026", incomplete_race)


def test_gcs_publish_helper_allows_review_only_remaining_with_passing_grade():
    polling_only_race = {
        "id": "nh-senate-2026",
        "reviews": [{"model": "claude", "verdict": "approved", "score": 91, "flags": []}],
        "validation_grade": {"grade": "A", "score": 91, "passed": True},
        "pipeline_state": {
            "complete": False,
            "remaining_candidates": [],
            "remaining_steps": ["review"],
        },
    }

    with (
        patch("gcs_helpers._gcs_archive_active_if_present"),
        patch("gcs_helpers._gcs_put_race_json", return_value=True) as mock_put,
        patch("gcs_helpers._gcs_delete_race_json", return_value=True),
        patch("firestore_helpers._fs_update_race"),
    ):
        gcs_helpers.publish_race_to_gcs("nh-senate-2026", polling_only_race)

    mock_put.assert_called_once()


def test_summary_index_retries_concurrent_write():
    from google.api_core.exceptions import PreconditionFailed

    first_blob = MagicMock()
    first_blob.generation = 7
    first_blob.download_as_text.return_value = "[]"
    first_blob.upload_from_string.side_effect = PreconditionFailed("changed")

    second_blob = MagicMock()
    second_blob.generation = 8
    second_blob.download_as_text.return_value = "[]"

    bucket = MagicMock()
    bucket.blob.side_effect = [first_blob, second_blob]
    client = MagicMock()
    client.bucket.return_value = bucket

    with (
        patch.object(gcs_helpers, "_GCS_BUCKET", "test-bucket"),
        patch("gcs_helpers._get_gcs_admin", return_value=client),
    ):
        gcs_helpers.update_gcs_summaries_json({"az-senate-2026": {"id": "az-senate-2026", "candidates": []}})

    first_blob.upload_from_string.assert_called_once()
    second_blob.upload_from_string.assert_called_once()
    assert second_blob.upload_from_string.call_args.kwargs["if_generation_match"] == 8


def test_gcs_race_id_listing_ignores_summaries_index():
    race_blob = MagicMock()
    race_blob.name = "races/az-senate-2026.json"
    index_blob = MagicMock()
    index_blob.name = "races/summaries.json"
    forecast_blob = MagicMock()
    forecast_blob.name = "races/chamber_forecasts.json"
    bucket = MagicMock()
    bucket.list_blobs.return_value = [race_blob, index_blob, forecast_blob]
    client = MagicMock()
    client.bucket.return_value = bucket

    with (
        patch.object(gcs_helpers, "_GCS_BUCKET", "test-bucket"),
        patch("gcs_helpers._get_gcs_admin", return_value=client),
    ):
        assert gcs_helpers._gcs_list_race_ids("races") == ["az-senate-2026"]


def test_summary_index_raises_when_gcs_client_is_unavailable():
    with (
        patch.object(gcs_helpers, "_GCS_BUCKET", "test-bucket"),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        pytest.raises(RuntimeError, match="GCS client is unavailable"),
    ):
        gcs_helpers.update_gcs_summaries_json({"az-senate-2026": None})


def test_batch_publish_skips_failed_validation_grade():
    """Batch publish should publish good drafts and report failed-review drafts as errors."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    def fake_get(race_id, prefix):
        if race_id == "ar-senate-2026":
            return {"id": race_id, "candidates": [{"name": "Alice"}], "validation_grade": {"passed": True}}
        return {
            "id": race_id,
            "candidates": [{"name": "Bob"}],
            "validation_grade": {"grade": "C", "score": 75, "passed": False},
        }

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", side_effect=fake_get),
        patch("gcs_helpers._publish_race_gcs") as mock_publish,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/publish", json={"race_ids": ["ar-senate-2026", "nh-senate-2026"]})

    assert resp.status_code == 200
    body = resp.json()
    assert body["published"] == ["ar-senate-2026"]
    assert body["errors"][0]["race_id"] == "nh-senate-2026"
    assert "failed validation" in body["errors"][0]["error"]
    mock_publish.assert_called_once()


def test_unpublish_without_draft_does_not_create_phantom_draft():
    """Unpublish should not mark a race draft unless a draft blob actually exists."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=None),
        patch("gcs_helpers._gcs_delete_race_json", return_value=True),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/ga-senate-2026/unpublish")

    assert resp.status_code == 200
    update = mock_update.call_args.args[1]
    assert update["status"] == "empty"
    assert update["published_at"] is None
    assert update["draft_updated_at"] is None


# ---------------------------------------------------------------------------
# /runs/{run_id}/logs — returns sliced entries
# ---------------------------------------------------------------------------


def test_get_run_logs_since():
    """GET /runs/{run_id}/logs?since=2 returns only entries from index 2 onward."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    entries = [{"timestamp": f"2026-01-01T00:00:0{i}Z", "level": "info", "message": f"msg {i}"} for i in range(5)]

    def _make_log_doc(data):
        doc = MagicMock()
        doc.exists = True
        doc.to_dict.return_value = dict(data)
        return doc

    log_docs = [_make_log_doc(e) for e in entries]

    db = _build_empty_firestore_mock()

    # Build nested subcollection mock: pipeline_runs → {run_id} → logs
    log_coll = MagicMock()
    log_coll.limit.return_value = log_coll
    log_coll.stream.return_value = iter(log_docs)

    run_doc_ref = MagicMock()
    run_doc_ref.collection.return_value = log_coll

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_doc_ref

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs/run-abc/logs?since=2")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 5
    assert len(body["logs"]) == 3  # entries 2, 3, 4
    assert body["logs"][0]["message"] == "msg 2"


def test_get_run_logs_pages_after_sorting_full_log_set():
    """Pagination must not apply the Firestore limit before the since offset."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    entries = [{"timestamp": f"2026-01-01T00:00:0{i}Z", "level": "info", "message": f"msg {i}"} for i in range(5)]
    log_docs = [_make_existing_doc(entry) for entry in entries]

    log_coll = MagicMock()
    log_coll.stream.return_value = iter(log_docs)
    run_doc_ref = MagicMock()
    run_doc_ref.collection.return_value = log_coll
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_doc_ref
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else MagicMock()

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs/run-abc/logs?since=2&limit=2")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 5
    assert [entry["message"] for entry in body["logs"]] == ["msg 2", "msg 3"]


def test_get_run_detail_uses_logical_duration_across_continuations():
    """Run detail should show wall-clock duration, not only the final invocation."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_doc = _make_existing_doc(
        {
            "run_id": "run-abc",
            "status": "completed",
            "started_at": "2026-01-01T00:00:00Z",
            "completed_at": "2026-01-01T00:30:00Z",
            "duration_ms": 2500,
        }
    )
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else MagicMock()

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/runs/run-abc")

    assert resp.status_code == 200
    assert resp.json()["duration_ms"] == 1_800_000


def test_delete_active_run_cancels_matching_queue_item():
    """Deleting an active run should cancel its Firestore queue item so the Cloud Function stops."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_doc = _make_existing_doc({"run_id": "run-active", "race_id": "az-senate-2026", "status": "running"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-active", "status": "running"}
    queue_doc.reference = MagicMock()

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([queue_doc])

    race_doc = _make_existing_doc({"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-active"})
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.delete("/runs/run-active")

    assert resp.status_code == 200
    assert resp.json()["message"] == "Run cancelled"
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}
    queue_update = queue_doc.reference.update.call_args.args[0]
    assert queue_update["status"] == "cancelled"
    assert queue_update["lease_owner"] is None
    assert queue_update["lease_expires_at"] is None
    assert queue_update["ttl_at"] > datetime.now(timezone.utc)
    race_update = race_ref.update.call_args
    assert race_update.args[0]["status"] == "cancelled"
    assert race_update.args[0]["current_run_id"] is None
    assert "option" in race_update.kwargs  # last_update_time precondition
    race_ref.set.assert_not_called()


def _run_cancel_client(run_data):
    """Build a TestClient whose pipeline_runs/pipeline_queue/races collections are mocked."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_ref = MagicMock()
    if run_data is None:
        missing = MagicMock()
        missing.exists = False
        run_ref.get.return_value = missing
    else:
        run_ref.get.return_value = _make_existing_doc(run_data)
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-x", "status": "pending"}
    queue_doc.reference = MagicMock()
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([queue_doc])

    race_ref = MagicMock()
    race_ref.get.return_value = _make_existing_doc(
        {"race_id": "az-senate-2026", "status": "queued", "current_run_id": "run-x"}
    )
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: {
        "pipeline_runs": runs_coll,
        "pipeline_queue": queue_coll,
        "races": races_coll,
    }.get(name, MagicMock())
    return db, run_ref, queue_doc


def _call_run_endpoint(db, method, path):
    import main as app_module

    firestore_helpers._fs_db = None
    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        return getattr(tc, method)(path)


def test_cancel_run_endpoint_cancels_active_run():
    db, run_ref, queue_doc = _run_cancel_client({"run_id": "run-x", "race_id": "az-senate-2026", "status": "pending"})
    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")
    assert resp.status_code == 200
    assert resp.json()["message"] == "Run cancelled"
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}
    assert queue_doc.reference.update.call_args.args[0]["status"] == "cancelled"
    db.batch.assert_not_called()


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
def test_cancel_run_endpoint_refuses_finished_runs_without_deleting(status):
    db, run_ref, _ = _run_cancel_client({"run_id": "run-x", "status": status})
    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")
    assert resp.status_code == 409
    run_ref.update.assert_not_called()
    run_ref.delete.assert_not_called()
    db.batch.assert_not_called()


def test_cancel_run_endpoint_404_for_missing_run():
    db, _, _ = _run_cancel_client(None)
    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")
    assert resp.status_code == 404


def test_delete_run_cancel_only_refuses_to_delete_finished_run():
    db, run_ref, _ = _run_cancel_client({"run_id": "run-x", "status": "completed"})
    resp = _call_run_endpoint(db, "delete", "/runs/run-x?cancel_only=true")
    assert resp.status_code == 409
    db.batch.assert_not_called()
    run_ref.delete.assert_not_called()


def test_delete_run_cancel_only_still_cancels_active_run():
    db, run_ref, _ = _run_cancel_client({"run_id": "run-x", "race_id": "az-senate-2026", "status": "running"})
    resp = _call_run_endpoint(db, "delete", "/runs/run-x?cancel_only=true")
    assert resp.status_code == 200
    assert resp.json()["message"] == "Run cancelled"
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}


def test_delete_finished_run_without_cancel_only_still_deletes():
    db, _, _ = _run_cancel_client({"run_id": "run-x", "status": "completed"})
    resp = _call_run_endpoint(db, "delete", "/runs/run-x")
    assert resp.status_code == 200
    assert resp.json()["message"] == "Run deleted"
    db.batch.return_value.commit.assert_called()


def test_delete_superseded_active_run_does_not_cancel_published_race():
    """Cancelling an old active run must not overwrite a completed race record."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_doc = _make_existing_doc({"run_id": "run-stale", "race_id": "ga-senate-2026", "status": "running"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-stale", "status": "running"}
    queue_doc.reference = MagicMock()

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([queue_doc])

    race_doc = _make_existing_doc({"race_id": "ga-senate-2026", "status": "published", "current_run_id": "run-completed"})
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.delete("/runs/run-stale")

    assert resp.status_code == 200
    assert resp.json()["message"] == "Run cancelled"
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}
    queue_update = queue_doc.reference.update.call_args.args[0]
    assert queue_update["status"] == "cancelled"
    assert queue_update["lease_owner"] is None
    assert queue_update["lease_expires_at"] is None
    assert queue_update["ttl_at"] > datetime.now(timezone.utc)
    race_ref.set.assert_not_called()


def test_delete_race_scoped_active_run_cancels_matching_queue_item():
    """Race-scoped run deletion should cancel the same queue item as the global run endpoint."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    run_doc = _make_existing_doc({"run_id": "run-active", "race_id": "az-senate-2026", "status": "running"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc

    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"run_id": "run-active", "status": "pending"}
    queue_doc.reference = MagicMock()

    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.return_value = iter([queue_doc])

    race_doc = _make_existing_doc({"race_id": "az-senate-2026", "status": "running"})
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    import main as app_module

    firestore_helpers._fs_db = None

    from fastapi.testclient import TestClient

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
    ):
        tc = TestClient(app_module.app)
        resp = tc.delete("/api/races/az-senate-2026/runs/run-active")

    assert resp.status_code == 200
    assert resp.json()["message"] == "Run cancelled"
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}
    queue_update = queue_doc.reference.update.call_args.args[0]
    assert queue_update["status"] == "cancelled"
    assert queue_update["lease_owner"] is None
    assert queue_update["ttl_at"] > datetime.now(timezone.utc)
    assert race_ref.update.call_args.args[0]["status"] == "cancelled"


# ---------------------------------------------------------------------------
# verify_token — SKIP_AUTH bypasses JWT validation
# ---------------------------------------------------------------------------


def test_verify_token_skip_auth():
    """With SKIP_AUTH=true, verify_token returns {} without hitting Auth0."""
    os.environ["SKIP_AUTH"] = "true"

    import asyncio

    import auth

    # verify_token reads SKIP_AUTH at call time — no module reload required.
    result = asyncio.run(auth.verify_token(None))
    assert result == {}


# ---------------------------------------------------------------------------
# verify_token — missing credentials returns 401 when auth is enabled
# ---------------------------------------------------------------------------


def test_verify_token_missing_credentials():
    """With SKIP_AUTH=false, missing credentials raises 401."""
    os.environ["SKIP_AUTH"] = "false"
    os.environ["AUTH0_DOMAIN"] = "example.auth0.com"
    os.environ["AUTH0_AUDIENCE"] = "https://api.example.com"

    import asyncio

    import auth
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(auth.verify_token(None))

    assert exc_info.value.status_code == 401


def test_verify_token_accepts_admin_api_key():
    """With ADMIN_API_KEY set, X-Admin-Key authorizes non-browser admin clients."""
    os.environ["SKIP_AUTH"] = "false"
    os.environ["ADMIN_API_KEY"] = "secret"
    os.environ.pop("AUTH0_DOMAIN", None)
    os.environ.pop("AUTH0_AUDIENCE", None)

    import asyncio

    import auth

    result = asyncio.run(auth.verify_token(None, x_admin_key="secret"))
    assert result == {"auth": "admin_api_key"}


def test_verify_token_rejects_wrong_admin_api_key_without_bearer():
    """Wrong X-Admin-Key returns 401 before Auth0 fallback when no bearer token is present."""
    os.environ["SKIP_AUTH"] = "false"
    os.environ["ADMIN_API_KEY"] = "secret"
    os.environ.pop("AUTH0_DOMAIN", None)
    os.environ.pop("AUTH0_AUDIENCE", None)

    import asyncio

    import auth
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(auth.verify_token(None, x_admin_key="wrong"))

    assert exc_info.value.status_code == 401


def test_decode_jwt_refreshes_jwks_once_for_rotated_key(monkeypatch):
    """A token signed by a newly rotated key should refresh a warm JWKS cache."""
    import auth

    monkeypatch.setenv("AUTH0_DOMAIN", "example.auth0.com")
    monkeypatch.setenv("AUTH0_AUDIENCE", "https://api.example.test")
    stale = {"keys": [{"kid": "old-key"}]}
    rotated = {"keys": [{"kid": "new-key"}]}

    with (
        patch("auth._get_jwks", new_callable=AsyncMock, side_effect=[stale, rotated]) as get_jwks,
        patch("auth.jwt.get_unverified_header", return_value={"kid": "new-key"}),
        patch("auth.jwt.PyJWK.from_dict", return_value=MagicMock(key="public-key")),
        patch("auth.jwt.decode", return_value={"sub": "admin"}) as decode,
    ):
        result = asyncio.run(auth._decode_jwt("token"))

    assert result == {"sub": "admin"}
    assert get_jwks.await_count == 2
    get_jwks.assert_any_await("example.auth0.com", force_refresh=True)
    decode.assert_called_once()


def test_admin_endpoint_accepts_admin_api_key_header(monkeypatch):
    """Any verify_token-protected admin route should accept X-Admin-Key."""
    monkeypatch.setenv("SKIP_AUTH", "false")
    monkeypatch.setenv("ADMIN_API_KEY", "secret")
    monkeypatch.delenv("AUTH0_DOMAIN", raising=False)
    monkeypatch.delenv("AUTH0_AUDIENCE", raising=False)

    import main as app_module
    from fastapi.testclient import TestClient

    tc = TestClient(app_module.app)
    resp = tc.get("/steps", headers={"X-Admin-Key": "secret"})

    assert resp.status_code == 200
    assert "steps" in resp.json()


def test_delete_race_record():
    """DELETE /api/races/{race_id} should delete Firestore document, delete GCS files, and update GCS summaries."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    db = _build_empty_firestore_mock()
    race_ref = MagicMock()
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", return_value=None),
        patch("gcs_helpers._gcs_delete_race_json") as mock_delete,
        patch("gcs_helpers.update_gcs_summaries_json") as mock_update_summaries,
    ):
        tc = TestClient(app_module.app)
        resp = tc.delete("/api/races/nh-governor-2026")

    assert resp.status_code == 200
    assert resp.json() == {"message": "Race nh-governor-2026 deleted", "id": "nh-governor-2026"}

    # Verify GCS deletes
    mock_delete.assert_any_call("nh-governor-2026", "races")
    mock_delete.assert_any_call("nh-governor-2026", "drafts")
    assert mock_delete.call_count == 2

    # Verify update_gcs_summaries_json
    mock_update_summaries.assert_called_once_with({"nh-governor-2026": None})

    # Verify Firestore delete
    races_coll.document.assert_called_once_with("nh-governor-2026")
    race_ref.delete.assert_called_once()


def test_delete_race_record_archives_active_artifacts_first():
    os.environ["SKIP_AUTH"] = "true"
    import main as app_module
    from fastapi.testclient import TestClient

    db = _build_empty_firestore_mock()
    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_archive_active_if_present", side_effect=[True, False]) as archive,
        patch("gcs_helpers._gcs_delete_race_json"),
        patch("gcs_helpers.update_gcs_summaries_json"),
    ):
        response = TestClient(app_module.app).delete("/api/races/nh-governor-2026")

    assert response.status_code == 200
    assert archive.call_args_list[0].args == ("nh-governor-2026", "races", "published")
    assert archive.call_args_list[1].args == ("nh-governor-2026", "drafts", "draft")


def test_delete_race_record_refuses_when_archive_fails():
    os.environ["SKIP_AUTH"] = "true"
    import main as app_module
    from fastapi.testclient import TestClient

    with (
        patch("gcs_helpers._gcs_archive_active_if_present", side_effect=RuntimeError("copy failed")),
        patch("gcs_helpers._gcs_delete_race_json") as delete,
    ):
        response = TestClient(app_module.app).delete("/api/races/nh-governor-2026")

    assert response.status_code == 503
    assert "was not deleted" in response.json()["detail"]
    assert "copy failed" not in response.json()["detail"]
    delete.assert_not_called()


# ---------------------------------------------------------------------------
# POST /api/races/{race_id}/cancel
# ---------------------------------------------------------------------------


def test_cancel_race_cancels_active_queue_item_and_run():
    """Cancelling a running race should cancel its queue item and pipeline run, then update the race record."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc({"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-active"})
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    queue_doc = MagicMock()
    queue_doc.to_dict.return_value = {"race_id": "az-senate-2026", "status": "running"}
    queue_doc.reference = MagicMock()
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.stream.return_value = iter([queue_doc])

    run_doc = _make_existing_doc({"run_id": "run-active", "race_id": "az-senate-2026", "status": "running"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_queue":
            return queue_coll
        if name == "pipeline_runs":
            return runs_coll
        return MagicMock()

    db.collection.side_effect = _coll

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/az-senate-2026/cancel")

    assert resp.status_code == 200
    assert resp.json() == {"message": "Race az-senate-2026 cancelled"}

    queue_update = queue_doc.reference.update.call_args.args[0]
    assert queue_update["status"] == "cancelled"
    assert queue_update["lease_owner"] is None
    assert queue_update["lease_expires_at"] is None
    assert queue_update["ttl_at"] > datetime.now(timezone.utc)

    assert run_ref.update.call_count == 1 and run_ref.update.call_args.args[0] == {"status": "cancelled"}
    mock_update.assert_not_called()
    race_update = race_ref.update.call_args.args[0]
    assert race_update["status"] == "cancelled"
    assert race_update["current_run_id"] is None


def test_cancel_race_rejects_when_not_queued_or_running():
    """A race that is not queued/running cannot be cancelled."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    race_doc = _make_existing_doc({"race_id": "az-senate-2026", "status": "published"})
    race_ref = MagicMock()
    race_ref.get.return_value = race_doc
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/az-senate-2026/cancel")

    assert resp.status_code == 400
    assert resp.json()["detail"] == "Race is not queued or running"


def test_cancel_race_not_found():
    """Cancelling a race with no Firestore record returns 404."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    db = _build_empty_firestore_mock()

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.post("/api/races/missing-race/cancel")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Race not found"


# ---------------------------------------------------------------------------
# DELETE /api/races/{race_id}/draft
# ---------------------------------------------------------------------------


def test_delete_draft_race_marks_empty_when_no_published_copy_exists():
    """Deleting the only draft (no published copy) should reset catalog fields and mark the race empty."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    db = _build_empty_firestore_mock()

    def _gcs_get(race_id, prefix):
        return None  # no published copy

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_delete_race_json", return_value=True) as mock_delete,
        patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        tc = TestClient(app_module.app)
        resp = tc.delete("/api/races/nh-governor-2026/draft")

    assert resp.status_code == 200
    assert resp.json() == {"message": "Draft nh-governor-2026 deleted", "id": "nh-governor-2026"}
    mock_delete.assert_called_once_with("nh-governor-2026", "drafts")
    update = mock_update.call_args.args[1]
    assert update["status"] == "empty"
    assert update["draft_updated_at"] is None
    assert update["draft_quality_grade"] is None


def test_delete_draft_race_not_found():
    """Deleting a draft that does not exist in GCS returns 404."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    db = _build_empty_firestore_mock()

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_delete_race_json", return_value=False),
    ):
        tc = TestClient(app_module.app)
        resp = tc.delete("/api/races/missing-race/draft")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Draft not found"


# ---------------------------------------------------------------------------
# GET /api/races/{race_id}/runs and /api/races/{race_id}/runs/{run_id}
# ---------------------------------------------------------------------------


def test_list_race_runs_merges_archived_and_active_runs():
    """Archived per-race run docs and any currently active pipeline_runs doc should both appear, active first."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    archived_doc = _make_existing_doc({"run_id": "run-old", "status": "completed", "started_at": "2026-01-01T00:00:00Z"})
    runs_subcoll = MagicMock()
    runs_subcoll.order_by.return_value = runs_subcoll
    runs_subcoll.limit.return_value = runs_subcoll
    runs_subcoll.stream.return_value = iter([archived_doc])

    race_ref = MagicMock()
    race_ref.collection.return_value = runs_subcoll
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    active_doc = _make_existing_doc({"run_id": "run-active", "race_id": "az-senate-2026", "status": "running"})
    pipeline_runs_coll = MagicMock()
    pipeline_runs_coll.where.return_value = pipeline_runs_coll
    pipeline_runs_coll.stream.return_value = iter([active_doc])

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "races":
            return races_coll
        if name == "pipeline_runs":
            return pipeline_runs_coll
        return MagicMock()

    db.collection.side_effect = _coll

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/az-senate-2026/runs")

    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 2
    run_ids = [r["run_id"] for r in body["runs"]]
    assert run_ids[0] == "run-active"
    assert "run-old" in run_ids


def test_list_race_runs_includes_completed_canonical_runs():
    """Recent completed runs remain visible even before or without archival."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    runs_subcoll = MagicMock()
    runs_subcoll.order_by.return_value = runs_subcoll
    runs_subcoll.limit.return_value = runs_subcoll
    runs_subcoll.stream.return_value = iter([])

    race_ref = MagicMock()
    race_ref.collection.return_value = runs_subcoll
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    completed_doc = _make_existing_doc(
        {
            "run_id": "run-completed",
            "race_id": "ca-house-05-2026",
            "status": "completed",
            "started_at": "2026-07-30T00:00:00Z",
        }
    )
    pipeline_runs_coll = MagicMock()
    pipeline_runs_coll.where.return_value = pipeline_runs_coll
    pipeline_runs_coll.stream.return_value = iter([completed_doc])

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: races_coll if name == "races" else pipeline_runs_coll

    with patch("firestore_helpers._get_fs", return_value=db):
        response = TestClient(app_module.app).get("/api/races/ca-house-05-2026/runs")

    assert response.status_code == 200
    assert response.json()["runs"][0]["run_id"] == "run-completed"


def test_get_race_run_returns_pipeline_run_doc():
    """A run present in the canonical pipeline_runs collection is returned directly."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    run_doc = _make_existing_doc({"run_id": "run-1", "race_id": "az-senate-2026", "status": "completed"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else MagicMock()

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/az-senate-2026/runs/run-1")

    assert resp.status_code == 200
    assert resp.json()["run_id"] == "run-1"
    assert resp.json()["status"] == "completed"


def test_get_race_run_falls_back_to_race_subcollection():
    """When the run is missing from pipeline_runs, fall back to the per-race runs subcollection."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    missing_run_ref = MagicMock()
    missing_run_doc = MagicMock()
    missing_run_doc.exists = False
    missing_run_ref.get.return_value = missing_run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = missing_run_ref

    archived_doc = _make_existing_doc({"run_id": "run-archived", "status": "completed"})
    sub_ref = MagicMock()
    sub_ref.get.return_value = archived_doc
    sub_runs_coll = MagicMock()
    sub_runs_coll.document.return_value = sub_ref
    race_ref = MagicMock()
    race_ref.collection.return_value = sub_runs_coll
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/az-senate-2026/runs/run-archived")

    assert resp.status_code == 200
    assert resp.json()["run_id"] == "run-archived"


def test_get_race_run_not_found():
    """A run missing from both pipeline_runs and the race's runs subcollection returns 404."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None

    missing_run_ref = MagicMock()
    missing_run_doc = MagicMock()
    missing_run_doc.exists = False
    missing_run_ref.get.return_value = missing_run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = missing_run_ref

    missing_sub_ref = MagicMock()
    missing_sub_doc = MagicMock()
    missing_sub_doc.exists = False
    missing_sub_ref.get.return_value = missing_sub_doc
    sub_runs_coll = MagicMock()
    sub_runs_coll.document.return_value = missing_sub_ref
    race_ref = MagicMock()
    race_ref.collection.return_value = sub_runs_coll
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()

    def _coll(name):
        if name == "pipeline_runs":
            return runs_coll
        if name == "races":
            return races_coll
        return MagicMock()

    db.collection.side_effect = _coll

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/az-senate-2026/runs/does-not-exist")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Run not found"


# ---------------------------------------------------------------------------
# GET /api/races/{race_id}/data
# ---------------------------------------------------------------------------


def test_get_race_data_returns_published_by_default():
    """GET .../data with no query param returns the published race JSON from GCS."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    published = {"race_id": "az-senate-2026", "title": "Arizona Senate 2026"}

    def _gcs_get(race_id, prefix):
        return published if prefix == "races" else None

    with patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/az-senate-2026/data")

    assert resp.status_code == 200
    assert resp.json() == published


def test_get_race_data_draft_flag_reads_draft_prefix():
    """GET .../data?draft=true reads the drafts/ prefix instead of races/."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    draft = {"race_id": "az-senate-2026", "title": "Draft Arizona Senate 2026"}

    def _gcs_get(race_id, prefix):
        return draft if prefix == "drafts" else None

    with patch("gcs_helpers._gcs_get_race_json", side_effect=_gcs_get):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/az-senate-2026/data?draft=true")

    assert resp.status_code == 200
    assert resp.json() == draft


def test_get_race_data_not_found():
    """GET .../data returns 404 with a labeled message when nothing exists at that prefix."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    import main as app_module
    from fastapi.testclient import TestClient

    with patch("gcs_helpers._gcs_get_race_json", return_value=None):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/missing-race/data")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Race data not found"

    with patch("gcs_helpers._gcs_get_race_json", return_value=None):
        tc = TestClient(app_module.app)
        resp = tc.get("/api/races/missing-race/data?draft=true")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Draft data not found"


@pytest.mark.asyncio
async def test_race_version_rejects_unsafe_filename():
    from fastapi import HTTPException
    from routers.race_versions import get_race_version

    with pytest.raises(HTTPException) as exc_info:
        await get_race_version("nh-governor-2026", "../draft.json")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Invalid version filename"


@pytest.mark.asyncio
async def test_race_version_hides_provider_error_details():
    from fastapi import HTTPException
    from routers.race_versions import get_race_version

    client = MagicMock()
    blob = client.bucket.return_value.blob.return_value
    blob.exists.side_effect = RuntimeError("internal provider detail")

    with (
        patch.object(gcs_helpers, "_GCS_BUCKET", "test-bucket"),
        patch.object(gcs_helpers, "_get_gcs_admin", return_value=client),
        pytest.raises(HTTPException) as exc_info,
    ):
        await get_race_version("nh-governor-2026", "version.json")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Unable to read archived version"


def test_get_run_logs_cursor_reads_only_incremental_page():
    """Cursor polling should query only documents created after the prior page."""
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"

    def make_doc(doc_id, message):
        doc = MagicMock()
        doc.id = doc_id
        doc.exists = True
        doc.to_dict.return_value = {
            "timestamp": f"2026-01-01T00:00:0{doc_id[-1]}Z",
            "level": "info",
            "message": message,
        }
        return doc

    log_docs = [make_doc("002", "second"), make_doc("003", "third")]
    log_query = MagicMock()
    log_query.order_by.return_value = log_query
    log_query.start_after.return_value = log_query
    log_query.limit.return_value = log_query
    log_query.stream.return_value = iter(log_docs)

    run_doc_ref = MagicMock()
    run_doc_ref.collection.return_value = log_query
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_doc_ref
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else MagicMock()

    import main as app_module
    from fastapi.testclient import TestClient

    with patch("firestore_helpers._get_fs", return_value=db):
        response = TestClient(app_module.app).get("/runs/run-abc/logs?cursor=001&limit=2")

    assert response.status_code == 200
    body = response.json()
    assert [entry["message"] for entry in body["logs"]] == ["second", "third"]
    assert body["next_cursor"] == "003"
    assert body["has_more"] is True
    log_query.order_by.assert_called_once_with("__name__")
    log_query.start_after.assert_called_once_with({"__name__": "001"})
    log_query.limit.assert_called_once_with(2)


def test_pipeline_cost_data_detection_ignores_status_only_runs():
    from routers.pipeline import _has_pipeline_cost_data

    assert not _has_pipeline_cost_data({"run_id": "status-only", "status": "completed", "started_at": "2026-07-01T00:00:00Z"})
    assert _has_pipeline_cost_data({"run_id": "priced", "agent_metrics": {"cost_usd": 0.1}})
    assert _has_pipeline_cost_data({"run_id": "legacy", "payload": {"agent_metrics": {"estimated_usd": 0.2}}})


def test_pipeline_metrics_recovers_profile_from_agent_metrics():
    """A run that took the default profile still reports which tier it ran on.

    Callers only pass ``model_profile`` when naming one explicitly, so reading
    options alone left ~95% of cost records reporting None and most spend
    unattributable to a tier. The worker records the resolved profile in
    ``agent_metrics``; fall back to it.
    """
    from routers.pipeline import _normalize_pipeline_run

    record = _normalize_pipeline_run(
        {
            "race_id": "ar-senate-2026",
            "status": "completed",
            "agent_metrics": {"model_profile": "default", "estimated_usd": 0.4},
            "options": {"enabled_steps": ["issues"]},
        },
        "run-default",
    )

    assert record["model_profile"] == "default"


def test_pipeline_metrics_maps_retired_profile_names_forward():
    """Stored records predating the consolidation must not leak retired names.

    ``web/src/lib/types.ts`` declares model_profile as default|premium|custom, so
    a raw "quality" reaching the dashboard contradicts the wire contract.
    """
    from routers.pipeline import _normalize_pipeline_run

    record = _normalize_pipeline_run(
        {
            "race_id": "fl-house-13-2026",
            "status": "completed",
            "options": {"model_profile": "quality", "enabled_steps": ["issues"]},
        },
        "run-legacy",
    )

    assert record["model_profile"] == "premium"


def test_pipeline_metrics_prefers_explicit_option_over_agent_metrics():
    from routers.pipeline import _normalize_pipeline_run

    record = _normalize_pipeline_run(
        {
            "race_id": "ar-senate-2026",
            "status": "completed",
            "agent_metrics": {"model_profile": "default"},
            "options": {"model_profile": "premium", "enabled_steps": ["issues"]},
        },
        "run-premium",
    )

    assert record["model_profile"] == "premium"


# ---------------------------------------------------------------------------
# Cancel concurrency (update-time preconditions) and race status fallback
# ---------------------------------------------------------------------------


def _precondition_error():
    from google.api_core import exceptions as gexc

    return gexc.FailedPrecondition("update_time mismatch")


def _cancel_world(run_docs, race_data, queue_items=None):
    """Mock db whose run ref returns ``run_docs`` in order and whose race doc is ``race_data``."""
    run_ref = MagicMock()
    run_ref.get.side_effect = [(_make_existing_doc(d) if d is not None else _make_missing_doc_ref().get()) for d in run_docs]
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref

    queue_docs = []
    for item in queue_items or []:
        q = _make_existing_doc(item)
        q.reference = MagicMock()
        queue_docs.append(q)
    queue_coll = MagicMock()
    queue_coll.where.return_value = queue_coll
    queue_coll.limit.return_value = queue_coll
    queue_coll.stream.side_effect = lambda *a, **k: iter(queue_docs)
    queue_coll.document.return_value = queue_docs[0].reference if queue_docs else _make_missing_doc_ref()
    if queue_docs:
        queue_docs[0].reference.get.return_value = queue_docs[0]

    race_ref = MagicMock()
    race_ref.get.return_value = _make_existing_doc(race_data) if race_data is not None else _make_missing_doc_ref().get()
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref

    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: {
        "pipeline_runs": runs_coll,
        "pipeline_queue": queue_coll,
        "races": races_coll,
    }.get(name, MagicMock())
    return db, run_ref, race_ref, queue_docs


def test_cancel_run_returns_409_when_run_finishes_between_read_and_write():
    db, run_ref, race_ref, queue_docs = _cancel_world(
        [
            {"run_id": "run-x", "race_id": "az-senate-2026", "status": "running"},
            {"run_id": "run-x", "race_id": "az-senate-2026", "status": "completed"},
        ],
        {"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-x"},
        [{"run_id": "run-x", "status": "running"}],
    )
    run_ref.update.side_effect = _precondition_error()

    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")

    assert resp.status_code == 409
    assert "completed" in resp.json()["detail"]
    assert run_ref.update.call_count == 1
    assert "option" in run_ref.update.call_args.kwargs
    queue_docs[0].reference.update.assert_not_called()
    race_ref.update.assert_not_called()
    race_ref.set.assert_not_called()


def test_cancel_run_retries_precondition_while_run_still_active():
    db, run_ref, race_ref, _ = _cancel_world(
        [
            {"run_id": "run-x", "race_id": "az-senate-2026", "status": "running"},
            {"run_id": "run-x", "race_id": "az-senate-2026", "status": "running", "progress": 40},
        ],
        {"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-x"},
    )
    run_ref.update.side_effect = [_precondition_error(), None]

    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")

    assert resp.status_code == 200
    assert run_ref.update.call_count == 2
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}


@pytest.mark.parametrize(
    "race_extra, expected",
    [
        ({"published_at": "2026-09-01T00:00:00Z", "draft_updated_at": "2026-09-02T00:00:00Z"}, "published"),
        ({"draft_updated_at": "2026-09-02T00:00:00Z"}, "draft"),
        ({}, "cancelled"),
    ],
)
def test_cancel_run_restores_published_or_draft_race_status(race_extra, expected):
    db, _, race_ref, _ = _cancel_world(
        [{"run_id": "run-x", "race_id": "az-senate-2026", "status": "running"}],
        {"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-x", **race_extra},
    )

    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")

    assert resp.status_code == 200
    update = race_ref.update.call_args
    assert update.args[0]["status"] == expected
    assert update.args[0]["current_run_id"] is None
    assert "option" in update.kwargs


def test_cancel_run_race_settle_rereads_on_precondition_failure():
    db, _, race_ref, _ = _cancel_world(
        [{"run_id": "run-x", "race_id": "az-senate-2026", "status": "running"}],
        {"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-x"},
    )
    # Second read: a new run took over the race between our read and write.
    race_ref.get.side_effect = [
        _make_existing_doc({"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-x"}),
        _make_existing_doc({"race_id": "az-senate-2026", "status": "queued", "current_run_id": "run-new"}),
    ]
    race_ref.update.side_effect = _precondition_error()

    resp = _call_run_endpoint(db, "post", "/runs/run-x/cancel")

    assert resp.status_code == 200
    assert race_ref.update.call_count == 1  # no retry: the race now belongs to run-new


@pytest.mark.parametrize(
    "race_extra, expected",
    [
        ({"published_at": "2026-09-01T00:00:00Z"}, "published"),
        ({"draft_updated_at": "2026-09-02T00:00:00Z"}, "draft"),
        ({}, "idle"),
    ],
)
def test_clear_pending_queue_restores_race_status(race_extra, expected):
    db, _, race_ref, queue_docs = _cancel_world(
        [],
        {"race_id": "az-senate-2026", "status": "queued", "current_run_id": "run-x", **race_extra},
        [{"id": "q1", "race_id": "az-senate-2026", "run_id": "run-x", "status": "pending"}],
    )

    resp = _call_run_endpoint(db, "delete", "/api/queue/pending")

    assert resp.status_code == 200
    assert resp.json() == {"removed": 1}
    assert queue_docs[0].reference.update.call_args.args[0]["status"] == "cancelled"
    assert race_ref.update.call_args.args[0]["status"] == expected


def test_clear_pending_queue_skips_item_claimed_by_worker():
    db, _, race_ref, queue_docs = _cancel_world(
        [],
        {"race_id": "az-senate-2026", "status": "queued", "current_run_id": "run-x"},
        [{"id": "q1", "race_id": "az-senate-2026", "run_id": "run-x", "status": "pending"}],
    )
    queue_docs[0].reference.update.side_effect = _precondition_error()
    queue_docs[0].reference.get.return_value = _make_existing_doc(
        {"id": "q1", "race_id": "az-senate-2026", "run_id": "run-x", "status": "running"}
    )

    resp = _call_run_endpoint(db, "delete", "/api/queue/pending")

    assert resp.json() == {"removed": 0}
    race_ref.update.assert_not_called()


def test_remove_pending_queue_item_restores_published_race_status():
    db, _, race_ref, _ = _cancel_world(
        [],
        {"race_id": "az-senate-2026", "status": "queued", "current_run_id": "run-x", "published_at": "2026-09-01"},
        [{"id": "q1", "race_id": "az-senate-2026", "run_id": "run-x", "status": "pending"}],
    )

    resp = _call_run_endpoint(db, "delete", "/api/queue/q1")

    assert resp.status_code == 200
    assert resp.json()["action"] == "cancelled"
    assert race_ref.update.call_args.args[0]["status"] == "published"


def test_cancel_race_restores_draft_status():
    db, run_ref, race_ref, _ = _cancel_world(
        [{"run_id": "run-x", "race_id": "az-senate-2026", "status": "running"}],
        {"race_id": "az-senate-2026", "status": "running", "current_run_id": "run-x", "draft_updated_at": "2026-09-02"},
        [{"race_id": "az-senate-2026", "run_id": "run-x", "status": "running"}],
    )

    resp = _call_run_endpoint(db, "post", "/api/races/az-senate-2026/cancel")

    assert resp.status_code == 200
    assert run_ref.update.call_args.args[0] == {"status": "cancelled"}
    assert race_ref.update.call_args.args[0]["status"] == "draft"


# ---------------------------------------------------------------------------
# Log tail mode and run-history read costs
# ---------------------------------------------------------------------------


def _log_world(log_docs):
    log_query = MagicMock()
    log_query.limit.return_value = log_query
    log_query.stream.return_value = iter(log_docs)
    log_coll = MagicMock()
    log_coll.order_by.return_value = log_query
    run_doc_ref = MagicMock()
    run_doc_ref.collection.return_value = log_coll
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_doc_ref
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else MagicMock()
    return db, log_coll, log_query


def _log_doc(doc_id, message):
    doc = _make_existing_doc({"level": "info", "message": message})
    doc.id = doc_id
    return doc


def test_get_run_logs_tail_reads_only_newest_page_in_ascending_order():
    # Firestore returns newest first for the descending tail query.
    db, log_coll, log_query = _log_world([_log_doc("0005", "msg 5"), _log_doc("0004", "msg 4"), _log_doc("0003", "msg 3")])

    resp = _call_run_endpoint(db, "get", "/runs/run-abc/logs?tail=true&limit=3")

    assert resp.status_code == 200
    body = resp.json()
    assert [entry["message"] for entry in body["logs"]] == ["msg 3", "msg 4", "msg 5"]
    assert body["next_cursor"] == "0005"  # forward polling resumes after the newest entry
    assert body["has_more"] is False
    assert body["truncated"] is True
    log_coll.order_by.assert_called_once_with("__name__", direction="DESCENDING")
    log_query.limit.assert_called_once_with(3)
    log_coll.stream.assert_not_called()  # never a full subcollection scan


def test_get_run_logs_tail_short_run_is_not_truncated():
    db, _, _ = _log_world([_log_doc("0002", "msg 2"), _log_doc("0001", "msg 1")])

    body = _call_run_endpoint(db, "get", "/runs/run-abc/logs?tail=true&limit=10").json()

    assert [entry["id"] for entry in body["logs"]] == ["0001", "0002"]
    assert body["truncated"] is False


def test_get_run_logs_tail_empty_run_has_no_cursor():
    db, _, _ = _log_world([])

    body = _call_run_endpoint(db, "get", "/runs/run-abc/logs?tail=true").json()

    assert body["logs"] == [] and body["next_cursor"] is None


def _runs_list_world(canonical, legacy):
    calls = {"activity_at": 0, "started_at": 0}

    def _order(field, **_kwargs):
        calls[field] = calls.get(field, 0) + 1
        query = MagicMock()
        query.limit.return_value = query
        source = canonical if field == "activity_at" else legacy
        query.stream.side_effect = lambda *a, **k: iter([_make_existing_doc(d) for d in source])
        return query

    active_query = MagicMock()
    active_query.limit.return_value = active_query
    active_query.stream.side_effect = lambda *a, **k: iter([])
    runs_coll = MagicMock()
    runs_coll.order_by.side_effect = _order
    runs_coll.where.return_value = active_query
    db = _build_empty_firestore_mock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else MagicMock()
    return db, calls


def test_list_runs_skips_legacy_query_when_canonical_page_is_full():
    canonical = [
        {"run_id": f"run-{i}", "status": "completed", "activity_at": f"2026-09-0{i + 1}T00:00:00+00:00"} for i in range(2)
    ]
    db, calls = _runs_list_world(canonical, [])

    body = _call_run_endpoint(db, "get", "/runs?limit=2").json()

    assert len(body["runs"]) == 2
    assert calls["started_at"] == 0


def test_list_runs_caches_static_legacy_run_set_between_polls():
    from routers import runs as runs_router

    runs_router._invalidate_legacy_runs_cache()
    canonical = [{"run_id": "run-new", "status": "completed", "activity_at": "2026-09-01T00:00:00+00:00"}]
    legacy = [
        {"run_id": "run-new", "status": "completed", "started_at": "2026-08-31T00:00:00+00:00", "activity_at": "x"},
        {"run_id": "run-legacy", "status": "completed", "started_at": "2026-01-01T00:00:00+00:00"},
    ]
    db, calls = _runs_list_world(canonical, legacy)

    first = _call_run_endpoint(db, "get", "/runs?limit=50").json()
    second = _call_run_endpoint(db, "get", "/runs?limit=50").json()

    assert [r["run_id"] for r in first["runs"]] == ["run-new", "run-legacy"]
    assert [r["run_id"] for r in second["runs"]] == ["run-new", "run-legacy"]
    assert calls["started_at"] == 1  # legacy docs read once, not every poll
    runs_router._invalidate_legacy_runs_cache()


# ---------------------------------------------------------------------------
# Audit regression tests
# ---------------------------------------------------------------------------


def test_race_id_validation_rejects_trailing_newline():
    from fastapi import HTTPException
    from pydantic import ValidationError
    from request_models import RepairPlanRequest, validate_race_id

    validate_race_id("ga-senate-2026")
    with pytest.raises(HTTPException):
        validate_race_id("ga-senate-2026\n")
    with pytest.raises(ValidationError):
        RepairPlanRequest(race_ids=["ga-senate-2026\nx"])
    # RepairPlanRequest strips whitespace first, so check the shared regex directly too.
    from request_models import _RACE_ID_RE

    assert _RACE_ID_RE.fullmatch("ga-senate-2026\n") is None


def test_batch_requests_cap_race_id_count():
    from pydantic import ValidationError
    from request_models import MAX_BATCH_RACE_IDS, BatchPublishRequest, RaceQueueRequest

    ids = [f"race-{i}" for i in range(MAX_BATCH_RACE_IDS)]
    assert len(BatchPublishRequest(race_ids=ids).race_ids) == MAX_BATCH_RACE_IDS
    assert len(RaceQueueRequest(race_ids=ids).race_ids) == MAX_BATCH_RACE_IDS
    with pytest.raises(ValidationError):
        BatchPublishRequest(race_ids=ids + ["one-too-many"])
    with pytest.raises(ValidationError):
        RaceQueueRequest(race_ids=ids + ["one-too-many"])


def _draft_blob_bucket(blob):
    bucket = MagicMock()
    bucket.blob.return_value = blob
    client = MagicMock()
    client.bucket.return_value = bucket
    return client


def test_publish_draft_delete_is_pinned_to_read_generation(monkeypatch):
    draft = {"id": "ga-senate-2026", "candidates": [{"name": "Alice"}]}
    blob = MagicMock()
    blob.generation = 42
    blob.download_as_text.return_value = json.dumps(draft)
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "bucket")
    monkeypatch.setattr(gcs_helpers, "_get_gcs_admin", lambda: _draft_blob_bucket(blob))

    assert gcs_helpers._gcs_delete_published_draft("ga-senate-2026", draft) is True
    blob.download_as_text.assert_called_once_with(if_generation_match=42)
    blob.delete.assert_called_once_with(if_generation_match=42)


def test_publish_keeps_newer_draft_written_concurrently(monkeypatch):
    from google.api_core.exceptions import PreconditionFailed

    draft = {"id": "ga-senate-2026", "candidates": [{"name": "Alice"}]}
    newer = {"id": "ga-senate-2026", "candidates": [{"name": "Alice"}, {"name": "Bob"}]}
    blob = MagicMock()
    blob.generation = 7
    blob.download_as_text.return_value = json.dumps(newer)
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "bucket")
    monkeypatch.setattr(gcs_helpers, "_get_gcs_admin", lambda: _draft_blob_bucket(blob))

    # Content changed since the publish read it: the newer draft must survive.
    assert gcs_helpers._gcs_delete_published_draft("ga-senate-2026", draft) is False
    blob.delete.assert_not_called()

    # Draft replaced between the re-read and the delete: precondition protects it.
    blob.download_as_text.return_value = json.dumps(draft)
    blob.delete.side_effect = PreconditionFailed("generation mismatch")
    assert gcs_helpers._gcs_delete_published_draft("ga-senate-2026", draft) is False

    with (
        patch("gcs_helpers._gcs_archive_active_if_present"),
        patch("gcs_helpers._gcs_put_race_json", return_value=True),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        assert gcs_helpers.publish_race_to_gcs("ga-senate-2026", draft) is False
    assert "draft_updated_at" not in mock_update.call_args.args[1]


def test_gcs_get_race_json_only_treats_not_found_as_missing(monkeypatch):
    from google.api_core.exceptions import NotFound, ServiceUnavailable

    blob = MagicMock()
    blob.exists.return_value = True
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "bucket")
    monkeypatch.setattr(gcs_helpers, "_get_gcs_admin", lambda: _draft_blob_bucket(blob))

    blob.download_as_text.side_effect = NotFound("gone")
    assert gcs_helpers._gcs_get_race_json("ga-senate-2026", "drafts") is None

    blob.download_as_text.side_effect = ServiceUnavailable("transient")
    with pytest.raises(ServiceUnavailable):
        gcs_helpers._gcs_get_race_json("ga-senate-2026", "drafts")


def test_batch_publish_hides_storage_value_error_text():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"
    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None
    draft_json = {"id": "ar-senate-2026", "title": "Arkansas Senate 2026", "candidates": [{"name": "Alice"}]}

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=draft_json),
        patch("gcs_helpers._publish_race_gcs", side_effect=ValueError("secret internals at /srv/app")),
    ):
        resp = TestClient(app_module.app).post("/api/races/publish", json={"race_ids": ["ar-senate-2026"]})

    assert resp.status_code == 200
    body = resp.json()
    assert body["published"] == []
    error = body["errors"][0]["error"]
    assert "secret internals" not in error
    assert error == "Publish validation failed; see server logs"


def test_publish_still_updates_catalog_when_summaries_index_fails():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"
    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None
    draft_json = {"id": "ar-senate-2026", "title": "Arkansas Senate 2026", "candidates": [{"name": "Alice"}]}

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=draft_json),
        patch("gcs_helpers._publish_race_gcs", return_value=True),
        patch("gcs_helpers.update_gcs_summaries_json", side_effect=RuntimeError("index conflict")),
        patch("firestore_helpers._fs_update_race") as mock_update,
        patch("routers.races_admin.drafts._clear_public_race_cache") as mock_clear,
    ):
        tc = TestClient(app_module.app)
        single = tc.post("/api/races/ar-senate-2026/publish")
        batch = tc.post("/api/races/publish", json={"race_ids": ["ar-senate-2026"]})

    assert single.status_code == 502
    assert single.json()["detail"]["published"] == ["ar-senate-2026"]
    assert single.json()["detail"]["summaries_error"] == "summaries.json update failed; see server logs"
    assert batch.status_code == 200
    assert batch.json()["published"] == ["ar-senate-2026"]
    assert batch.json()["summaries_error"] == "summaries.json update failed; see server logs"
    assert [c.args[1]["status"] for c in mock_update.call_args_list] == ["published", "published"]
    assert mock_clear.call_count == 2


def test_restore_version_keeps_published_race_published():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"
    import main as app_module
    from fastapi.testclient import TestClient

    version = {"id": "ga-senate-2026", "updated_utc": "2026-05-01T00:00:00Z", "candidates": [{"name": "Alice"}]}
    source = MagicMock()
    source.exists.return_value = True
    source.download_as_text.return_value = json.dumps(version)
    bucket = MagicMock()
    bucket.blob.return_value = source
    client = MagicMock()
    client.bucket.return_value = bucket

    def fake_get(_race_id, prefix):
        return {"id": "ga-senate-2026"} if prefix == "races" else None

    with (
        patch("gcs_helpers._GCS_BUCKET", "bucket"),
        patch("gcs_helpers._get_gcs_admin", return_value=client),
        patch("gcs_helpers._gcs_get_race_json", side_effect=fake_get),
        patch("gcs_helpers._gcs_archive_active_if_present"),
        patch("gcs_helpers._gcs_put_race_json", return_value=True),
        patch("firestore_helpers._fs_update_race") as mock_update,
    ):
        resp = TestClient(app_module.app).post("/api/races/ga-senate-2026/versions/20260501T000000Z-published.json/restore")

    assert resp.status_code == 200
    update = mock_update.call_args.args[1]
    assert update["status"] == "published"
    assert "published_at" not in update


def test_claim_race_for_run_rejects_concurrent_claim():
    """Losing a create()/update-time race re-reads and reports the winner's status."""
    from google.api_core.exceptions import AlreadyExists

    race_ref = MagicMock()
    race_ref.get.side_effect = [
        _make_missing_doc_ref().get(),
        _make_existing_doc({"status": "queued", "current_run_id": "run-other"}),
    ]
    race_ref.create.side_effect = AlreadyExists("created concurrently")
    db = MagicMock()
    db.collection.return_value.document.return_value = race_ref

    assert firestore_helpers._claim_race_for_run(db, "ga-senate-2026", "run-mine") == "Race is already queued"
    race_ref.update.assert_not_called()


def test_claim_race_for_run_rereads_after_update_time_conflict():
    from google.api_core.exceptions import FailedPrecondition

    race_ref = MagicMock()
    race_ref.get.side_effect = [
        _make_existing_doc({"status": "draft"}),
        _make_existing_doc({"status": "queued", "current_run_id": "run-other"}),
    ]
    race_ref.update.side_effect = FailedPrecondition("update_time mismatch")
    db = MagicMock()
    db.collection.return_value.document.return_value = race_ref

    assert firestore_helpers._claim_race_for_run(db, "ga-senate-2026", "run-mine") == "Race is already queued"
    assert race_ref.update.call_count == 1
    assert "option" in race_ref.update.call_args.kwargs


def test_race_run_endpoints_reject_run_from_another_race():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"
    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None
    run_doc = _make_existing_doc({"run_id": "run-1", "race_id": "ga-senate-2026", "status": "completed"})
    run_ref = MagicMock()
    run_ref.get.return_value = run_doc
    runs_coll = MagicMock()
    runs_coll.document.return_value = run_ref
    races_coll = MagicMock()
    races_coll.document.return_value.collection.return_value.document.return_value = _make_missing_doc_ref()
    db = MagicMock()
    db.collection.side_effect = lambda name: runs_coll if name == "pipeline_runs" else races_coll

    with patch("firestore_helpers._get_fs", return_value=db):
        tc = TestClient(app_module.app)
        get_resp = tc.get("/api/races/az-senate-2026/runs/run-1")
        delete_resp = tc.delete("/api/races/az-senate-2026/runs/run-1")

    assert get_resp.status_code == 404
    assert delete_resp.status_code == 404
    run_ref.delete.assert_not_called()


# ---------------------------------------------------------------------------
# Audit fixes: reserved IDs, index consistency, heal, listing, archive, auth
# ---------------------------------------------------------------------------


def _admin_test_client():
    os.environ["SKIP_AUTH"] = "true"
    os.environ["ADMIN_API_KEY"] = "test-key"
    import main as app_module
    from fastapi.testclient import TestClient

    firestore_helpers._fs_db = None
    return TestClient(app_module.app)


@pytest.mark.parametrize("reserved", ["summaries", "chamber_forecasts"])
def test_reserved_index_stems_are_never_race_ids(reserved):
    """`summaries` would address races/summaries.json, the public index itself."""
    from fastapi import HTTPException
    from pydantic import ValidationError
    from request_models import RepairPlanRequest, validate_race_id

    with pytest.raises(HTTPException) as exc_info:
        validate_race_id(reserved)
    assert exc_info.value.status_code == 400
    with pytest.raises(ValidationError):
        RepairPlanRequest(race_ids=[reserved])

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_delete_race_json") as delete_blob,
        patch("gcs_helpers.update_gcs_summaries_json") as update_index,
    ):
        tc = _admin_test_client()
        unpublish = tc.post(f"/api/races/{reserved}/unpublish")
        delete = tc.delete(f"/api/races/{reserved}")
        queued = tc.post("/api/races/queue", json={"race_ids": [reserved]})

    assert unpublish.status_code == 400
    assert delete.status_code == 400
    assert queued.json()["errors"] == [{"race_id": reserved, "error": "Invalid race_id format"}]
    delete_blob.assert_not_called()
    update_index.assert_not_called()


def test_unpublish_retry_removes_index_entry_when_blob_already_gone():
    """A prior unpublish that deleted the blob but failed the index update must be repairable."""
    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=None),
        patch("gcs_helpers._gcs_delete_race_json", return_value=False),
        patch("gcs_helpers.update_gcs_summaries_json") as update_index,
        patch("firestore_helpers._fs_update_race") as fs_update,
    ):
        resp = _admin_test_client().post("/api/races/ga-senate-2026/unpublish")

    assert resp.status_code == 404
    update_index.assert_called_once_with({"ga-senate-2026": None})
    fs_update.assert_not_called()


def test_unpublish_index_failure_still_updates_catalog_and_reports_502():
    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=None),
        patch("gcs_helpers._gcs_delete_race_json", return_value=True),
        patch("gcs_helpers.update_gcs_summaries_json", side_effect=RuntimeError("index conflict")),
        patch("firestore_helpers._fs_update_race") as fs_update,
        patch("routers.races_admin.drafts._clear_public_race_cache") as clear_cache,
    ):
        resp = _admin_test_client().post("/api/races/ga-senate-2026/unpublish")

    assert resp.status_code == 502
    assert resp.json()["detail"]["unpublished"] == ["ga-senate-2026"]
    assert "index conflict" not in json.dumps(resp.json())
    assert fs_update.call_args.args[1]["status"] == "empty"
    clear_cache.assert_called_once()


def test_delete_race_index_failure_still_deletes_catalog_and_reports_502():
    db = _build_empty_firestore_mock()
    race_ref = MagicMock()
    races_coll = MagicMock()
    races_coll.document.return_value = race_ref
    db.collection.side_effect = lambda name: races_coll if name == "races" else MagicMock()

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_archive_active_if_present", return_value=False),
        patch("gcs_helpers._gcs_delete_race_json"),
        patch("gcs_helpers.update_gcs_summaries_json", side_effect=RuntimeError("index conflict")),
    ):
        resp = _admin_test_client().delete("/api/races/nh-governor-2026")

    assert resp.status_code == 502
    assert resp.json()["detail"]["deleted"] == ["nh-governor-2026"]
    race_ref.delete.assert_called_once()


def test_queue_heals_stale_queued_race_doc():
    """Race docs use `queued`, not the queue-item `pending`; a stuck `queued` race must heal."""
    from routers import queue
    from routers.races_admin import helpers

    assert queue._self_heal_stale_active_race is helpers._self_heal_stale_active_race

    db = MagicMock()
    run_ref = MagicMock()
    run_ref.get.return_value = _make_missing_doc_ref().get()
    db.collection.return_value.document.return_value = run_ref
    stale = {"status": "queued", "current_run_id": "run-dead", "published_at": "2026-01-01T00:00:00Z"}

    with patch("firestore_helpers._fs_update_race") as fs_update:
        healed = queue._self_heal_stale_active_race(db, "ga-senate-2026", stale)

    assert healed["status"] == "published"
    assert healed["current_run_id"] is None
    fs_update.assert_called_once_with("ga-senate-2026", {"status": "published", "current_run_id": None})


def test_queue_hides_unexpected_exception_text():
    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("routers.queue.assert_race_admitted", side_effect=RuntimeError("secret internals")),
    ):
        resp = _admin_test_client().post("/api/races/queue", json={"race_ids": ["ga-senate-2026"]})

    error = resp.json()["errors"][0]["error"]
    assert "secret internals" not in error
    assert "server logs" in error


def test_gcs_race_listing_pages_past_500(monkeypatch):
    blobs = [MagicMock(name=f"b{index}") for index in range(506)]
    for index, blob in enumerate(blobs):
        blob.name = f"races/race-{index:03d}.json"
    summaries_blob = MagicMock()
    summaries_blob.name = "races/summaries.json"
    bucket = MagicMock()
    bucket.list_blobs.return_value = iter([*blobs, summaries_blob])
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "bucket")
    monkeypatch.setattr(gcs_helpers, "_get_gcs_admin", lambda: MagicMock(bucket=MagicMock(return_value=bucket)))

    ids = gcs_helpers._gcs_list_race_ids("races")

    assert len(ids) == 506
    assert "summaries" not in ids
    assert "max_results" not in bucket.list_blobs.call_args.kwargs


def test_publish_aborts_when_prior_version_cannot_be_archived():
    race = {"id": "ga-senate-2026", "candidates": [{"name": "Alice"}]}
    with (
        patch("gcs_helpers._gcs_archive_active_if_present", side_effect=RuntimeError("copy failed")),
        patch("gcs_helpers._gcs_put_race_json") as put,
        pytest.raises(RuntimeError),
    ):
        gcs_helpers.publish_race_to_gcs("ga-senate-2026", race)
    put.assert_not_called()


def test_publish_rejects_draft_whose_id_differs_from_race_id():
    race = {"id": "ga-senate-2024", "candidates": [{"name": "Alice"}]}
    with pytest.raises(ValueError, match="does not match race_id"):
        gcs_helpers.publish_race_to_gcs("ga-senate-2026", race)

    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=race),
        patch("gcs_helpers._publish_race_gcs") as publish,
    ):
        resp = _admin_test_client().post("/api/races/ga-senate-2026/publish")
    assert resp.status_code == 409
    publish.assert_not_called()


def test_summary_index_entry_is_keyed_by_storage_race_id():
    summary = gcs_helpers._summary_from_race_data(
        "ga-senate-2026",
        {"id": "stale-id", "validation_grade": {"grade": "B"}, "candidates": [{"name": "Alice"}]},
    )
    assert summary["id"] == "ga-senate-2026"
    assert summary["quality_grade"] == "B"

    from simple_publish_service import SimplePublishService

    assert SimplePublishService._summary_from_race_data("ga-senate-2026", {"id": "x"}) == gcs_helpers._summary_from_race_data(
        "ga-senate-2026", {"id": "x"}
    )


def _restore_client_patches(version, put_ok=True, archive_error=None):
    source = MagicMock()
    source.exists.return_value = True
    source.download_as_text.return_value = json.dumps(version)
    bucket = MagicMock()
    bucket.blob.return_value = source
    client = MagicMock()
    client.bucket.return_value = bucket
    return (
        patch("gcs_helpers._GCS_BUCKET", "bucket"),
        patch("gcs_helpers._get_gcs_admin", return_value=client),
        patch("gcs_helpers._gcs_get_race_json", return_value=None),
        patch("gcs_helpers._gcs_archive_active_if_present", side_effect=archive_error),
        patch("gcs_helpers._gcs_put_race_json", return_value=put_ok),
        patch("firestore_helpers._fs_update_race"),
    )


@pytest.mark.parametrize(
    ("put_ok", "archive_error", "expected"),
    [(False, None, 502), (True, RuntimeError("copy failed"), 503)],
)
def test_restore_version_fails_loudly_when_storage_write_fails(put_ok, archive_error, expected):
    version = {"id": "ga-senate-2026", "candidates": [{"name": "Alice"}]}
    patches = _restore_client_patches(version, put_ok=put_ok, archive_error=archive_error)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as fs_update:
        resp = _admin_test_client().post("/api/races/ga-senate-2026/versions/20260501T000000Z-published.json/restore")

    assert resp.status_code == expected
    fs_update.assert_not_called()


def test_asset_audit_bounds_concurrent_probes(monkeypatch):
    from routers.races_admin import records

    race = {"candidates": [{"name": "A", "summary_sources": [{"url": f"https://e{i}.example/x"} for i in range(12)]}]}
    active = 0
    peak = 0

    async def fake_probe(client, kind, url):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {"kind": kind, "url": url, "reachable": True}

    monkeypatch.setattr(records, "_ASSET_PROBE_CONCURRENCY", 3)
    monkeypatch.setattr(records, "_probe_asset", fake_probe)
    with (
        patch("firestore_helpers._get_fs", return_value=_build_empty_firestore_mock()),
        patch("gcs_helpers._gcs_get_race_json", return_value=race),
    ):
        resp = _admin_test_client().post("/api/races/asset-audit", json={"race_ids": ["ga-senate-2026"]})

    assert resp.status_code == 200
    assert resp.json()["results"][0]["asset_count"] == 12
    assert peak == 3


def test_asset_audit_hides_probe_exception_text_in_response_and_persisted_result(caplog):
    sentinel = "SENTINEL-probe-secret-9f2c"
    race = {"candidates": [{"name": "A", "image_url": "https://example.com/photo.jpg"}]}
    db = MagicMock()
    race_ref = db.collection.return_value.document.return_value

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("gcs_helpers._gcs_get_race_json", return_value=race),
        patch("routers.races_admin.records._host_resolves_public", AsyncMock(return_value=True)),
        patch("httpx.AsyncClient.head", AsyncMock(side_effect=httpx.ConnectError(sentinel))),
        caplog.at_level(logging.ERROR, logger="races_api"),
    ):
        resp = _admin_test_client().post("/api/races/asset-audit", json={"race_ids": ["ga-senate-2026"], "persist": True})

    assert resp.status_code == 200
    assert sentinel not in resp.text
    result = resp.json()["results"][0]
    assert result["broken_count"] == 1
    probe = result["assets"][0]
    assert probe["status"] == "error"
    assert probe["reachable"] is False
    assert probe["error"] == "Asset probe failed"
    persisted = race_ref.set.call_args.args[0]
    assert sentinel not in json.dumps(persisted, default=str)
    assert persisted["asset_audit"]["assets"][0]["error"] == "Asset probe failed"
    assert sentinel in caplog.text


def test_run_race_cloud_run_dispatch_failure_hides_exception_text(caplog):
    sentinel = "SENTINEL-dispatch-secret-41ab"
    db = MagicMock()
    queue_ref = db.collection.return_value.document.return_value

    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch("routers.races_admin.records.assert_race_admitted"),
        patch("firestore_helpers._claim_race_for_run", return_value=None),
        patch("routers.races_admin.records.dispatch_pipeline_job", side_effect=RuntimeError(sentinel)),
        patch("firestore_helpers._fs_update_race") as fs_update,
        caplog.at_level(logging.ERROR, logger="races_api"),
    ):
        resp = _admin_test_client().post("/api/races/ga-senate-2026/run", json={"runner": "cloud_run"})

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Cloud Run Job dispatch failed"
    assert sentinel not in resp.text
    queue_update = queue_ref.update.call_args.args[0]
    assert queue_update["status"] == "failed"
    assert queue_update["dispatch_status"] == "failed"
    assert queue_update["error"] == "Cloud Run Job dispatch failed"
    assert "ttl_at" in queue_update
    assert sentinel not in json.dumps(queue_update, default=str)
    fs_update.assert_called_once_with(
        "ga-senate-2026", {"status": "failed", "current_run_id": None, "last_run_status": "failed"}
    )
    assert sentinel in caplog.text


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"model": "not-a/catalogued-model"}, "model_catalog"),
        ({"goal": "be brief"}, "review=true"),
    ],
)
def test_generate_chamber_forecasts_rejects_invalid_requests(payload, fragment):
    resp = _admin_test_client().post("/api/races/chamber_forecasts/generate", json=payload)
    assert resp.status_code == 422
    assert fragment in json.dumps(resp.json())


def test_generate_chamber_forecasts_reads_summaries_fresh(monkeypatch):
    import main as app_module

    service = MagicMock()
    service.get_race_summaries_fresh.return_value = "not-a-list"
    monkeypatch.setattr(app_module.app.state, "publish_service", service)

    resp = _admin_test_client().post("/api/races/chamber_forecasts/generate", json={"panel": False})

    assert resp.status_code == 500
    service.get_race_summaries_fresh.assert_called_once()
    service.get_race_summaries.assert_not_called()


def test_publish_chamber_forecasts_rejects_non_numeric_seats():
    draft = {
        "schema_version": "chamber_forecasts.v2",
        "chambers": {"house": {"projected_seats": {"Democratic": "218", "Republican": 217}}},
    }
    with patch("gcs_helpers.load_chamber_forecasts", return_value=draft):
        resp = _admin_test_client().post("/api/races/chamber_forecasts/publish")
    assert resp.status_code == 400
    assert "projected_seats" in resp.json()["detail"]


def test_skip_auth_is_ignored_in_production(monkeypatch):
    import auth
    from fastapi import HTTPException

    monkeypatch.setenv("SKIP_AUTH", "true")
    monkeypatch.setenv("K_SERVICE", "races-api-dev")
    monkeypatch.delenv("ADMIN_API_KEY", raising=False)
    monkeypatch.setenv("AUTH0_DOMAIN", "example.auth0.com")
    monkeypatch.setenv("AUTH0_AUDIENCE", "https://api.example.test")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(auth.verify_token(None, x_admin_key=""))
    assert exc_info.value.status_code == 401

    monkeypatch.delenv("K_SERVICE")
    assert asyncio.run(auth.verify_token(None, x_admin_key="")) == {}


def test_unknown_kid_refresh_is_throttled_and_negatively_cached(monkeypatch):
    import auth

    monkeypatch.setenv("AUTH0_DOMAIN", "example.auth0.com")
    monkeypatch.setenv("AUTH0_AUDIENCE", "https://api.example.test")
    monkeypatch.setattr(auth, "_jwks_cache", {})
    monkeypatch.setattr(auth, "_jwks_last_forced_refresh", {})
    monkeypatch.setattr(auth, "_unknown_kids", {})
    fetches = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            fetches.append(url)
            response = MagicMock()
            response.json.return_value = {"keys": [{"kid": "real-key"}]}
            return response

    monkeypatch.setattr(auth.httpx, "AsyncClient", FakeClient)

    async def attempt(kid):
        with patch("auth.jwt.get_unverified_header", return_value={"kid": kid}):
            try:
                await auth._decode_jwt("token")
            except Exception:
                pass

    async def run():
        # Warm fetch + one forced refresh for the first unknown kid.
        await attempt("forged-1")
        assert len(fetches) == 2
        # Same kid again: negatively cached, no fetch.
        await attempt("forged-1")
        # A different random kid inside the throttle window: no fetch either.
        for index in range(20):
            await attempt(f"forged-{index + 2}")
        assert len(fetches) == 2

    asyncio.run(run())
    # The throttled kids were never confirmed missing by a real refetch, so a
    # genuinely rotated key is not locked out once the window passes.
    assert ("example.auth0.com", "forged-2") not in auth._unknown_kids


def test_health_reports_app_version():
    resp = _admin_test_client().get("/health")
    assert resp.status_code == 200
    assert "version" in resp.json()


def test_checkout_rejects_localhost_origin_in_production(monkeypatch):
    from fastapi import HTTPException
    from routers import payments

    request = MagicMock()
    request.headers = {"origin": "http://localhost:5173"}
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    assert payments._checkout_origin(request) == "http://localhost:5173"

    monkeypatch.setenv("K_SERVICE", "races-api-dev")
    with pytest.raises(HTTPException) as exc_info:
        payments._checkout_origin(request)
    assert exc_info.value.status_code == 403
    request.headers = {"origin": "https://smarter.vote"}
    assert payments._checkout_origin(request) == "https://smarter.vote"


def test_analytics_events_carry_ttl_and_tasks_are_retained():
    import analytics_middleware
    import analytics_store

    store = analytics_store.AnalyticsStore.__new__(analytics_store.AnalyticsStore)
    collection = MagicMock()
    collection.add = AsyncMock()
    store._client = MagicMock()
    store._client.collection.return_value = collection
    ts = "2026-10-01T00:00:00+00:00"

    asyncio.run(store._log_firestore(ts, "/races/x", "x", 200, 5, None, None))

    doc = collection.add.await_args.args[0]
    assert doc["expires_at"] == datetime(2026, 12, 30, tzinfo=timezone.utc)
    assert analytics_store.ANALYTICS_EVENT_RETENTION >= timedelta(hours=720)
    assert isinstance(analytics_middleware._background_tasks, set)


def test_race_summary_schema_keeps_forecast_panel_fields():
    import schemas

    summary = schemas.RaceForecastSummary.model_validate(
        {"method": "panel_median_v1", "panel": [{"model": "a/model"}], "panel_spread": 0.12}
    )
    dumped = summary.model_dump()
    assert dumped["method"] == "panel_median_v1"
    assert dumped["panel"] == [{"model": "a/model"}]
    assert dumped["panel_spread"] == 0.12


# ---------------------------------------------------------------------------
# Cloud Scheduler OIDC auth (GET /api/queue only)
# ---------------------------------------------------------------------------

_SCHED_EMAIL = "queue-backlog-sched-dev@proj.iam.gserviceaccount.com"
_SCHED_AUD = "https://races-api-dev-123.us-central1.run.app"


def _google_looking_token(**claims) -> str:
    import jwt

    payload = {"iss": "https://accounts.google.com", "aud": _SCHED_AUD, "email": _SCHED_EMAIL}
    payload.update(claims)
    return jwt.encode(payload, "not-a-real-google-key-not-a-real-google-key", algorithm="HS256")


@pytest.fixture
def scheduler_client(monkeypatch):
    """TestClient with real auth: scheduler OIDC configured, Auth0 configured but unreachable."""
    monkeypatch.delenv("SKIP_AUTH", raising=False)
    monkeypatch.setenv("ADMIN_API_KEY", "test-key")
    monkeypatch.setenv("AUTH0_DOMAIN", "example.auth0.com")
    monkeypatch.setenv("AUTH0_AUDIENCE", "https://api.example")
    monkeypatch.setenv("SCHEDULER_INVOKER_EMAIL", _SCHED_EMAIL)
    monkeypatch.setenv("SCHEDULER_OIDC_AUDIENCE", _SCHED_AUD)

    import auth

    with (
        patch("firestore_helpers._get_fs", side_effect=_make_mock_fs),
        patch("gcs_helpers._get_gcs_admin", return_value=None),
        patch("gcs_helpers._GCS_BUCKET", ""),
        # Auth0 JWKS has no matching key: any non-scheduler bearer token is rejected.
        patch.object(auth, "_get_jwks", AsyncMock(return_value={"keys": []})),
    ):
        import main as app_module
        from fastapi.testclient import TestClient

        firestore_helpers._fs_db = None
        # Other test modules may leave a verify_token override installed on the
        # shared app; these tests need the real dependency.
        saved_overrides = dict(app_module.app.dependency_overrides)
        app_module.app.dependency_overrides.clear()
        try:
            yield TestClient(app_module.app)
        finally:
            app_module.app.dependency_overrides.update(saved_overrides)


def _valid_claims(**overrides):
    claims = {"iss": "https://accounts.google.com", "aud": _SCHED_AUD, "email": _SCHED_EMAIL, "email_verified": True}
    claims.update(overrides)
    return claims


def test_scheduler_oidc_token_accepted_on_get_queue(scheduler_client):
    import auth

    token = _google_looking_token()
    with patch.object(auth, "_verify_google_id_token", return_value=_valid_claims()) as verify:
        resp = scheduler_client.get("/api/queue?active_only=true", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    verify.assert_called_once_with(token, _SCHED_AUD)


@pytest.mark.parametrize(
    "claims",
    [
        _valid_claims(email="attacker@proj.iam.gserviceaccount.com"),
        _valid_claims(email_verified=False),
        _valid_claims(email_verified="true"),
        _valid_claims(iss="https://evil.example"),
        {k: v for k, v in _valid_claims().items() if k != "email"},
    ],
)
def test_scheduler_oidc_token_rejected_on_claim_mismatch(scheduler_client, claims):
    import auth

    token = _google_looking_token()
    with patch.object(auth, "_verify_google_id_token", return_value=claims):
        resp = scheduler_client.get("/api/queue", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_scheduler_oidc_token_rejected_when_signature_invalid(scheduler_client):
    import auth

    token = _google_looking_token()
    with patch.object(auth, "_verify_google_id_token", side_effect=ValueError("Token used too late / bad signature")):
        resp = scheduler_client.get("/api/queue", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_scheduler_oidc_token_not_accepted_on_other_admin_routes(scheduler_client):
    import auth

    token = _google_looking_token()
    headers = {"Authorization": f"Bearer {token}"}
    with patch.object(auth, "_verify_google_id_token", return_value=_valid_claims()) as verify:
        assert scheduler_client.get("/steps", headers=headers).status_code == 401
        assert scheduler_client.post("/api/queue/reconcile", headers=headers).status_code == 401
        assert scheduler_client.delete("/api/queue/finished", headers=headers).status_code == 401
    verify.assert_not_called()


def test_scheduler_oidc_disabled_without_configuration(scheduler_client, monkeypatch):
    import auth

    monkeypatch.delenv("SCHEDULER_INVOKER_EMAIL")
    token = _google_looking_token()
    with patch.object(auth, "_verify_google_id_token", return_value=_valid_claims()) as verify:
        resp = scheduler_client.get("/api/queue", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    verify.assert_not_called()


def test_get_queue_still_accepts_admin_key_and_rejects_anonymous(scheduler_client):
    assert scheduler_client.get("/api/queue", headers={"X-Admin-Key": "test-key"}).status_code == 200
    assert scheduler_client.get("/api/queue").status_code == 401


def test_verify_google_id_token_uses_verify_oauth2_token_with_audience():
    import auth

    with patch("google.oauth2.id_token.verify_oauth2_token", return_value={"email": _SCHED_EMAIL}) as verify:
        assert auth._verify_google_id_token("tok", _SCHED_AUD) == {"email": _SCHED_EMAIL}
    args, kwargs = verify.call_args
    assert args[0] == "tok"
    assert kwargs["audience"] == _SCHED_AUD


def test_google_certs_request_caches_successful_get(monkeypatch):
    import auth

    auth._google_certs_cache.clear()
    inner = MagicMock(return_value=MagicMock(status=200))
    req = auth._CachingGoogleRequest()
    req._inner = inner
    first = req("https://www.googleapis.com/oauth2/v1/certs")
    second = req("https://www.googleapis.com/oauth2/v1/certs")
    assert first is second
    assert inner.call_count == 1
    auth._google_certs_cache.clear()
