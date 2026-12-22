"""Officials research from start to finish, with an invented web and model."""

import copy
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pipeline_client.agent import llm
from pipeline_client.agent.officials import engine, minutes
from pipeline_client.agent.officials.engine import find_baseline_candidate, research_official, review_document
from pipeline_client.agent.officials.identity import check_page
from pipeline_client.agent.officials.minutes import Meeting, save_meetings
from pipeline_client.agent.spend_guard import SpendGuard
from pipeline_client.officials_store import LocalResearchStore
from shared.models import CanonicalIssue
from shared.official_estimate import official_models
from shared.official_research import assert_publishable, issues_in_scope
from shared.pipeline_config import REVIEW_PROVIDERS
from shared.spend_ledger import FileSpendLedger
from tests.official_fixtures import FakeModel, catalog_prices, real_directory, reply

ALL_STEPS = ["summary", "actions", "issues", "review", "iteration"]
NAMESAKE = "https://news.example.com/namesake"


@pytest.fixture(scope="module")
def records():
    return real_directory().records


def page_about(record):
    where = f"{record.place}, " if record.place else ""
    return (
        f"{record.title} {record.name} of {where}Arkansas spoke on Tuesday. {record.name} serves as {record.title} "
        f"in {where}Arkansas and signed an order after a public meeting."
    )


def tools_of(request):
    return {tool["function"]["name"] for tool in request.get("tools") or []}


class World:
    """The web and the models for one official."""

    def __init__(self, monkeypatch, tmp_path, record):
        self.record = record
        self.good = f"https://news.example.com/{record.slug}"
        self.pages = {source.url: page_about(record) for source in record.references}
        self.pages[self.good] = page_about(record)
        self.pages[NAMESAKE] = f"{record.name}, a baker from Portland, Oregon, won a prize for bread. " * 3
        self.cite = [self.good]
        self.little = False
        self.actions = None
        self.stance = "Signed an order after a public meeting."
        self.review = {"verdict": "approved", "score": 92, "flags": [], "summary": "Accurate."}
        self.reviews = []
        self.fail_on = None
        self.store = LocalResearchStore(tmp_path / "out")
        self.ledger = FileSpendLedger(tmp_path / "ledger.json")
        self.model = FakeModel(self.answer)
        monkeypatch.setattr(llm, "_get_openrouter_client", lambda: self.model)
        monkeypatch.setattr(llm.asyncio, "sleep", AsyncMock())
        monkeypatch.setattr(llm, "_serper_search", AsyncMock(side_effect=self.search))
        monkeypatch.setattr(llm, "_fetch_page", AsyncMock(side_effect=self.fetch))
        monkeypatch.setattr(engine, "_fetch_page", AsyncMock(side_effect=self.fetch))
        monkeypatch.setattr(engine, "check_profile_links", AsyncMock(return_value=None))

    async def search(self, *_, **__):
        return [{"title": "News", "url": url, "link": url, "snippet": "A story."} for url in (self.good, NAMESAKE)]

    async def fetch(self, url, *_, **__):
        return self.pages.get(url, f"[Failed to fetch {url}]")

    def answer(self, request):
        if self.fail_on and (failure := self.fail_on(request)):
            return failure
        tools = tools_of(request)
        if not tools:
            return reply(json.dumps(self.reviews.pop(0) if self.reviews else self.review))
        searched = sum(message.get("role") == "tool" for message in request["messages"])
        if searched < 2 and "web_search" in tools:
            return reply(tool=("web_search", {"query": f"{self.record.name} {searched}"}))
        sources = [{"url": url, "type": "news", "title": "News"} for url in self.cite]
        if "save_summary" in tools:
            text = f"{self.record.name} is the {self.record.title}."
            return reply(tool=("save_summary", {"summary": text, "little_on_record": self.little, "sources": sources}))
        if "save_actions" in tools:
            action = {"title": "Signed an order", "description": "Signed an order.", "date": None, "issue": None}
            actions = [{**action, "sources": sources}] if self.actions is None else self.actions
            return reply(tool=("save_actions", {"actions": actions}))
        issue = re.search(r"ONE issue: (.+)\.", request["messages"][1]["content"]).group(1)
        none = self.stance == "No public position found"
        stance = {
            "candidate_name": self.record.name,
            "issue": issue,
            "stance": self.stance,
            "confidence": "low" if none else "high",
            "sources": [] if none else sources,
        }
        return reply(tool=("set_issue_stance", stance))

    def guard(self, cap=5.0, batch="b1"):
        return SpendGuard(
            self.ledger,
            prices=catalog_prices(),
            batch_id=batch,
            slug=self.record.slug,
            batch_cap_usd=cap,
            official_cap_usd=cap,
        )

    async def run(self, steps=ALL_STEPS, cap=5.0, batch="b1", **options):
        return await research_official(self.record, steps=steps, store=self.store, guard=self.guard(cap, batch), **options)


@pytest.fixture
def world(monkeypatch, tmp_path, records):
    return lambda slug: World(monkeypatch, tmp_path, records[slug])


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["tom-cotton", "terry-star", "kim-board", "pat-bench"])
async def test_end_to_end(world, slug):
    w = world(slug)
    result = await w.run()
    assert result.status == "completed", result.detail
    draft = w.store.load_draft(slug)
    document = assert_publishable(draft, slug)
    assert set(document.issues) == set(issues_in_scope(w.record.office, w.record.branch))
    assert set(document.issues) | set(document.issues_not_applicable) == set(CanonicalIssue)
    for stance in document.issues.values():
        assert stance.research_audit.status == "completed" and stance.research_audit.search_calls >= 2
        assert stance.confidence == "medium", "one source is not high confidence"
    assert document.actions and document.summary_sources
    assert w.store.load_checkpoint(slug) is None
    steps = draft["agent_metrics"]["steps"]
    assert steps["summary"]["models"] == [official_models()["primary"]]
    assert len(steps["review"]["models"]) == len(REVIEW_PROVIDERS)
    assert steps["review"]["cost_usd"] > 0 and steps["review"]["prompt_tokens"] > 0
    assert draft["agent_metrics"]["cost_usd"] == pytest.approx(result.spent_usd)


@pytest.mark.asyncio
async def test_issues_see_the_recorded_actions_and_out_of_scope_tags_are_dropped(world):
    w = world("kim-board")
    in_scope, *_ = issues_in_scope(w.record.office, w.record.branch)
    source = [{"url": w.good, "type": "news", "title": "News"}]
    w.actions = [
        {"title": "Voted no on the budget", "description": "It passed 5-2.", "date": None, "issue": tag, "sources": source}
        for tag in (in_scope.value, "Foreign Policy")
    ]
    draft = (await w.run()).draft
    assert [action["issue"] for action in draft["actions"]] == [in_scope.value, None]
    prompts = [r["messages"][1]["content"] for r in w.model.requests if "set_issue_stance" in tools_of(r)]
    assert prompts and all("Voted no on the budget" in prompt and w.good in prompt for prompt in prompts)


@pytest.mark.asyncio
async def test_a_judge_is_never_asked_about_issues(world):
    w = world("pat-bench")
    await w.run()
    assert not any("set_issue_stance" in tools_of(r) for r in w.model.requests)
    assert "THIS PERSON IS A JUDGE" in w.model.requests[0]["messages"][0]["content"]


@pytest.mark.asyncio
async def test_a_judges_leaning_blocks_publishing(world):
    w = world("pat-bench")
    source = [{"url": w.good, "type": "news", "title": "News"}]
    w.actions = [{"title": "Ruling", "description": "A conservative ruling.", "date": None, "issue": None, "sources": source}]
    result = await w.run()
    assert result.status == "completed" and not result.draft["validation_grade"]["passed"]
    with pytest.raises(ValueError):
        assert_publishable(result.draft, "pat-bench")


@pytest.mark.asyncio
async def test_a_namesakes_page_is_never_used(world):
    w = world("terry-star")
    w.cite = [NAMESAKE]
    result = await w.run()
    assert NAMESAKE not in json.dumps({k: v for k, v in result.draft.items() if k != "pipeline_state"})
    assert result.draft["actions"] == []
    assert engine.LITTLE_ON_RECORD in result.draft["summary"]
    assert {s["research_audit"]["status"] for s in result.draft["issues"].values()} == {"no_verdict"}
    with pytest.raises(ValueError):
        assert_publishable(result.draft, "terry-star")


@pytest.mark.asyncio
async def test_a_thin_record_is_said_plainly_and_can_be_published(world):
    w = world("kim-board")
    w.little, w.actions, w.stance = True, [], "No public position found"
    result = await w.run()
    document = assert_publishable(result.draft, "kim-board")
    assert document.summary.endswith(engine.LITTLE_ON_RECORD) and document.actions == []


@pytest.mark.asyncio
async def test_a_cap_stops_with_a_checkpoint_and_a_later_run_continues(world):
    w = world("terry-star")
    stopped = await w.run(cap=0.02)
    assert stopped.status == "stopped_at_cap"
    assert w.ledger.spent_usd("b1") <= 0.02
    finished = w.store.load_checkpoint("terry-star")["pipeline_state"]["completed_units"]
    assert {"identity", "summary"} <= set(finished) and w.store.load_draft("terry-star") is None
    before = len(w.model.requests)
    done = await w.run(batch="b2")
    assert done.status == "completed"
    assert not any("save_summary" in tools_of(r) for r in w.model.requests[before:])
    assert done.draft["agent_metrics"]["cost_usd"] == pytest.approx(w.ledger.summary()["spent_usd"], abs=1e-5)


@pytest.mark.asyncio
async def test_a_crash_between_units_loses_nothing(world):
    w = world("terry-star")

    class Killed(BaseException):
        pass

    w.fail_on = lambda r: Killed() if "save_actions" in tools_of(r) else None
    with pytest.raises(Killed):
        await w.run()
    assert "summary" in w.store.load_checkpoint("terry-star")["pipeline_state"]["completed_units"]
    w.fail_on = None
    before = len(w.model.requests)
    assert (await w.run()).status == "completed"
    assert not any("save_summary" in tools_of(r) for r in w.model.requests[before:])


@pytest.mark.asyncio
async def test_a_checkpoint_from_other_models_is_not_continued(world):
    w = world("terry-star")
    await w.run(cap=0.02)
    strong = official_models(overrides={"small": "openai/gpt-6.2-sol"})
    done = await w.run(batch="b2", models=strong)
    assert done.draft["pipeline_state"]["models"] == strong
    assert done.draft["agent_metrics"]["steps"]["issues"]["models"] == ["openai/gpt-6.2-sol"]


@pytest.mark.asyncio
async def test_a_provider_failure_is_reported_with_a_checkpoint(world):
    w = world("terry-star")
    error = RuntimeError("unauthorized")
    error.status_code = 401
    w.fail_on = lambda _: error
    result = await w.run()
    assert result.status == "failed" and result.detail
    assert w.store.load_checkpoint("terry-star") and w.store.load_draft("terry-star") is None


@pytest.mark.asyncio
async def test_cancelling_stops_between_units(world):
    w = world("terry-star")
    result = await w.run(should_stop=lambda: True)
    assert result.status == "cancelled" and w.model.requests == []


@pytest.mark.asyncio
async def test_a_second_run_only_fills_gaps_unless_fresh(world):
    w = world("terry-star")
    await w.run()
    before = len(w.model.requests)
    await w.run(batch="b2")
    assert not any(tools_of(r) for r in w.model.requests[before:]), "only the review is new"
    before = len(w.model.requests)
    await w.run(batch="b3", fresh=True)
    assert any(tools_of(r) for r in w.model.requests[before:])


@pytest.mark.asyncio
async def test_correction_pass_redoes_what_reviewers_flagged(world):
    w = world("terry-star")
    flag = {"field": "summary", "concern": "Unclear.", "suggestion": "Say when.", "severity": "error"}
    w.reviews = [{"verdict": "needs_revision", "score": 70, "flags": [flag], "summary": "One problem."}]
    result = await w.run()
    summaries = [r for r in w.model.requests if "save_summary" in tools_of(r)]
    assert any("Unclear." in r["messages"][1]["content"] for r in summaries)
    assert result.draft["pipeline_state"]["corrections"] == {"summary": ["Unclear. Suggested: Say when."]}
    assert_publishable(result.draft, "terry-star")


@pytest.mark.asyncio
async def test_review_of_an_outside_document_changes_no_research(world):
    w = world("terry-star")
    made = (await w.run(steps=["summary", "actions", "issues", "review"])).draft
    outside = {k: v for k, v in made.items() if k not in ("pipeline_state", "agent_metrics")}
    outside.update(reviews=[], validation_grade=None)
    for stance in outside["issues"].values():
        stance.pop("research_audit")
    original = copy.deepcopy(outside)
    before = len(w.model.requests)
    result = await review_document(w.record, outside, store=w.store, guard=w.guard(batch="b2"))
    assert result.status == "completed" and outside == original
    assert not any(tools_of(r) for r in w.model.requests[before:])
    for key in original:
        if key not in ("reviews", "validation_grade", "updated_utc"):
            assert result.draft[key] == original[key], key
    assert result.draft["validation_grade"]["passed"] and len(result.draft["reviews"]) > len(REVIEW_PROVIDERS)
    assert list(result.draft["agent_metrics"]["steps"]) == ["review"]
    assert_publishable(result.draft, "terry-star")


@pytest.mark.asyncio
async def test_reviews_are_the_same_whatever_did_the_research(world):
    w = world("terry-star")
    seen = []
    for batch, models in (("b1", official_models()), ("b2", official_models("premium"))):
        before = len(w.model.requests)
        await w.run(batch=batch, models=models, fresh=True, steps=["summary", "review"])
        reviews = sorted([r["model"], str(r["messages"])] for r in w.model.requests[before:] if not tools_of(r))
        seen.append(re.sub(r"\d{4}-\d\d-\d\dT[\d:.+Z]*", "T", json.dumps(reviews)))
    assert seen[0] == seen[1]


@pytest.mark.asyncio
async def test_a_document_about_someone_else_is_refused(world):
    w = world("terry-star")
    made = (await w.run(steps=["summary", "review"])).draft
    made["name"] = "Someone Else"
    with pytest.raises(ValueError, match="not about"):
        await review_document(w.record, made, store=w.store, guard=w.guard(batch="b2"))


def race_with(name, url):
    source = {"url": url, "type": "news", "title": "N", "last_accessed": "2026-09-01T00:00:00Z"}
    issue = {"stance": "Backed an order.", "confidence": "high", "sources": [source]}
    return {"id": "ar-senate-2026", "candidates": [{"name": name, "summary": "Ran.", "issues": {"Economy": issue}}]}


@pytest.mark.asyncio
async def test_baseline_is_reused_only_with_a_source_about_this_person(world):
    w = world("tom-cotton")
    result = await w.run(steps=["issues", "review"], baseline_race=race_with("Tom Cotton", w.good))
    assert result.draft["issues"]["Economy"]["stance"] == "Backed an order."
    assert result.draft["pipeline_state"]["baseline"]["adopted_issues"] == ["Economy"]
    again = await w.run(steps=["issues", "review"], baseline_race=race_with("Tom Cotton", NAMESAKE), fresh=True, batch="b2")
    assert again.draft["pipeline_state"]["baseline"]["adopted_issues"] == []
    assert again.draft["issues"]["Economy"]["stance"] == w.stance


@pytest.mark.parametrize("change", [{"id": "tx-senate-2026"}, {"candidates": []}])
def test_a_race_without_this_person_is_no_baseline(records, change):
    race = {**race_with("Tom Cotton", "https://x.org"), **change}
    with pytest.raises(ValueError):
        find_baseline_candidate(records["tom-cotton"], race)


@pytest.mark.parametrize(
    "page, ok",
    [
        ("Sheriff Terry Star of Elm County, Arkansas, opened the new jail on Monday. " * 2, True),
        ("Star, Terry. Sheriff. Elm County, Arkansas. Office hours are nine to five on weekdays. " * 2, True),
        ("Sheriff Terry Star of Elm County, Texas, opened the new jail on Monday. " * 2, False),
        ("Sheriff Terry Star of Oak County, Arkansas, opened the new jail on Monday. " * 2, False),
        ("Sheriff Tina Star of Elm County, Arkansas, opened the new jail on Monday. " * 2, False),
        ("Terry Star, a dentist in Elm County, Arkansas, opened a clinic on Monday. " * 2, False),
        ("[Failed to fetch]" + " Sheriff Terry Star Elm County Arkansas" * 5, False),
        ("", False),
    ],
)
def test_page_identity(records, page, ok):
    verdict = check_page(records["terry-star"], "https://news.example.com/x", page)
    assert verdict.ok is ok, verdict.reason


MINUTES_URL = "https://council.example.com/minutes/2025-06-17"
MINUTES = (
    "Elmville School Board Minutes, Elmville, Arkansas. PRESENT: Council Members Ann Stone, Doctor Dee Jones, Sam Moore and "
    "Minister Mia Jones. "
    "Police Grant: A resolution to approve an application for a police hiring grant in the amount of $250,000.00. "
    "Council Member Moore moved to amend the resolution to delay it. Council Member Stone seconded. "
    "Upon roll call the motion failed 1-3. Council Member Moore voted yes. Council Member Stone, Dr. Jones and "
    "Min. Jones voted no. "
    "Upon roll call the resolution passed 3-1. Council Member Stone, Dr. Jones and Min. Jones voted yes. "
    "Council Member Moore voted no. "
    "Oak Street: An ordinance to rezone the property at 10 Oak Street for more homes per acre. "
    "Upon roll call the ordinance passed 3-1. Council Member Moore, Stone and Dr. Jones voted yes. "
    "Council Member Min. Jones voted no. "
)


@pytest.fixture
def council(monkeypatch, tmp_path, records):
    """Four invented colleagues, two of them named Jones, and their minutes on disk."""
    base = records["kim-board"]
    names = ("Ann Stone", "Dee Jones", "Sam Moore", "Mia Jones", "Lee Away")
    members = {
        name: base.model_copy(
            update=dict(slug=name.lower().replace(" ", "-"), name=name, first_name=name[:3], last_name=name[4:], aliases=[])
        )
        for name in names
    }
    directory = SimpleNamespace(records={member.slug: member for member in members.values()})
    monkeypatch.setattr(minutes.OfficialsDirectory, "load", lambda: directory)
    monkeypatch.setattr(minutes, "_path", lambda place: tmp_path / "minutes.json")

    def publish(text):
        save_meetings(base.place_id, [Meeting("2025-06-17", MINUTES_URL, text)])
        return members

    yield publish
    minutes.load_meetings.cache_clear()


def acts(member):
    return {("rezone" if "rezone" in act.item else "grant"): act.what for act in minutes.member_acts(member)}


def test_minutes_give_each_member_their_own_votes(council):
    members = council(MINUTES)
    moore = acts(members["Sam Moore"])
    assert moore["grant"].startswith("voted no: the resolution passed 3-1") and "moved to amend" in moore["grant"]
    assert moore["rezone"] == "voted yes: the ordinance passed 3-1"
    assert acts(members["Mia Jones"])["rezone"] == "voted no: the ordinance passed 3-1"
    assert acts(members["Dee Jones"])["rezone"] == "voted yes: the ordinance passed 3-1"
    assert acts(members["Lee Away"]) == {}, "not listed as present"


def test_minutes_that_cannot_tell_two_members_apart_are_not_used(council):
    members = council(MINUTES.replace("Doctor ", "").replace("Minister ", ""))
    assert acts(members["Mia Jones"]) == {} and acts(members["Sam Moore"])


@pytest.mark.asyncio
async def test_minutes_reach_the_prompts_and_can_be_cited(monkeypatch, tmp_path, council):
    w = World(monkeypatch, tmp_path, council(MINUTES)["Sam Moore"])
    source = {"url": MINUTES_URL, "type": "government", "title": "Minutes"}
    action = {"title": "Voted against a police grant", "description": "Voted no.", "date": None, "issue": None}
    w.actions = [{**action, "sources": [source]}]
    await w.run(steps=["summary", "actions"])
    assert w.store.load_draft("sam-moore")["actions"][0]["sources"][0]["url"] == MINUTES_URL
    asked = [json.dumps(request["messages"]) for request in w.model.requests]
    assert any("voted no: the resolution passed 3-1" in text for text in asked)
