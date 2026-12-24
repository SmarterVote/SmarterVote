import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from pipeline_client.backend.pipeline_metrics import PipelineMetricsStore


@pytest.fixture
def store(monkeypatch):
    monkeypatch.delenv("FIRESTORE_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    return PipelineMetricsStore()


@pytest.mark.asyncio
async def test_a_run_is_stored_under_its_id_with_defaults_for_what_it_did_not_report(store):
    document = MagicMock(set=AsyncMock())
    store._client = MagicMock()
    store._client.collection.return_value.document.return_value = document

    await store.record_run(
        "run-1", "ar-senate-2026", {"cost_usd": 0.0123, "cost_source": "provider"}, candidate_count=2, serper_calls=3
    )

    store._client.collection.return_value.document.assert_called_once_with("run-1")
    record = document.set.call_args.args[0]
    assert (record["run_id"], record["race_id"], record["status"]) == ("run-1", "ar-senate-2026", "completed")
    assert (record["cost_usd"], record["cost_source"], record["llm_cost_usd"]) == (0.0123, "provider", None)
    assert (record["candidate_count"], record["cheap_mode"]) == (2, True)
    assert (record["serper_calls"], record["search_calls"]) == (3, 3)


@pytest.mark.asyncio
async def test_metrics_never_fail_the_run(store, caplog):
    with caplog.at_level(logging.INFO, logger="pipeline"):
        await store.record_run("run-1", "ar-senate-2026", None)
    assert "Firestore is not configured" in caplog.text

    store._client = MagicMock()
    store._client.collection.side_effect = RuntimeError("outage")
    await store.record_run("run-1", "ar-senate-2026", None)
