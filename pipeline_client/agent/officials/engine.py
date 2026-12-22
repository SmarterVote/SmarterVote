"""Research one sitting official: identity, summary, actions, issues, review, correction.

The draft is saved as a checkpoint after every unit of work, so a stopped run
(cap reached, crash, provider outage) continues where it left off. Results that
are already good are kept unless the caller asks for a fresh start.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Literal, Mapping, Optional, Protocol, Sequence, Tuple

from pydantic import ValidationError

from shared.models import AgentReview, CanonicalIssue, Source
from shared.neutrality import NEUTRALITY_CONCERN_PREFIX, find_loaded_language, neutrality_flags
from shared.official_directory import OfficialRecord
from shared.official_estimate import Effort, effort_for, official_models
from shared.official_research import (
    INTERNAL_DRAFT_KEYS,
    OfficialAction,
    OfficialResearchDocument,
    issues_in_scope,
    issues_out_of_scope,
    normalize_official_steps,
)
from shared.pipeline_config import REVIEW_PROVIDERS
from shared.text_quality import NO_POSITION_MARKER, clean_pipeline_language, is_placeholder_text

from ..cost import _cost_ctx
from ..errors import PermanentProviderError
from ..evidence import merge_source_lists
from ..handlers import _make_editing_handlers
from ..handlers.sources import _normalize_observed_sources
from ..llm import _agent_loop
from ..review import REVIEW_MAX_FLAGS, review_quorum, run_single_review
from ..review_grading import compute_validation_grade
from ..review_links import check_profile_links
from ..run_budget import RunBudgetExceeded
from ..source_types import normalize_source_type
from ..spend_guard import SpendGuard
from ..tools import ISSUE_TOOLS
from ..utils import make_logger
from ..web_tools import _fetch_page
from .identity import IdentityVerdict, check_page, same_person_name
from .minutes import excerpts, load_meetings, member_acts
from .prompts import actions_prompt, issue_keywords, issue_prompt, review_prompts, subject, summary_prompt, system_prompt
from .tools import SAVE_ACTIONS_TOOL, SAVE_SUMMARY_TOOL

LITTLE_ON_RECORD = "Little has been published about their record in this office."
MAX_ACTIONS = 8
MAX_SUMMARY_CHARS = 1_500
#: Research passes per unit: the second one only runs when the first left nothing usable.
MAX_ATTEMPTS = 2
ISSUE_CONCURRENCY = 3
#: Units redone in the correction pass, so one bad review cannot repeat the whole run.
MAX_CORRECTIONS = 4
#: A "nothing found" result counts only after this many searches and page reads, as for races.
MIN_RESEARCH_ACTIONS = 2


class ResearchStore(Protocol):
    def load_draft(self, slug: str) -> Optional[Dict[str, Any]]:
        ...

    def save_draft(self, slug: str, draft: Dict[str, Any]) -> None:
        ...

    def load_checkpoint(self, slug: str) -> Optional[Dict[str, Any]]:
        ...

    def save_checkpoint(self, slug: str, draft: Dict[str, Any]) -> None:
        ...

    def delete_checkpoint(self, slug: str) -> None:
        ...


class ResearchCancelled(RuntimeError):
    """The caller asked the run to stop between units of work."""


@dataclass
class RunResult:
    slug: str
    status: Literal["completed", "stopped_at_cap", "cancelled", "failed"]
    draft: Dict[str, Any]
    spent_usd: float
    detail: str = ""
    error: Optional[BaseException] = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_draft(record: OfficialRecord) -> Dict[str, Any]:
    return {
        "schema_version": "official_research.v1",
        "slug": record.slug,
        "name": record.name,
        "office_label": record.office_label,
        "updated_utc": _now(),
        "summary": "",
        "summary_sources": [],
        "issues": {},
        "issues_not_applicable": [issue.value for issue in issues_out_of_scope(record.office, record.branch)],
        "actions": [],
        "reviews": [],
        "validation_grade": None,
        "pipeline_state": {},
        "agent_metrics": {},
    }


def public_document(draft: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in draft.items() if key not in INTERNAL_DRAFT_KEYS}


def _is_about(draft: Any, record: OfficialRecord) -> bool:
    """A stored draft belongs to this person in this office, not to a predecessor with the same slug."""
    return (
        isinstance(draft, dict)
        and (draft.get("slug"), draft.get("name"), draft.get("office_label"))
        == (record.slug, record.name, record.office_label)
        and isinstance(draft.get("pipeline_state"), dict)
    )


class _Run:
    def __init__(
        self,
        record: OfficialRecord,
        draft: Dict[str, Any],
        *,
        steps: List[str],
        models: Dict[str, str],
        store: ResearchStore,
        guard: SpendGuard,
        on_log: Optional[Callable[[str, str], None]] = None,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        self.record = record
        self.draft = draft
        self.state: Dict[str, Any] = draft["pipeline_state"]
        self.steps = steps
        self.models = models
        self.store = store
        self.guard = guard
        self.on_log = on_log
        self.log = make_logger(on_log)
        self.should_stop = should_stop
        self.effort: Effort = effort_for(record)
        self.issues = issues_in_scope(record.office, record.branch)
        self.system = system_prompt(record)
        self._verdicts: Dict[str, IdentityVerdict] = {}
        self.minutes = member_acts(record)
        self.minutes_text = {meeting.url: meeting.text for meeting in load_meetings(record.place_id)} if self.minutes else {}
        # Lets the shared search cache and Ballotpedia lookup see the state.
        self.lookup_id = f"{record.state.lower()}-{record.slug}" if record.state else record.slug

    # -- bookkeeping --------------------------------------------------------

    def done(self, unit: str) -> bool:
        return unit in self.state["completed_units"]

    def finish_unit(self, unit: str) -> None:
        if not self.done(unit):
            self.state["completed_units"].append(unit)
        self.checkpoint()

    def checkpoint(self) -> None:
        self.draft["updated_utc"] = _now()
        self.store.save_checkpoint(self.record.slug, self.draft)

    def check_stop(self) -> None:
        if self.should_stop():
            raise ResearchCancelled("the run was cancelled")

    # -- sources ------------------------------------------------------------

    async def verdict(self, url: str) -> IdentityVerdict:
        """Whether the page at *url* is about this official, reading each page once."""
        known = self._verdicts.get(url)
        if known is None:
            page = self.minutes_text.get(url)
            if page is None:
                try:
                    page = await asyncio.wait_for(_fetch_page(url), timeout=60)
                except asyncio.TimeoutError:
                    page = ""
            known = self._verdicts[url] = check_page(self.record, url, page)
            stored = self.state["verified_sources"] if known.ok else self.state["rejected_sources"]
            entry = {"url": url, "reason": known.reason}
            if entry not in stored:
                stored.append(entry)
            if not known.ok:
                self.log("warning", f"  Source rejected, {known.reason}: {url}")
        return known

    def observed(self, trace: Any) -> Any:
        """*trace* with the minutes shown in the prompt counted as pages the model has read."""
        if not self.minutes or not isinstance(trace, dict):
            return trace
        return {**trace, "fetched_urls": [*(trace.get("fetched_urls") or []), *{act.url for act in self.minutes}]}

    async def keep_verified(self, sources: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
        """(sources about this person, one note per rejected source)."""
        kept: List[Dict[str, Any]] = []
        notes: List[str] = []
        for source in merge_source_lists(list(sources), []):
            verdict = await self.verdict(str(source.get("url")))
            if verdict.ok:
                try:
                    kept.append(Source.model_validate(source).model_dump(mode="json", exclude_none=True))
                except ValidationError:
                    notes.append(f"{source.get('url')} is not a usable source")
            else:
                notes.append(f"{source.get('url')} was not accepted: {verdict.reason}")
        return kept, notes

    def subject(self) -> str:
        return subject(self.record, [entry["url"] for entry in self.state["verified_sources"][:8]])

    # -- research loop ------------------------------------------------------

    async def _loop(
        self, *, name: str, prompt: str, tool: Dict[str, Any], handler: Callable[[Dict[str, Any]], str], model: str, limit: int
    ) -> Dict[str, Any]:
        tool_name = tool["function"]["name"]
        result = await _agent_loop(
            self.system,
            prompt,
            model=model,
            on_log=self.on_log,
            race_id=self.lookup_id,
            max_iterations=limit,
            phase_name=name,
            max_tokens=4096,
            extra_tools=[tool],
            extra_tool_handlers={tool_name: handler},
            tools_mode=True,
            return_tool_trace=True,
            required_final_tool_name=tool_name,
            required_final_instruction=(
                f"Stop searching. Call {tool_name} now with what the pages you read support. "
                "If they support nothing about this person, say so in the way the task describes."
            ),
        )
        trace = result.get("_tool_trace")
        return trace if isinstance(trace, dict) else {}

    # -- steps --------------------------------------------------------------

    async def identity(self) -> None:
        """Confirm the directory's own references. Free: no model and no search."""
        candidates = [(source.url, source.title) for source in self.record.references]
        for url in (self.record.website, self.record.place_website):
            if url and url not in [known for known, _ in candidates]:
                candidates.append((url, "Official website"))
        titles = dict(candidates)
        for url, _ in candidates:
            await self.verdict(url)
        self.state["reference_sources"] = [
            {"url": entry["url"], "title": titles[entry["url"]]}
            for entry in self.state["verified_sources"]
            if entry["url"] in titles
        ]
        if not self.state["reference_sources"]:
            self.log("warning", f"  No directory page could be confirmed for {self.record.name}")
        self.finish_unit("identity")

    async def summary(self, notes: Sequence[str] = ()) -> None:
        saved: Dict[str, Any] = {}

        def save_summary(args: Dict[str, Any]) -> str:
            text = clean_pipeline_language(str(args.get("summary") or "").strip())
            if is_placeholder_text(text):
                return "ERROR: summary is empty or a placeholder."
            if len(text) > MAX_SUMMARY_CHARS:
                return f"ERROR: summary is over {MAX_SUMMARY_CHARS} characters; shorten it."
            sources = _normalize_observed_sources(args.get("sources"), args.get("_research_trace"))
            if not sources:
                return "ERROR: cite at least one page you searched up or fetched."
            saved.update(summary=text, sources=sources, little=bool(args.get("little_on_record")))
            return "Saved."

        feedback = list(notes)
        prior = str((self.state.get("baseline") or {}).get("summary") or "")
        for _ in range(MAX_ATTEMPTS):
            saved.clear()
            await self._loop(
                name="official-summary",
                prompt=summary_prompt(self.record, self.subject(), feedback, prior),
                tool=SAVE_SUMMARY_TOOL,
                handler=save_summary,
                model=self.models["research"],
                limit=self.effort.summary_iterations,
            )
            if not saved:
                feedback.append("No summary was saved.")
                continue
            kept, rejected = await self.keep_verified(saved["sources"])
            if kept:
                text = saved["summary"]
                if saved["little"] and LITTLE_ON_RECORD not in text:
                    text = f"{text} {LITTLE_ON_RECORD}"
                self.draft.update(summary=text, summary_sources=kept)
                self.state["little_on_record"] = saved["little"]
                break
            feedback += rejected
        else:
            if not notes:  # a correction that fails leaves the earlier text in place
                self._plain_summary()
        self.finish_unit("summary")

    def _plain_summary(self) -> None:
        """The facts of the directory and nothing else, when research confirmed nothing more."""
        self.draft["summary"] = f"{self.record.name} holds the office of {self.record.office_label}. {LITTLE_ON_RECORD}"
        self.draft["summary_sources"] = [
            Source(
                url=entry["url"],
                type=normalize_source_type(None, url=entry["url"], default_type="website"),
                title=entry["title"],
                last_accessed=datetime.now(timezone.utc),
            ).model_dump(mode="json", exclude_none=True)
            for entry in self.state["reference_sources"]
        ]
        self.state["little_on_record"] = True

    def _action_problem(self, action: Dict[str, Any]) -> Optional[str]:
        when = action.get("date")
        if when is not None:
            try:
                if date.fromisoformat(str(when)) > datetime.now(timezone.utc).date():
                    return "date is in the future"
            except ValueError:
                return "date must be YYYY-MM-DD or null"
            if self.record.in_office_since and str(when) < self.record.in_office_since:
                return f"date is before they took this office on {self.record.in_office_since}"
        if self.record.is_judge and action.get("issue") is not None:
            return "issue must be null for a judge"
        if action.get("issue") is not None and action["issue"] not in [issue.value for issue in CanonicalIssue]:
            return "issue is not a canonical issue"
        if any(is_placeholder_text(action.get(key)) for key in ("title", "description")):
            return "title and description must be filled in"
        return None

    async def actions(self, notes: Sequence[str] = ()) -> None:
        saved: Dict[str, Any] = {}

        def save_actions(args: Dict[str, Any]) -> str:
            raw = args.get("actions")
            if not isinstance(raw, list) or any(not isinstance(action, dict) for action in raw):
                return "ERROR: actions must be a list of objects."
            if len(raw) > MAX_ACTIONS:
                return f"ERROR: at most {MAX_ACTIONS} actions; keep the most important."
            actions = []
            for index, action in enumerate(raw):
                problem = self._action_problem(action)
                sources = _normalize_observed_sources(action.get("sources"), self.observed(args.get("_research_trace")))
                if problem is None and not sources:
                    problem = "cite at least one page you searched up or fetched"
                if problem:
                    return f"ERROR: actions[{index}]: {problem}."
                # A tag outside the office's scope contradicts issues_not_applicable, so reviewers call it an error.
                issue = action.get("issue") if action.get("issue") in self.issues else None
                actions.append({**action, "issue": issue, "sources": sources})
            saved["actions"] = actions
            return "Saved."

        feedback = list(notes)
        for _ in range(MAX_ATTEMPTS):
            saved.clear()
            trace = await self._loop(
                name="official-actions",
                prompt=actions_prompt(self.record, self.subject(), feedback, excerpts(self.minutes)),
                tool=SAVE_ACTIONS_TOOL,
                handler=save_actions,
                model=self.models["research"],
                limit=self.effort.action_iterations,
            )
            if "actions" not in saved:
                feedback.append("No list of actions was saved.")
                continue
            kept, rejected = [], []
            for action in saved["actions"]:
                sources, problems = await self.keep_verified(action["sources"])
                rejected += problems
                if sources:
                    kept.append(
                        OfficialAction(
                            title=clean_pipeline_language(action["title"]),
                            description=clean_pipeline_language(action["description"]),
                            date=action.get("date"),
                            issue=action.get("issue"),
                            sources=sources,
                        ).model_dump(mode="json", exclude_none=False)
                    )
            if kept:
                self.draft["actions"] = kept
                break
            if not saved["actions"]:
                if _research_actions(trace) >= MIN_RESEARCH_ACTIONS:
                    self.draft["actions"] = []
                    self.state["no_actions_found"] = True
                    break
                feedback.append("Search at least twice before reporting that nothing was found.")
            feedback += rejected
        self.finish_unit("actions")

    async def issue(self, issue: str, notes: Sequence[str] = ()) -> None:
        shell = {"candidates": [{"name": self.record.name, "issues": {}}]}
        set_stance = _make_editing_handlers(shell, self.log)["set_issue_stance"]

        def save(args: Dict[str, Any]) -> str:
            trace = self.observed(args.get("_research_trace"))
            return set_stance({**args, "candidate_name": self.record.name, "issue": issue, "_research_trace": trace})

        prior = str((self.state.get("baseline") or {}).get("stances", {}).get(issue) or "")
        minutes = excerpts(self.minutes, issue_keywords(issue))
        feedback = list(notes)
        totals = {"search_calls": 0, "page_fetches": 0}
        result: Optional[Dict[str, Any]] = None
        status = "no_verdict"
        trace: Dict[str, Any] = {}
        attempts = 0
        for attempts in range(1, MAX_ATTEMPTS + 1):
            shell["candidates"][0]["issues"] = {}
            try:
                trace = await self._loop(
                    name=f"issue-{self.record.slug}-{issue}",
                    prompt=issue_prompt(
                        self.record, self.subject(), issue, feedback, prior, self.draft.get("actions") or (), minutes
                    ),
                    tool=ISSUE_TOOLS[0],
                    handler=save,
                    model=self.models["research"],
                    limit=self.effort.issue_iterations,
                )
            except PermanentProviderError as exc:
                if exc.code != "policy_violation":
                    raise
                status = "blocked_policy"
                break
            for key in totals:
                totals[key] += int(trace.get(key) or 0)
            stance = shell["candidates"][0]["issues"].get(issue)
            if stance is None:
                feedback.append("No stance was saved.")
                continue
            if stance["stance"] == NO_POSITION_MARKER:
                if sum(totals.values()) >= MIN_RESEARCH_ACTIONS:
                    result, status = {**stance, "sources": []}, "completed"
                    break
                status = "insufficient_research"
                feedback.append("Search at least twice before reporting that no position was found.")
                continue
            kept, rejected = await self.keep_verified(stance["sources"])
            if kept:
                confidence = "medium" if stance["confidence"] == "high" and len(kept) < 2 else stance["confidence"]
                result, status = {**stance, "confidence": confidence, "sources": kept}, "completed"
                break
            feedback += rejected
        if result is None:
            previous = self.draft["issues"].get(issue)
            if notes and previous:  # a failed correction keeps what review already saw
                self.finish_unit(f"issue:{issue}")
                return
            # Shown as unfinished: the publish gate refuses an audit that is not "completed".
            result = {"stance": NO_POSITION_MARKER, "confidence": "low", "sources": []}
        result["issue"] = issue
        result["research_audit"] = {
            "status": status,
            "attempts": attempts,
            **totals,
            "source_count": len(result["sources"]),
            "token_budget_reached": bool(trace.get("token_budget_reached")),
            "max_iterations_reached": bool(trace.get("max_iterations_reached")),
        }
        self.draft["issues"][issue] = result
        self.finish_unit(f"issue:{issue}")

    async def all_issues(self) -> None:
        semaphore = asyncio.Semaphore(ISSUE_CONCURRENCY)

        async def one(issue: str) -> None:
            async with semaphore:
                self.check_stop()
                await self.issue(issue)

        pending = [issue.value for issue in self.issues if not self.done(f"issue:{issue.value}")]
        # Let siblings finish and save before stopping: their calls are already paid for.
        outcomes = await asyncio.gather(*(one(issue) for issue in pending), return_exceptions=True)
        failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
        if failures:
            raise next((exc for exc in failures if isinstance(exc, RunBudgetExceeded)), failures[0])
        self.finish_unit("issues")

    # -- review -------------------------------------------------------------

    def _race_shape(self) -> Dict[str, Any]:
        """The document as a one-person race, for the shared link, wording and grading checks."""
        return {
            "candidates": [
                {
                    "name": self.record.name,
                    "summary": self.draft["summary"],
                    "summary_sources": self.draft["summary_sources"],
                    "issues": self.draft["issues"],
                    "voting_sources": [source for action in self.draft["actions"] for source in action["sources"]],
                }
            ]
        }

    def _own_checks(self) -> Dict[str, Any]:
        """Deterministic review: completeness, wording, and no positions for judges."""
        flags: List[Dict[str, Any]] = []

        def flag(field: str, concern: str, severity: str) -> None:
            flags.append({"field": field, "concern": concern, "suggestion": None, "severity": severity})

        if is_placeholder_text(self.draft["summary"]) or not self.draft["summary_sources"]:
            flag("summary", "The summary is missing or has no source about this person.", "error")
        for issue in self.issues:
            stance = self.draft["issues"].get(issue.value) or {}
            # Documents written outside the engine carry no audit; the stance itself is judged.
            status = (stance.get("research_audit") or {}).get("status", "completed" if stance else None)
            if status != "completed":
                flag(f"issues.{issue.value}", "Research on this issue did not finish.", "error")
        for item in neutrality_flags(self._race_shape()):
            flags.append({**item, "field": item["field"].removeprefix("candidates[0].")})
        texts = [("summary", self.draft["summary"])]
        for index, action in enumerate(self.draft["actions"]):
            text = f"{action['title']}. {action['description']}"
            texts.append((f"actions[{index}]", text))
            if find_loaded_language(text):
                flag(f"actions[{index}]", f"{NEUTRALITY_CONCERN_PREFIX} loaded wording in the site's own voice.", "warning")
        if self.record.is_judge:
            for field, text in texts:
                if _JUDGE_LEANING.search(text):
                    flag(field, "Describes a view or leaning of a judge. Report the ruling's outcome only.", "error")
                elif _JUDGE_SUPPORT.search(text):
                    flag(field, "May read as a judge's own position. Report the ruling's outcome only.", "warning")
        return {
            "model": "automated-profile-quality",
            "reviewed_at": _now(),
            "verdict": "needs_revision" if any(item["severity"] == "error" for item in flags) else "approved",
            "score": None,
            "flags": flags,
            "summary": f"Automatic checks found {len(flags)} problem(s)." if flags else "Automatic checks passed.",
        }

    async def review(self) -> None:
        document = public_document(self.draft)
        for key in ("reviews", "validation_grade"):
            document.pop(key)
        prompts = review_prompts(self.record, json.dumps(document, ensure_ascii=False), max_flags=REVIEW_MAX_FLAGS)
        failures: List[Dict[str, Any]] = []
        outcomes = await asyncio.gather(
            *(
                run_single_review(
                    self.lookup_id,
                    "",
                    provider=seat,
                    model_override=self.models[f"review_{seat}"],
                    on_log=self.on_log,
                    failure_sink=failures,
                    prompts=prompts,
                )
                for seat in REVIEW_PROVIDERS
            ),
            return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        reviews = [outcome for outcome in outcomes if outcome]
        links = await check_profile_links(self._race_shape(), on_log=self.on_log)
        if links:
            for item in links.get("flags") or []:
                field = str(item.get("field") or "").removeprefix("candidates[0].")
                item["field"] = re.sub(r"^voting_sources.*", "actions", field)
            reviews.append(links)
        reviews.append(self._own_checks())
        self.draft["reviews"] = [clean_review(review) for review in reviews]
        grade = compute_validation_grade(
            self.draft["reviews"],
            # A judge has no issues by design, which the race grade would read as an empty profile.
            self._race_shape() if self.issues else None,
            min_reviews=review_quorum(list(REVIEW_PROVIDERS)),
        )
        self.draft["validation_grade"] = grade
        self.state["reviewer_failures"] = [f"{item['provider']}: {item['detail']}" for item in failures]
        self.finish_unit("review")

    def corrections(self) -> Dict[str, List[str]]:
        """Unit of work -> what reviewers want fixed, worst first."""
        found: List[Tuple[int, str, str]] = []
        for review in self.draft["reviews"]:
            for flag in review["flags"]:
                if flag["severity"] not in ("error", "warning"):
                    continue
                field = flag["field"]
                named = next((issue.value for issue in self.issues if issue.value in field), None)
                unit = (
                    f"issue:{named}"
                    if named
                    else "actions"
                    if field.startswith("actions")
                    else "summary"
                    if field.startswith("summary")
                    else None
                )
                if unit:
                    note = flag["concern"] + (f" Suggested: {flag['suggestion']}" if flag.get("suggestion") else "")
                    found.append((0 if flag["severity"] == "error" else 1, unit, note))
        grouped: Dict[str, List[str]] = {}
        for _, unit, note in sorted(found, key=lambda item: item[0]):
            if unit in grouped or len(grouped) < MAX_CORRECTIONS:
                grouped.setdefault(unit, []).append(note)
        return grouped

    async def iteration(self) -> None:
        grade = self.draft["validation_grade"]
        errors = any(flag["severity"] == "error" for review in self.draft["reviews"] for flag in review["flags"])
        if grade and grade["passed"] and not errors:
            self.finish_unit("iteration")
            return
        units = self.state.setdefault("corrections", self.corrections())
        for unit, notes in units.items():
            marker = f"fix:{unit}"
            if self.done(marker):
                continue
            self.check_stop()
            if unit.startswith("issue:"):
                await self.issue(unit.removeprefix("issue:"), notes)
            elif unit == "actions":
                await self.actions(notes)
            else:
                await self.summary(notes)
            self.finish_unit(marker)
        if units:
            await self.review()
        self.finish_unit("iteration")

    # -- order --------------------------------------------------------------

    async def execute(self) -> None:
        work = {
            "identity": self.identity,
            "summary": self.summary,
            "actions": self.actions,
            "issues": self.all_issues,
            "review": self.review,
            "iteration": self.iteration,
        }
        for step in self.steps:
            if not self.done(step):
                self.check_stop()
                self.log("info", f"{self.record.name}: {step}")
                await self.metered(step, work[step])

    async def metered(self, step: str, work: Callable[[], Awaitable[None]]) -> None:
        """Run one step and add its cost and tokens to the draft, also when it fails."""
        acc = _cost_ctx.get() or {}
        counters = {"prompt_tokens": "prompt_tokens", "completion_tokens": "completion_tokens", "searches": "searlo_calls"}
        before = {name: acc.get(key, 0) for name, key in counters.items()}
        models_before = copy.deepcopy(acc.get("model_breakdown", {}))
        spent_before = await asyncio.to_thread(self.guard.spent_usd)
        try:
            await work()
        finally:
            row = self.draft["agent_metrics"].setdefault("steps", {}).setdefault(step, {"cost_usd": 0.0, "models": []})
            spent = await asyncio.to_thread(self.guard.spent_usd)
            row["cost_usd"] = round(row["cost_usd"] + spent - spent_before, 6)
            for name, key in counters.items():
                row[name] = row.get(name, 0) + acc.get(key, 0) - before[name]
            used = {model for model, usage in acc.get("model_breakdown", {}).items() if usage != models_before.get(model)}
            row["models"] = sorted(used | set(row["models"]))


#: Wording that gives a judge a view or a leaning.
_JUDGE_LEANING = re.compile(
    r"\b(?:liberal|conservative|progressive|activist|left-leaning|right-leaning|pro-life|pro-choice|"
    r"(?:tough|soft) on crime|believes)\b",
    re.I,
)
#: Often a position, but also ordinary court language ("the evidence supports the verdict").
_JUDGE_SUPPORT = re.compile(r"\b(?:supports|opposes|favou?rs|advocates for)\b", re.I)


def _research_actions(trace: Dict[str, Any]) -> int:
    return int(trace.get("search_calls") or 0) + int(trace.get("page_fetches") or 0)


def clean_review(review: Dict[str, Any]) -> Dict[str, Any]:
    """A reviewer's reply as a valid AgentReview; anything malformed is dropped or read as a concern."""
    flags = []
    for raw in review.get("flags") or []:
        if isinstance(raw, dict) and raw.get("concern"):
            severity = raw.get("severity")
            flags.append(
                {
                    "field": str(raw.get("field") or "document"),
                    "concern": str(raw["concern"]),
                    "suggestion": str(raw["suggestion"]) if raw.get("suggestion") else None,
                    "severity": severity if severity in ("info", "warning", "error") else "warning",
                }
            )
    verdict = review.get("verdict")
    return AgentReview(
        model=review["model"],
        reviewed_at=review["reviewed_at"],
        verdict=verdict if verdict in ("approved", "needs_revision", "flagged") else "flagged",
        score=review.get("score"),
        flags=flags,
        summary=str(review.get("summary") or ""),
    ).model_dump(mode="json")


def find_baseline_candidate(record: OfficialRecord, race: Dict[str, Any]) -> Dict[str, Any]:
    """The one candidate in *race* who is this official, or ValueError."""
    race_id = str(race.get("id") or "")
    if record.state and race_id.split("-")[0] != record.state.lower():
        raise ValueError(f"race {race_id} is not in {record.state}")
    matches = [
        candidate
        for candidate in race.get("candidates") or []
        if isinstance(candidate, dict) and same_person_name(record, str(candidate.get("name") or ""))
    ]
    if len(matches) != 1:
        raise ValueError(f"race {race_id} has {len(matches)} candidates named {record.name}")
    party = str(matches[0].get("party") or "")
    if party and record.party and party.split()[0].casefold()[:3] != record.party.split()[0].casefold()[:3]:
        raise ValueError(f"race {race_id} lists {record.name} as {party}, not {record.party}")
    return matches[0]


def reusable_issues(record: OfficialRecord, race: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Sourced, finished stances in *race* on the issues this office can act on."""
    issues = find_baseline_candidate(record, race).get("issues") or {}
    found = {}
    for issue in issues_in_scope(record.office, record.branch):
        stance = issues.get(issue.value)
        if not isinstance(stance, dict) or not stance.get("sources"):
            continue
        text = str(stance.get("stance") or "").strip()
        finished = (stance.get("research_audit") or {}).get("status", "completed") == "completed"
        if finished and text != NO_POSITION_MARKER and not is_placeholder_text(text):
            found[issue.value] = stance
    return found


async def _adopt_baseline(run: _Run, race: Dict[str, Any]) -> None:
    """Reuse published race research, but only stances whose sources pass the identity check."""
    candidate = find_baseline_candidate(run.record, race)
    stances: Dict[str, str] = {}
    adopted: List[str] = []
    for issue, stance in reusable_issues(run.record, race).items():
        if run.done(f"issue:{issue}"):
            continue
        text = stances[issue] = str(stance["stance"]).strip()
        kept, _ = await run.keep_verified([source for source in stance["sources"] if isinstance(source, dict)])
        if not kept:
            continue
        audit = stance.get("research_audit") or {}
        run.draft["issues"][issue] = {
            "issue": issue,
            "stance": text,
            "confidence": stance.get("confidence") if stance.get("confidence") in ("high", "medium", "low") else "medium",
            "sources": kept,
            "research_audit": {**audit, "status": "completed", "source_count": len(kept)},
        }
        adopted.append(issue)
        run.state["completed_units"].append(f"issue:{issue}")
    # Judges are never given campaign material: it is where stated positions would come from.
    run.state["baseline"] = {
        "race_id": race.get("id"),
        "adopted_issues": adopted,
        "stances": stances,
        "summary": "" if run.record.is_judge else str(candidate.get("summary") or ""),
    }
    run.log("info", f"{run.record.name}: reused {len(adopted)} issue(s) from race {race.get('id')}")


def _already_good(draft: Dict[str, Any], record: OfficialRecord) -> List[str]:
    """Units of an earlier draft that need no new research."""
    units = []
    if draft.get("summary") and draft.get("summary_sources"):
        units.append("summary")
    if draft.get("actions") or draft["pipeline_state"].get("no_actions_found"):
        units.append("actions")
    for issue in issues_in_scope(record.office, record.branch):
        audit = ((draft.get("issues") or {}).get(issue.value) or {}).get("research_audit") or {}
        if audit.get("status") == "completed":
            units.append(f"issue:{issue.value}")
    return units


def _starting_point(
    record: OfficialRecord, steps: List[str], models: Dict[str, str], store: ResearchStore, fresh: bool
) -> Tuple[Dict[str, Any], bool]:
    """(draft to work on, whether it continues an unfinished run)."""
    if not fresh:
        checkpoint = store.load_checkpoint(record.slug)
        if _is_about(checkpoint, record):
            state = checkpoint["pipeline_state"]
            if (state.get("steps"), state.get("models")) == (steps, models):
                return checkpoint, True
    draft = new_draft(record)
    previous = None if fresh else store.load_draft(record.slug)
    units: List[str] = []
    if _is_about(previous, record):
        for key in ("summary", "summary_sources", "issues", "actions", "reviews", "validation_grade"):
            draft[key] = copy.deepcopy(previous[key])
        for key in ("no_actions_found", "little_on_record"):
            if key in previous["pipeline_state"]:
                draft["pipeline_state"][key] = previous["pipeline_state"][key]
        units = _already_good(previous, record)
    draft["pipeline_state"].update(
        complete=False,
        steps=steps,
        models=models,
        completed_units=units,
        verified_sources=[],
        rejected_sources=[],
        reference_sources=[],
        started_utc=_now(),
    )
    return draft, False


def _total_metrics(draft: Dict[str, Any], batch_id: str) -> None:
    metrics = draft["agent_metrics"]
    steps = metrics.get("steps", {}).values()
    metrics.update(
        batch_id=batch_id,
        cost_source="spend_ledger",
        cost_usd=round(sum(row["cost_usd"] for row in steps), 6),
        prompt_tokens=sum(row["prompt_tokens"] for row in steps),
        completion_tokens=sum(row["completion_tokens"] for row in steps),
        searches=sum(row["searches"] for row in steps),
    )


async def research_official(
    record: OfficialRecord,
    *,
    steps: Sequence[str],
    store: ResearchStore,
    guard: SpendGuard,
    baseline_race: Optional[Dict[str, Any]] = None,
    fresh: bool = False,
    models: Optional[Mapping[str, str]] = None,
    on_log: Optional[Callable[[str, str], None]] = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> RunResult:
    """Run *steps* for one official under *guard*. Saves a draft, never publishes.

    Raises only for bad arguments. A cap, a cancellation or a provider failure
    leaves a checkpoint and is reported in the result.
    """
    wanted = normalize_official_steps(steps)
    chosen = dict(models or official_models())
    if baseline_race is not None:
        find_baseline_candidate(record, baseline_race)
    draft, resumed = _starting_point(record, wanted, chosen, store, fresh)
    if not resumed and any(step in wanted for step in ("summary", "actions", "issues", "review")):
        # Reviews describe the text they read; new text needs new ones.
        draft.update(reviews=[], validation_grade=None)
    run = _Run(record, draft, steps=wanted, models=chosen, store=store, guard=guard, on_log=on_log, should_stop=should_stop)

    async def work() -> None:
        if baseline_race is not None and "issues" in wanted and "baseline" not in run.state:
            await _adopt_baseline(run, baseline_race)
            run.checkpoint()
        await run.execute()

    return await _finish(run, work)


async def review_document(
    record: OfficialRecord,
    document: Dict[str, Any],
    *,
    store: ResearchStore,
    guard: SpendGuard,
    on_log: Optional[Callable[[str, str], None]] = None,
) -> RunResult:
    """Review a finished document, whoever wrote it, and leave its research as it is."""
    public = OfficialResearchDocument.model_validate(public_document(document))
    if (public.slug, public.name, public.office_label) != (record.slug, record.name, record.office_label):
        raise ValueError(f"the document is not about {record.name}, {record.office_label}")
    draft = {**new_draft(record), **copy.deepcopy(document), "reviews": [], "validation_grade": None}
    draft["pipeline_state"] = {**(document.get("pipeline_state") or {}), "complete": False, "completed_units": []}
    draft["agent_metrics"] = copy.deepcopy(document.get("agent_metrics") or {})
    draft["agent_metrics"].get("steps", {}).pop("review", None)
    run = _Run(record, draft, steps=["review"], models=official_models(), store=store, guard=guard, on_log=on_log)
    return await _finish(run, run.execute)


async def _finish(run: _Run, work: Callable[[], Awaitable[None]]) -> RunResult:
    """Do *work* under the guard, then save the draft, or a checkpoint when it did not finish."""
    record, draft, guard = run.record, run.draft, run.guard
    if guard.slug != record.slug:
        raise ValueError(f"the spend guard is for {guard.slug}, not {record.slug}")
    status: Literal["completed", "stopped_at_cap", "cancelled", "failed"] = "completed"
    detail, error = "", None
    token = _cost_ctx.set({"prompt_tokens": 0, "completion_tokens": 0})
    try:
        with guard.active():
            await work()
        OfficialResearchDocument.model_validate(public_document(draft))
        run.state["complete"] = True
    except RunBudgetExceeded as exc:
        status, detail, error = "stopped_at_cap", str(exc), exc
    except ResearchCancelled as exc:
        status, detail, error = "cancelled", str(exc), exc
    except Exception as exc:  # noqa: BLE001 - one official's failure must not lose its paid work or end the batch
        status, detail, error = "failed", f"{type(exc).__name__}: {exc}", exc
        run.log("error", f"{record.name}: {detail}")
    finally:
        _cost_ctx.reset(token)
    _total_metrics(draft, guard.batch_id)
    if status == "completed":
        draft["updated_utc"] = _now()
        run.store.save_draft(record.slug, draft)
        run.store.delete_checkpoint(record.slug)
    else:
        run.checkpoint()
    spent = await asyncio.to_thread(guard.spent_usd)
    return RunResult(record.slug, status, draft, spent, detail, error)
