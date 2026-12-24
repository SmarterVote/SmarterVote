"""The observable order of one agent run: steps, agent calls, review rounds, checkpoints and stops.

Everything is faked at the outermost seams (the agent loop and the single-reviewer call), so these tests hold
however ``run_agent`` is organised inside.
"""

import copy
import json
import re
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from pipeline_client.agent.agent import run_agent
from pipeline_client.agent.cost import _cost_ctx
from pipeline_client.agent.run_budget import RunBudgetExceeded
from pipeline_client.backend.handlers.agent import AgentCancelled, HandoffTriggered
from shared.models import CanonicalIssue
from shared.pipeline_config import REVIEW_PROVIDERS

RACE_ID = "xx-senate-2026"
ALL_STEPS = [
    "discovery",
    "images",
    "issues",
    "finance",
    "refinement",
    "polling",
    "forecast",
    "voter_resources",
    "review",
    "iteration",
]


def _race() -> dict:
    def source(name: str) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        return {"url": f"https://example.org/{name}", "type": "news", "title": name, "last_accessed": now}

    def stance(name: str, issue: str) -> dict:
        sources = [source(f"{name}/{issue}".replace(" ", "-").lower())]
        return {"issue": issue, "stance": "Supports a named program.", "confidence": "medium", "sources": sources}

    return {
        "id": RACE_ID,
        "election_date": "2026-11-03",
        "office": "U.S. Senate",
        "state": "Ohio",
        "contest_stage": "post_primary_general",
        "title": "Test race",
        "description": (
            "Voters will elect a senator in the November 2026 general election. The contest includes candidates from "
            "both major parties. Campaign debate has focused on public services and economic policy across the state."
        ),
        "candidates": [
            {
                "name": name,
                "party": party,
                "website": f"https://{name.split()[0].lower()}.example.org",
                "summary": f"{name} is a candidate.",
                "summary_sources": [source(name.split()[0].lower())],
                "issues": {issue.value: stance(name, issue.value) for issue in CanonicalIssue},
            }
            for name, party in (("Alice Adams", "Democratic"), ("Bob Brown", "Republican"))
        ],
        "polling": [],
        "updated_utc": "2026-01-01T00:00:00Z",
    }


def _flag(field: str, severity: str = "warning") -> dict:
    return {"field": field, "concern": f"Problem with {field}", "suggestion": "Fix it", "severity": severity}


class FakeRun:
    """Answers every model call and records what the run did, in order."""

    def __init__(self, review_rounds=()):
        self.events: list[str] = []
        self.tracked: list[tuple] = []
        self.logs: list[tuple[str, str]] = []
        self.review_calls: list[dict] = []
        self.review_rounds = list(review_rounds)
        self.raise_in: dict[str, BaseException] = {}
        self.on_track: dict[tuple[str, str], BaseException] = {}

    async def agent_loop(self, _system, user, **kwargs):
        phase = kwargs["phase_name"]
        self.events.append(f"loop:{phase}")
        if phase in self.raise_in:
            raise self.raise_in[phase]
        handlers = kwargs.get("extra_tool_handlers") or {}
        required = kwargs.get("required_final_tool_name")
        if required == "submit_forecast_estimate":
            handlers[required]({"party_probabilities": {"Democratic": 0.6, "Republican": 0.4}, "confidence": "low"})
        elif required == "set_forecast":
            handlers[required](
                {
                    "rating": "tilt_d",
                    "confidence": "low",
                    "rationale": "Democrats hold a narrow edge.",
                    "based_on_poll_count": 0,
                    "party_probabilities": {},
                    "source_urls": [],
                    "evidence_lineage": [],
                }
            )
        elif phase.startswith("issue-"):
            candidate = re.search(r"^Candidate: (.+)$", user, re.MULTILINE).group(1)
            issue = re.search(r"^Issue to (?:research|update): (.+)$", user, re.MULTILINE).group(1)
            sources = [{"url": f"https://example.org/new/{candidate}/{issue}".replace(" ", "-"), "type": "news"}]
            stance = {"candidate_name": candidate, "issue": issue, "stance": "Supports a named program."}
            handlers["set_issue_stance"]({**stance, "confidence": "medium", "sources": sources})
        elif phase.startswith("iterate-Alice"):
            handlers["set_candidate_summary"](
                {
                    "candidate_name": "Alice Adams",
                    "summary": f"Alice Adams, revised {self.events.count('loop:iterate-Alice Adams')}.",
                    "sources": [{"url": "https://example.org/alice", "type": "news", "title": "Bio"}],
                }
            )
        return {"_tool_trace": {"required_final_tool_succeeded": True}}

    async def review(self, _race_id, profile_json, **kwargs):
        seats = len(self.review_calls)
        self.events.append(f"review:{kwargs['provider']}")
        if "review" in self.raise_in:
            raise self.raise_in["review"]
        self.review_calls.append({"profile": json.loads(profile_json), **kwargs})
        flags = self.review_rounds[min(seats // len(REVIEW_PROVIDERS), len(self.review_rounds) - 1)]
        return {
            "model": kwargs["model_override"],
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "verdict": "flagged" if flags else "approved",
            "score": 80 if flags else 95,
            "summary": "Reviewed.",
            "flags": copy.deepcopy(flags),
        }

    def _track(self, action):
        def callback(step, **kwargs):
            self.events.append(f"{action}:{step}")
            self.tracked.append((action, step, copy.deepcopy(kwargs)))
            if (action, step) in self.on_track:
                raise self.on_track[(action, step)]

        return callback

    async def run(self, race, **options):
        async def no_links(*_args, **_kwargs):
            return None

        async def no_hints(*_args, **_kwargs):
            return "", []

        async def no_markets(*_args, **_kwargs):
            return []

        with (
            patch.dict("os.environ", {"OPENROUTER_API_KEY": "test"}),
            patch("pipeline_client.agent.phases._agent_loop", self.agent_loop),
            patch("pipeline_client.agent.phases._candidate_source_hints", no_hints),
            patch("pipeline_client.agent.phases.fetch_kalshi_market_signals", no_markets),
            patch("pipeline_client.agent.review.run_single_review", self.review),
            patch("pipeline_client.agent.review.check_profile_links", no_links),
        ):
            return await run_agent(
                RACE_ID,
                existing_data=race,
                step_tracker={action: self._track(action) for action in ("start", "complete", "skip", "progress")},
                on_log=lambda level, message: self.logs.append((level, message)),
                **options,
            )

    def steps(self) -> list[str]:
        """The start, complete and skip events, in order."""
        return [event for event in self.events if event.startswith(("start:", "complete:", "skip:"))]


@pytest.fixture(autouse=True)
def clean_cost_context():
    token = _cost_ctx.set(None)
    yield
    _cost_ctx.reset(token)


SEATS = [f"review:{provider}" for provider in REVIEW_PROVIDERS]


@pytest.mark.asyncio
async def test_full_update_runs_steps_in_order_and_reviews_last():
    run = FakeRun(review_rounds=[[_flag("candidates[0].summary")], []])

    result = await run.run(_race(), enabled_steps=ALL_STEPS)

    assert [event for event in run.steps() if event != "skip:results"] == [
        event for step in ALL_STEPS for event in (f"start:{step}", f"complete:{step}")
    ]
    review_at = run.events.index("start:review")
    assert [event for event in run.events[review_at:] if not event.startswith("progress:")] == [
        "start:review",
        *SEATS,
        "complete:review",
        "start:iteration",
        "loop:iterate-Alice Adams",
        *SEATS,
        "complete:iteration",
    ]
    assert result["validation_grade"]["passed"] is True
    assert result["pipeline_state"]["complete"] is True
    assert result["pipeline_state"]["remaining_steps"] == []


@pytest.mark.asyncio
async def test_iteration_result_and_its_reviews_are_what_is_saved():
    run = FakeRun(review_rounds=[[_flag("candidates[0].summary")], []])

    result = await run.run(_race(), enabled_steps=["review", "iteration"])

    first, second = run.review_calls[0], run.review_calls[len(REVIEW_PROVIDERS)]
    assert first["profile"]["candidates"][0]["summary"] == "Alice Adams is a candidate."
    assert first["change_manifest"].startswith("Initial review.")
    assert second["profile"]["candidates"][0]["summary"] == "Alice Adams, revised 1."
    assert "- candidates[0].summary" in second["change_manifest"]
    assert result["candidates"][0]["summary"] == "Alice Adams, revised 1."
    model_reviews = [review for review in result["reviews"] if review["model"] in result["generator"]]
    assert [(review["verdict"], review["score"]) for review in model_reviews] == [("approved", 95)] * len(REVIEW_PROVIDERS)
    assert all(review["roster_fingerprint"] for review in result["reviews"])
    assert result["pipeline_state"]["unresolved_review_flags"] == []
    assert result["agent_metrics"]["review"]["packet_revisions"] == 2


@pytest.mark.asyncio
async def test_iteration_is_skipped_when_reviewers_raise_nothing():
    run = FakeRun(review_rounds=[[]])

    result = await run.run(_race(), enabled_steps=["review", "iteration"])

    assert run.steps()[-4:] == ["start:review", "complete:review", "start:iteration", "skip:iteration"]
    assert len(run.review_calls) == len(REVIEW_PROVIDERS)
    assert not result["pipeline_state"].get("unresolved_review_flags")


@pytest.mark.asyncio
async def test_failed_iteration_keeps_the_first_reviews_and_lists_their_flags():
    run = FakeRun(review_rounds=[[_flag("candidates[0].summary")]])
    run.raise_in = {"iterate-Alice Adams": RuntimeError("model error"), "iterate-meta": RuntimeError("model error")}

    result = await run.run(_race(), enabled_steps=["review", "iteration"])

    assert len(run.review_calls) == len(REVIEW_PROVIDERS)
    assert result["candidates"][0]["summary"] == "Alice Adams is a candidate."
    assert "candidates[0].summary" in result["pipeline_state"]["unresolved_review_flags"]
    assert {failure["step"] for failure in result["pipeline_state"]["step_failures"]} == {"iteration"}
    assert run.steps()[-1] == "complete:iteration"


@pytest.mark.asyncio
async def test_later_cycles_run_only_while_error_flags_remain(monkeypatch):
    monkeypatch.setenv("PIPELINE_MAX_REVIEW_CYCLES", "3")
    error = [_flag("candidates[0].summary", "error")]
    run = FakeRun(review_rounds=[error, error, [_flag("candidates[0].summary", "warning")]])

    result = await run.run(_race(), enabled_steps=["review", "iteration"])

    assert run.events.count("loop:iterate-Alice Adams") == 2
    assert len(run.review_calls) == 3 * len(REVIEW_PROVIDERS)
    assert result["candidates"][0]["summary"] == "Alice Adams, revised 2."
    percentages = [kwargs["pct"] for action, step, kwargs in run.tracked if (action, step) == ("progress", "iteration")]
    assert percentages == [33, 66]


@pytest.mark.asyncio
async def test_review_waits_while_research_remains():
    race = _race()
    race["pipeline_state"] = {"complete": False, "remaining_steps": ["finance"], "remaining_candidates": []}
    run = FakeRun(review_rounds=[[]])

    result = await run.run(race, enabled_steps=["review", "iteration"])

    assert run.review_calls == []
    assert run.steps()[-2:] == ["skip:review", "skip:iteration"]
    assert result["pipeline_state"]["complete"] is False
    assert result["pipeline_state"]["remaining_steps"] == ["finance", "review"]
    assert any("Final review blocked" in message and "finance" in message for _, message in run.logs)


@pytest.mark.asyncio
async def test_research_without_review_leaves_review_pending():
    result = await FakeRun().run(_race(), enabled_steps=["refinement"])

    assert result["pipeline_state"]["complete"] is False
    assert result["pipeline_state"]["remaining_steps"] == ["review"]
    assert result["reviews"] == []
    assert result["validation_grade"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "where, error",
    [
        ("update-forecast-panel", RunBudgetExceeded("out of time")),
        ("update-forecast-panel", AgentCancelled("cancelled")),
        ("update-forecast", RunBudgetExceeded("out of time")),
        ("update-forecast", HandoffTriggered("run-2", [])),
        ("review", RunBudgetExceeded("out of time")),
        ("review", AgentCancelled("cancelled")),
        ("iterate-Alice Adams", RunBudgetExceeded("out of time")),
        ("iterate-Alice Adams", AgentCancelled("cancelled")),
        ("iterate-Alice Adams", HandoffTriggered("run-2", [])),
    ],
)
async def test_a_stop_leaves_the_run_and_keeps_its_spend_readable(where, error):
    run = FakeRun(review_rounds=[[_flag("candidates[0].summary")]])
    run.raise_in = {where: error}

    with pytest.raises(type(error)):
        await run.run(
            _race(),
            enabled_steps=["forecast", "review", "iteration"],
            prior_agent_metrics={"prompt_tokens": 123},
        )

    # The queue processor reads a stopped run's spend from this context.
    assert _cost_ctx.get()["prompt_tokens"] == 123
    after_stop = run.events[run.events.index(f"loop:{where}" if where != "review" else "review:claude") :]
    assert not [event for event in after_stop if event.startswith("complete:")]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["roster-sync", "roster-verify", "update-meta"])
@pytest.mark.parametrize(
    "error", [RunBudgetExceeded("out of time"), AgentCancelled("cancelled"), HandoffTriggered("run-2", [])]
)
async def test_a_stop_during_discovery_leaves_the_run(where, error):
    run = FakeRun()
    run.raise_in = {where: error}

    with pytest.raises(type(error)):
        await run.run(_race(), enabled_steps=["discovery"])

    assert run.events[-1] == f"loop:{where}"


@pytest.mark.asyncio
async def test_a_citation_shared_by_candidates_buys_no_extra_iteration():
    race = _race()
    race["candidates"][1]["summary_sources"] = copy.deepcopy(race["candidates"][0]["summary_sources"])
    run = FakeRun(review_rounds=[[_flag("candidates[0].summary")], []])

    await run.run(race, enabled_steps=["review", "iteration"])

    assert "loop:iterate-Alice Adams" in run.events
    assert "loop:iterate-Bob Brown" not in run.events


@pytest.mark.asyncio
async def test_a_finished_run_closes_its_cost_context():
    result = await FakeRun().run(
        _race(),
        enabled_steps=["finance"],
        prior_agent_metrics={"prompt_tokens": 100, "completion_tokens": 20, "searlo_calls": 3, "duration_s": 50.0},
    )

    assert _cost_ctx.get() is None
    metrics = result["agent_metrics"]
    assert (metrics["prompt_tokens"], metrics["total_tokens"], metrics["search_calls"]) == (100, 120, 3)
    assert metrics["duration_s"] >= 50.0 > metrics["segment_duration_s"]


@pytest.mark.asyncio
async def test_handoff_after_review_carries_the_reviews_and_resumes_at_iteration():
    first = FakeRun(review_rounds=[[_flag("candidates[0].summary")]])
    first.on_track = {("complete", "review"): HandoffTriggered("run-2", [])}
    with pytest.raises(HandoffTriggered):
        await first.run(_race(), enabled_steps=["review", "iteration"])
    checkpoint = first.tracked[-1][2]["race_json"]
    assert len([review for review in checkpoint["reviews"] if review["score"] == 80]) == len(REVIEW_PROVIDERS)
    assert not any(event == "start:iteration" for event in first.events)

    resumed = FakeRun(review_rounds=[[]])
    result = await resumed.run(checkpoint, enabled_steps=["iteration"], resume_partial=True)

    later = [event for event in resumed.events if not event.startswith("progress:")]
    assert later[-7:] == ["start:iteration", "loop:iterate-Alice Adams", *SEATS, "complete:iteration"]
    assert "skip:review" in resumed.events
    # The re-review compares against the profile the carried reviews judged.
    assert "- candidates[0].summary" in resumed.review_calls[0]["change_manifest"]
    assert result["pipeline_state"]["complete"] is True


@pytest.mark.asyncio
async def test_iteration_checkpoint_resumes_without_repeating_finished_candidates():
    flags = [_flag("candidates[0].summary"), _flag("candidates[1].summary")]
    first = FakeRun(review_rounds=[flags])
    first.on_track = {("progress", "iteration"): HandoffTriggered("run-2", [])}
    with pytest.raises(HandoffTriggered):
        await first.run(_race(), enabled_steps=["review", "iteration"])
    checkpoint = first.tracked[-1][2]["race_json"]
    assert "iteration:1:Alice Adams" in checkpoint["pipeline_state"]["completed_units"]
    assert "loop:iterate-Bob Brown" not in first.events

    resumed = FakeRun(review_rounds=[[]])
    result = await resumed.run(checkpoint, enabled_steps=["iteration"], resume_partial=True)

    assert "loop:iterate-Alice Adams" not in resumed.events
    assert "loop:iterate-Bob Brown" in resumed.events
    assert result["candidates"][0]["summary"] == "Alice Adams, revised 1."


@pytest.mark.asyncio
async def test_quorum_applies_to_new_reviews_but_not_to_a_refresh_of_carried_ones():
    fresh = FakeRun(review_rounds=[[]])
    reviewed = await fresh.run(_race(), enabled_steps=["review"], review_providers=["claude"])
    assert reviewed["validation_grade"]["current_review_count"] == 1
    assert "Not validated" not in reviewed["validation_grade"]["summary"]

    race = _race()
    race["reviews"] = [{"model": "one", "verdict": "approved", "score": 95, "flags": []}]
    refreshed = await FakeRun().run(race, enabled_steps=["voter_resources"])
    assert refreshed["validation_grade"]["passed"] is True
    assert refreshed["pipeline_state"]["complete"] is True

    async def three_seats_fail(_race_id, _profile, **kwargs):
        return {"model": "one", "verdict": "approved", "score": 95, "flags": []} if kwargs["provider"] == "claude" else None

    lone = FakeRun()
    lone.review = three_seats_fail
    graded = await lone.run(_race(), enabled_steps=["review"])
    assert graded["validation_grade"]["passed"] is False
    assert "Not validated" in graded["validation_grade"]["summary"]


@pytest.mark.asyncio
async def test_reviewers_get_the_models_of_the_run_profile():
    from pipeline_client.agent.model_registry import PROFILE_DEFAULTS

    for cheap_mode, profile in ((True, "default"), (False, "premium")):
        run = FakeRun(review_rounds=[[]])
        result = await run.run(_race(), enabled_steps=["review"], cheap_mode=cheap_mode)
        seats = {call["provider"]: call["model_override"] for call in run.review_calls}
        assert seats == {provider: PROFILE_DEFAULTS[profile][f"review_{provider}"] for provider in REVIEW_PROVIDERS}
        assert result["agent_metrics"]["model_profile"] == profile


@pytest.mark.asyncio
async def test_steps_frozen_after_polls_close_do_not_run(monkeypatch):
    monkeypatch.delenv("PIPELINE_ALLOW_POST_ELECTION_STEPS")
    run = FakeRun()

    await run.run(_race(), enabled_steps=["discovery", "polling", "forecast", "voter_resources"])

    assert not [event for event in run.events if event in {"start:discovery", "start:polling", "start:forecast"}]
    assert "start:voter_resources" in run.events


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output, message",
    [
        ({"pollster": "Stray Poll"}, "no 'candidates'"),
        ({"candidates": [{"name": "Unknown"}, {"name": "TBD"}]}, "placeholder candidate names"),
    ],
)
async def test_unusable_output_is_refused(output, message):
    async def update(*_args, **_kwargs):
        return copy.deepcopy(output)

    with patch("pipeline_client.agent.agent._run_update", update), pytest.raises(ValueError, match=message):
        await FakeRun().run(_race(), enabled_steps=["finance"])


@pytest.mark.asyncio
async def test_output_wrapped_in_a_race_json_key_is_unwrapped():
    async def update(*_args, **_kwargs):
        return {"race_json": _race()}

    with patch("pipeline_client.agent.agent._run_update", update):
        result = await FakeRun().run(_race(), enabled_steps=["finance"])

    assert "race_json" not in result
    assert [candidate["name"] for candidate in result["candidates"]] == ["Alice Adams", "Bob Brown"]


@pytest.mark.asyncio
async def test_citations_the_phases_drop_are_restored_from_the_baseline():
    async def update(_race_id, race, **_kwargs):
        race["candidates"][0]["summary_sources"] = []
        return race

    run = FakeRun()
    with patch("pipeline_client.agent.agent._run_update", update):
        result = await run.run(_race(), enabled_steps=["finance"])

    assert [source["url"] for source in result["candidates"][0]["summary_sources"]] == ["https://example.org/alice"]
    assert ("warning", "Restored 1 baseline source citation(s) omitted by the update") in run.logs
