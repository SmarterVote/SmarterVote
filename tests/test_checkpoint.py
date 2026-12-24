"""Tests for hand-off, cancellation and deadlines in AgentHandler."""

import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pipeline_client.backend.handlers.agent import HandoffTriggered


@pytest.fixture(autouse=True)
def fast_handler_side_effects(monkeypatch, tmp_path):
    """Keep AgentHandler unit tests focused on handoff behavior."""
    monkeypatch.delenv("FIRESTORE_PROJECT", raising=False)
    monkeypatch.setenv("PIPELINE_METRICS_DB_PATH", str(tmp_path / "pipeline_metrics.db"))
    with (
        patch(
            "pipeline_client.backend.handlers.agent.AgentHandler._load_existing_from_gcs",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch("pipeline_client.backend.handlers.agent.AgentHandler._get_storage_client", return_value=None),
        patch("pipeline_client.backend.pipeline_metrics.get_pipeline_metrics_store") as metrics_store,
    ):
        metrics_store.return_value.record_run = AsyncMock()
        yield


# ---------------------------------------------------------------------------
# run_agent mock factory
# ---------------------------------------------------------------------------


def _make_run_agent_calling_tracker(step: str, *, complete: bool = True, race_json: dict | None = None):
    """
    Returns an async mock of run_agent that calls step_tracker callbacks for
    the given step, simulating what the real agent does at runtime.
    """

    async def _fake_run_agent(race_id, *, step_tracker=None, enabled_steps=None, **_kw):
        if step_tracker:
            step_tracker["start"](step)
            if complete:
                kwargs = {"duration_ms": 100}
                if race_json is not None:
                    kwargs["race_json"] = race_json
                step_tracker["complete"](step, **kwargs)
        return {"id": race_id, "candidates": []}

    return _fake_run_agent


def _make_run_agent_calling_progress(step: str):
    async def _fake_run_agent(race_id, *, step_tracker=None, enabled_steps=None, **_kw):
        if step_tracker:
            step_tracker["start"](step)
            step_tracker["progress"](step, pct=25, message="Working")
        return {"id": race_id, "candidates": []}

    return _fake_run_agent


def _make_run_agent_calling_log_after_start(step: str):
    async def _fake_run_agent(race_id, *, on_log=None, step_tracker=None, **_kw):
        if step_tracker:
            step_tracker["start"](step)
        if on_log:
            on_log("info", "deep loop log")
        return {"id": race_id, "candidates": []}

    return _fake_run_agent


@pytest.mark.asyncio
async def test_continuation_uses_checkpoint_payload_instead_of_gcs():
    """Continuation runs must resume from the checkpoint loaded by the Cloud Function."""
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    checkpoint = {"id": "az-01-senate-2026", "candidates": [{"name": "Alice"}]}

    async def _fake_run_agent(_race_id, *, existing_data=None, **_kw):
        assert existing_data == checkpoint
        return {"id": "az-01-senate-2026", "candidates": [{"name": "Alice"}]}

    with (
        patch("pipeline_client.agent.agent.run_agent", side_effect=_fake_run_agent),
        patch.object(handler, "_load_existing_from_gcs", new_callable=AsyncMock) as mock_load_existing,
        patch.object(handler, "_save_draft", new_callable=AsyncMock, return_value=Path("drafts/az-01-senate-2026.json")),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
    ):
        result = await handler.handle(
            {"race_id": "az-01-senate-2026", "existing_data": checkpoint},
            {
                "run_id": "run-continuation",
                "enabled_steps": ["issues"],
                "force_fresh": True,
                "baseline_source": "published",
                "is_continuation": True,
            },
        )

    assert result["status"] == "draft"
    mock_load_existing.assert_not_called()


# ---------------------------------------------------------------------------
# Handoff triggered after step completes when deadline has passed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handoff_raised_when_deadline_exceeded():
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    past_deadline = time.time() - 10.0  # definitely in the past

    options = {
        "run_id": "run-handoff-test",
        "deadline_at": past_deadline,
        "enabled_steps": ["discovery", "issues"],
    }
    payload = {"race_id": "az-01-senate-2026"}

    mock_db = MagicMock()
    mock_db.collection.return_value.document.return_value.set = MagicMock()

    with (
        patch(
            "pipeline_client.agent.agent.run_agent",
            side_effect=_make_run_agent_calling_tracker("discovery"),
        ),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        # FirestoreLogger is imported inside handle() from firestore_logger module
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
        patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
    ):
        with pytest.raises(HandoffTriggered) as exc_info:
            await handler.handle(payload, options)

    exc = exc_info.value
    # "issues" was not yet completed, so it should be in remaining_steps
    assert "issues" in exc.remaining_steps


@pytest.mark.asyncio
async def test_run_budget_exhaustion_forces_checkpoint_handoff_before_deadline():
    """Deep budget exhaustion should use the existing continuation path immediately."""
    from pipeline_client.agent.run_budget import RunBudgetExceeded
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    future_deadline = time.time() + 300.0
    options = {
        "run_id": "run-budget-handoff-test",
        "deadline_at": future_deadline,
        "enabled_steps": ["discovery", "issues"],
    }
    payload = {
        "race_id": "az-01-senate-2026",
        "existing_data": {"id": "az-01-senate-2026", "candidates": [{"name": "Alice"}]},
    }
    mock_db = MagicMock()
    mock_db.collection.return_value.document.return_value.set = MagicMock()

    async def _fake_run_agent(_race_id, *, step_tracker=None, run_budget=None, **_kw):
        assert run_budget.deadline_at == future_deadline
        step_tracker["start"]("discovery")
        raise RunBudgetExceeded("not enough time for another provider call")

    with (
        patch("pipeline_client.agent.agent.run_agent", side_effect=_fake_run_agent),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
        patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
    ):
        with pytest.raises(HandoffTriggered) as exc_info:
            await handler.handle(payload, options)

    assert exc_info.value.remaining_steps == ["discovery", "issues"]


@pytest.mark.asyncio
@pytest.mark.parametrize("run_agent", [_make_run_agent_calling_progress, _make_run_agent_calling_log_after_start])
async def test_handoff_raised_inside_a_long_step_when_deadline_exceeded(run_agent):
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    baseline = {"id": "az-01-senate-2026", "candidates": [{"name": "Alice"}]}
    with (
        patch("pipeline_client.agent.agent.run_agent", side_effect=run_agent("discovery")),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger") as mock_fs_logger_cls,
    ):
        with pytest.raises(HandoffTriggered) as exc_info:
            await handler.handle(
                {"race_id": "az-01-senate-2026", "existing_data": baseline},
                {"run_id": "run-1", "deadline_at": time.time() - 10.0, "enabled_steps": ["discovery", "issues"]},
            )

    assert exc_info.value.options["enabled_steps"] == ["discovery", "issues"]
    assert exc_info.value.options["verified_baseline_candidate_names"] == ["alice"]
    assert exc_info.value.checkpoint_data == baseline
    mock_fs_logger_cls.return_value.mark_handoff.assert_called_once()


@pytest.mark.asyncio
async def test_handoff_carries_the_next_pass_options_checkpoint_and_spend():
    from pipeline_client.agent.cost import _cost_ctx
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    latest = {"id": "az-01-senate-2026", "candidates": [{"name": "Alice"}]}
    options = {
        "run_id": "run-1",
        "force_fresh": True,
        "goal": "keep me",
        "deadline_at": time.time() - 10.0,
        "enabled_steps": ["discovery", "issues"],
        "prior_agent_metrics": {"duration_s": 100.0},
    }
    track = _make_run_agent_calling_tracker("discovery", race_json=latest)

    async def spend_then_track(race_id, **kwargs):
        _cost_ctx.set({"prompt_tokens": 7, "provider_cost_usd": 0.01, "unit_budget": {"issues:alice": {"tokens": 5}}})
        return await track(race_id, **kwargs)

    with (
        patch("pipeline_client.agent.agent.run_agent", side_effect=spend_then_track),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
    ):
        with pytest.raises(HandoffTriggered) as exc_info:
            await handler.handle({"race_id": "az-01-senate-2026"}, options)

    handoff = exc_info.value
    assert handoff.remaining_steps == ["issues"]
    assert handoff.checkpoint_data == latest
    metrics = handoff.options.pop("prior_agent_metrics")
    assert metrics["prompt_tokens"] == 7 and metrics["unit_budget"] == {"issues:alice": {"tokens": 5}}
    assert metrics["duration_s"] >= 100.0
    assert handoff.options == {
        "run_id": "run-1",
        "goal": "keep me",
        "force_fresh": False,
        "is_continuation": True,
        "enabled_steps": ["issues"],
        "all_enabled_steps": ["discovery", "issues"],
        "completed_steps": ["discovery"],
        "verified_baseline_candidate_names": [],
    }


@pytest.mark.asyncio
async def test_cancelled_queue_item_does_not_handoff_after_deadline():
    """A run cancelled just before deadline handoff must not create a continuation."""
    from pipeline_client.backend.handlers.agent import AgentCancelled, AgentHandler

    handler = AgentHandler()
    past_deadline = time.time() - 10.0
    options = {
        "run_id": "run-cancel-before-handoff",
        "queue_item_id": "queue-cancel-before-handoff",
        "deadline_at": past_deadline,
        "enabled_steps": ["discovery", "issues"],
    }
    payload = {"race_id": "az-01-senate-2026"}

    queue_doc = MagicMock()
    queue_doc.exists = True
    queue_doc.to_dict.return_value = {"status": "cancelled"}
    queue_doc_ref = MagicMock()
    queue_doc_ref.get.return_value = queue_doc
    queue_collection = MagicMock()
    queue_collection.document.return_value = queue_doc_ref
    mock_db = MagicMock()
    mock_db.collection.return_value = queue_collection

    with (
        patch("pipeline_client.agent.agent.run_agent", side_effect=_make_run_agent_calling_tracker("discovery")),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger") as mock_fs_logger_cls,
        patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
    ):
        with pytest.raises(AgentCancelled):
            await handler.handle(payload, options)

    queue_doc_ref.set.assert_not_called()
    mock_fs_logger_cls.return_value.mark_handoff.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("callback", ["complete", "progress"])
async def test_cancellation_found_during_handoff_stops_the_agent(callback):
    """The forced check inside the handoff must reach the agent, not be logged as a tracking error."""
    from pipeline_client.backend.handlers.agent import AgentCancelled, AgentHandler

    handler = AgentHandler()
    options = {
        "run_id": "run-cancel-mid-handoff",
        "queue_item_id": "queue-cancel-mid-handoff",
        "deadline_at": time.time() - 10.0,
        "enabled_steps": ["discovery", "issues"],
    }
    queue_status = {"value": "running"}
    queue_doc = MagicMock(exists=True)
    queue_doc.to_dict.side_effect = lambda: {"status": queue_status["value"]}
    mock_db = MagicMock()
    mock_db.collection.return_value.document.return_value.get.return_value = queue_doc
    continued = []

    async def fake_run_agent(race_id, *, step_tracker, **_kw):
        step_tracker["start"]("discovery")
        queue_status["value"] = "cancelled"
        step_tracker[callback]("discovery")
        continued.append(callback)
        return {"id": race_id, "candidates": []}

    with (
        patch("pipeline_client.agent.agent.run_agent", side_effect=fake_run_agent),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger"),
        patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
    ):
        with pytest.raises(AgentCancelled):
            await handler.handle({"race_id": "az-01-senate-2026"}, options)

    assert continued == []


@pytest.mark.asyncio
async def test_no_handoff_when_last_step_completes():
    """No HandoffTriggered when the last enabled step completes past deadline."""
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    past_deadline = time.time() - 10.0

    # Only one step — after it completes, _remaining is empty, so no handoff
    options = {
        "run_id": "run-no-handoff",
        "deadline_at": past_deadline,
        "enabled_steps": ["discovery"],
    }
    payload = {"race_id": "az-01-senate-2026"}

    mock_db = MagicMock()

    with (
        patch(
            "pipeline_client.agent.agent.run_agent",
            side_effect=_make_run_agent_calling_tracker("discovery"),
        ),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
        patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
    ):
        # Should NOT raise HandoffTriggered
        result = await handler.handle(payload, options)

    assert result["status"] == "draft"


@pytest.mark.asyncio
async def test_no_handoff_when_deadline_in_future():
    """No HandoffTriggered when steps remain but deadline has not passed."""
    from pipeline_client.backend.handlers.agent import AgentHandler

    handler = AgentHandler()
    future_deadline = time.time() + 9999.0  # far future

    options = {
        "run_id": "run-future-deadline",
        "deadline_at": future_deadline,
        "enabled_steps": ["discovery", "issues"],
    }
    payload = {"race_id": "az-01-senate-2026"}

    mock_db = MagicMock()

    with (
        patch(
            "pipeline_client.agent.agent.run_agent",
            side_effect=_make_run_agent_calling_tracker("discovery"),
        ),
        patch.object(handler, "_save_draft", new_callable=AsyncMock),
        patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
        patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
    ):
        result = await handler.handle(payload, options)

    assert result["status"] == "draft"


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_lease", [False, True])
async def test_deleted_queue_item_or_lost_lease_cancels_run(lost_lease):
    """A force-removed queue doc (or a lost worker lease) must stop the agent at the next step."""
    from pipeline_client.backend import leases
    from pipeline_client.backend.handlers.agent import AgentCancelled, AgentHandler

    handler = AgentHandler()
    queue_doc = MagicMock()
    queue_doc.exists = lost_lease  # deleted doc unless the lease flag is the trigger
    queue_doc.to_dict.return_value = {"status": "running"}
    mock_db = MagicMock()
    mock_db.collection.return_value.document.return_value.get.return_value = queue_doc
    if lost_lease:
        leases._lost_leases.add("queue-gone")

    try:
        with (
            patch("pipeline_client.agent.agent.run_agent", side_effect=_make_run_agent_calling_tracker("discovery")),
            patch.object(handler, "_save_draft", new_callable=AsyncMock) as save_draft,
            patch("pipeline_client.backend.firestore_logger.FirestoreLogger", MagicMock()),
            patch("pipeline_client.backend.firestore_logger._get_db", return_value=mock_db),
        ):
            with pytest.raises(AgentCancelled):
                await handler.handle(
                    {"race_id": "az-01-senate-2026"},
                    {"run_id": "run-gone", "queue_item_id": "queue-gone", "enabled_steps": ["discovery"]},
                )
    finally:
        leases._lost_leases.discard("queue-gone")
    save_draft.assert_not_called()
