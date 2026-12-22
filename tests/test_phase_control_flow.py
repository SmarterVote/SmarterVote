"""Phases must not swallow control-flow exceptions (handoff, cancellation, budget)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from pipeline_client.agent.errors import is_control_flow_exception
from pipeline_client.agent.phases.context import PhaseContext
from pipeline_client.agent.phases.forecast import run_forecast_phase
from pipeline_client.agent.phases.polling import run_polling_phase
from pipeline_client.agent.phases.voter_resources import run_voter_resources_phase
from pipeline_client.backend.handlers.agent import AgentCancelled, HandoffTriggered


def _ctx(race_json):
    return PhaseContext(
        race_json=race_json,
        race_id=race_json["id"],
        model="writer",
        small_model="small",
        on_log=None,
        log=lambda *_a, **_kw: None,
        max_iterations=4,
        step_enabled=lambda _s: True,
        track=lambda *_a, **_kw: None,
        is_update=True,
        candidate_names=["A"],
        selected_name_set={"A"},
    )


def _race():
    return {"id": "x-house-01-2026", "candidates": [{"name": "A", "party": "Independent"}], "polling": []}


@pytest.mark.parametrize("phase", [run_polling_phase, run_forecast_phase, run_voter_resources_phase])
@pytest.mark.parametrize(
    "exc",
    [AgentCancelled("stop"), HandoffTriggered("c1", ["polling"])],
)
@pytest.mark.asyncio
async def test_phases_reraise_control_flow(phase, exc):
    async def fake(*_a, **_kw):
        raise exc

    with (
        patch("pipeline_client.agent.phases._agent_loop", new=fake),
        patch("pipeline_client.agent.phases.fetch_kalshi_market_signals", new=AsyncMock(return_value=[])),
    ):
        with pytest.raises(type(exc)):
            await phase(_ctx(_race()))


@pytest.mark.asyncio
async def test_phases_still_absorb_ordinary_errors():
    async def fake(*_a, **_kw):
        raise ValueError("provider hiccup")

    race = _race()
    with patch("pipeline_client.agent.phases._agent_loop", new=fake):
        await run_polling_phase(_ctx(race))
    assert any(f["step"] == "polling" for f in race["pipeline_state"]["step_failures"])


def test_control_flow_detection_includes_subclasses():
    from pipeline_client.agent.cost import TokenBudgetExceeded

    assert is_control_flow_exception(TokenBudgetExceeded("x"))
    assert not is_control_flow_exception(ValueError("x"))


@pytest.mark.asyncio
async def test_iteration_failures_are_recorded_as_step_failures():
    from pipeline_client.agent.phases.iteration import _run_iteration_pass

    race = {
        "id": "x-house-01-2026",
        "candidates": [{"name": "A", "issues": {}}],
        "pipeline_state": {"completed_units": []},
    }
    calls = {"n": 0}

    async def fake(*_a, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("candidate pass blew up")
        return {}

    reviews = [{"model": "claude", "flags": [{"field": "candidates[0].summary"}, {"field": "description"}]}]
    with patch("pipeline_client.agent.phases._agent_loop", new=fake):
        improved = await _run_iteration_pass("x-house-01-2026", race, reviews, model="writer")

    assert improved is not None
    for target in (race, improved):
        failures = target["pipeline_state"]["step_failures"]
        assert any(f["step"] == "iteration" and "candidate pass blew up" in f["detail"] for f in failures)


def _iteration_race(*names):
    return {
        "id": "x-house-01-2026",
        "candidates": [{"name": name, "issues": {}} for name in names],
        "pipeline_state": {"completed_units": []},
    }


@pytest.mark.asyncio
async def test_iteration_pass_where_every_call_failed_changes_nothing():
    """Returning a profile here would buy a second round of reviews for unchanged data."""
    from pipeline_client.agent.phases.iteration import _run_iteration_pass

    race = _iteration_race("A")
    reviews = [{"flags": [{"field": "candidates[0].summary"}, {"field": "description"}]}]
    with patch("pipeline_client.agent.phases._agent_loop", new_callable=AsyncMock, side_effect=RuntimeError("down")):
        assert await _run_iteration_pass("x-house-01-2026", race, reviews, model="writer") is None


@pytest.mark.asyncio
async def test_iteration_marks_only_successful_units_complete():
    from pipeline_client.agent.phases.iteration import _run_iteration_pass

    async def fake(*_a, **kw):
        if kw["phase_name"] == "iterate-A":
            raise RuntimeError("down")
        return {}

    reviews = [{"flags": [{"field": "candidates[0].summary"}, {"field": "candidates[1].summary"}]}]
    with patch("pipeline_client.agent.phases._agent_loop", new=fake):
        improved = await _run_iteration_pass("x-house-01-2026", _iteration_race("A", "B"), reviews, model="writer")

    assert improved["pipeline_state"]["completed_units"] == ["iteration:1:B"]


@pytest.mark.asyncio
async def test_iteration_calls_the_model_only_for_what_was_flagged():
    from pipeline_client.agent.phases.iteration import _run_iteration_pass

    async def phases_run(flags, stale=False):
        with patch("pipeline_client.agent.phases._agent_loop", new_callable=AsyncMock, return_value={}) as loop:
            reviews = [{"summary": "Looks good.", "flags": flags, "stale": stale}]
            await _run_iteration_pass("x-house-01-2026", _iteration_race("A One", "B Two"), reviews, model="writer")
        return [call.kwargs["phase_name"] for call in loop.call_args_list]

    assert await phases_run([{"field": "candidates[1].summary"}]) == ["iterate-B Two"]
    assert await phases_run([{"field": "description"}]) == ["iterate-meta"]
    assert await phases_run([{"field": "description", "concern": "Omits A One."}]) == ["iterate-A One", "iterate-meta"]
    assert await phases_run([{"field": "candidates[0].summary"}, {"field": "description"}], stale=True) == []


@pytest.mark.asyncio
async def test_iteration_reraises_handoff():
    from pipeline_client.agent.phases.iteration import _run_iteration_pass

    race = {"id": "x", "candidates": [{"name": "A"}], "pipeline_state": {"completed_units": []}}

    async def fake(*_a, **_kw):
        raise HandoffTriggered("c1", ["iteration"])

    with patch("pipeline_client.agent.phases._agent_loop", new=fake):
        with pytest.raises(HandoffTriggered):
            await _run_iteration_pass("x", race, [{"flags": [{"field": "candidates[0].summary"}]}], model="writer")
