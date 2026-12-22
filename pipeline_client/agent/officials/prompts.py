"""Prompts for researching one sitting official."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping

from shared.models import CanonicalIssue
from shared.official_directory import OfficialRecord
from shared.official_research import OfficeKind, issues_in_scope
from shared.officials import OfficialOffice
from shared.state_officials import StateOfficeKind

from ..prompts import _SHARED_RULES

IDENTITY_RULES = """\
THE RIGHT PERSON — this matters more than finding something:
- Other people share this name. Use a page only if it names this person AND
  shows their office AND their place. Read the page before citing it.
- Every page you cite is checked for name, office and place. Pages that fail
  are thrown away together with the claims that rest on them.
- Never merge facts about two people. If you cannot tell who a page is about,
  do not use it."""

HONESTY_RULES = """\
LITTLE ON RECORD IS A RESULT:
- Many local officials have almost no published record. Then say so and stop
  after a few searches. Do not pad with a description of what the office does
  in general, or with facts about the place, the party or a predecessor.
- Never guess, and never infer a view from party, religion, employer, family
  or who appointed them.
- Leave out home addresses, family members, health and other private matters
  unless they are part of the official's public record in office."""

SOURCE_RULES = """\
EVERY FACT NEEDS ITS PAGE:
- List every page you took a fact from, and leave out any fact whose page you
  do not list. Naming a page in the text ("the campaign site says") is not enough.
- Say how they voted only if a page shows their own vote. Being present, or a
  result with no names, is not a vote: a unanimous result counts if they were there.
- Keep each fact exactly as the page has it: who sponsored what, in which
  chamber, for or against, passed or failed. For a tax, bond or proposal that
  was still to be decided, search for how it ended and say so.
- Cite a page only for what it could know: an article cannot support something
  that happened after it was published.
- For a law that people have challenged, search whether a court blocked, struck
  down or upheld it, and say so with the date. Do not present a blocked law as
  being in force.
- Do not state a reason or motive unless they gave it."""

JUDGE_RULES = """\
THIS PERSON IS A JUDGE:
- Judicial ethics rules limit what judges may say about issues. Report only
  background, appointments and elections, administrative work, and notable
  rulings.
- Describe a ruling by the case, the question and the outcome. Never say or
  hint that a ruling shows what the judge believes, supports or opposes, and
  never call a judge liberal, conservative, activist, tough or lenient."""

SYSTEM = f"""\
You are a nonpartisan researcher writing about ONE official who is in office
now. Use web_search and fetch_page, then record the result with the tool you
are given.

{IDENTITY_RULES}

{HONESTY_RULES}

{SOURCE_RULES}

{_SHARED_RULES}"""


_S = StateOfficeKind
_LEGISLATORS = (OfficialOffice.US_SENATE, OfficialOffice.US_HOUSE, _S.STATE_SENATE, _S.STATE_HOUSE)
_GOVERNING_BODIES = (_S.CITY_COUNCIL, _S.SCHOOL_BOARD, _S.COUNTY_LEGISLATOR)

#: Where the record of each office is usually found. Without these, cheap models
#: settle for biographies and miss the acts that matter most.
_RECORD_LEADS: Dict[OfficeKind, str] = {
    **dict.fromkeys(
        _LEGISLATORS,
        "roll-call votes and bills they sponsored, on the legislature's own site; name the bill number",
    ),
    **dict.fromkeys(
        _GOVERNING_BODIES,
        "meeting minutes with roll calls, above all split votes and measures they sponsored; also budgets and taxes",
    ),
    _S.SHERIFF: "jail crowding, expansion and deaths; ICE 287(g) agreements and detainers; deputy shootings; audits; budget requests",
    _S.MAYOR: "budget proposals, vetoes, executive orders, bond issues, housing and growth plans, disputes with the state",
    _S.COUNTY_EXECUTIVE: "budget proposals, vetoes, jail and road projects, federal relief money, planning and zoning, lawsuits",
    _S.PROSECUTOR: "charging decisions in major cases, reviews of police shootings, diversion programs, office policies",
    _S.CITY_ATTORNEY: "lawsuits the city brought or defended, and formal opinions to the council",
    _S.COUNTY_CLERK: "voting equipment, vote centers, election lawsuits, registration rules",
}

#: Search leads for issues that local offices act on under another name.
_LOCAL_ISSUE_LEADS: Dict[CanonicalIssue, str] = {
    CanonicalIssue.IMMIGRATION: "287(g), ICE detainer, sanctuary or welcoming-city policy, SCAAP",
    CanonicalIssue.CIVIL_RIGHTS_EQUALITY: "nondiscrimination ordinance, bias or use-of-force policy, diversity programs, lawsuits",
    CanonicalIssue.FIREARMS_SECOND_AMENDMENT: "Second Amendment sanctuary resolution, concealed carry, guns in public buildings",
    CanonicalIssue.ECONOMY: "budget, sales or property tax, bonds, employee pay, incentives for companies",
    CanonicalIssue.CLIMATE_ENERGY: "energy plan, solar, landfill, water, trees, data centers",
    CanonicalIssue.LOCAL_ISSUES: "housing, zoning, roads, police or jail, water and sewer",
    CanonicalIssue.EDUCATION: "millage, school closings and boundaries, teacher pay, vouchers, library books, phones",
}


def _record_leads(record: OfficialRecord) -> str:
    leads = "" if record.is_judge else _RECORD_LEADS.get(record.kind, "")
    return f"\nFor this office, look for: {leads}." if leads else ""


def issue_keywords(issue: str) -> List[str]:
    """Words to look for in minutes: the local names of the issue, without plural endings."""
    leads = _LOCAL_ISSUE_LEADS.get(CanonicalIssue(issue), issue)
    return [word.removesuffix("s") for word in re.split(r", | or ", leads)]


def _issue_leads(record: OfficialRecord, issue: str) -> str:
    if record.kind in _LEGISLATORS or record.level in ("federal", "state"):
        return ""
    leads = _LOCAL_ISSUE_LEADS.get(CanonicalIssue(issue), "")
    return f"\nIn local government this issue often goes by other names. Try the place name with: {leads}." if leads else ""


def system_prompt(record: OfficialRecord) -> str:
    return f"{SYSTEM}\n\n{JUDGE_RULES}" if record.is_judge else SYSTEM


def subject(record: OfficialRecord, verified_urls: Iterable[str]) -> str:
    """Who the research is about, from the directory rather than the model."""
    lines: List[str] = [f"Official: {record.name}", f"Office: {record.office_label}"]
    if record.aliases:
        lines.append(f"Also written: {', '.join(record.aliases)}")
    if record.party:
        lines.append(f"Party: {record.party}")
    if record.in_office_since:
        lines.append(f"In this office since: {record.in_office_since}")
    for label, url in (("Official's website", record.website), ("Government website", record.place_website)):
        if url:
            lines.append(f"{label}: {url}")
    urls = list(verified_urls)
    if urls:
        lines.append("Pages already confirmed to be about this person: " + ", ".join(urls))
    return "\n".join(lines)


def _feedback(notes: Iterable[str]) -> str:
    listed = "\n".join(f"- {note}" for note in notes)
    return f"\n\nAn earlier attempt had these problems. Fix them:\n{listed}" if listed else ""


def summary_prompt(record: OfficialRecord, subject_text: str, notes: Iterable[str], prior: str = "") -> str:
    prior_text = (
        f"\n\nA profile written when they ran in 2026 said (check it, and leave out campaign news):\n{prior}" if prior else ""
    )
    return f"""{subject_text}{prior_text}

Write a short profile of this official with save_summary:
- 2 to 5 sentences: who they are, how they came to this office, their earlier
  public work, and what they have worked on in this office.
- Leave out polls, attack lines and single news-cycle items. Mention a
  controversy only if it is major and lasting, in neutral words, with their response.
- Set little_on_record to true when you found little beyond their name, office
  and term, and keep the text to what you did find.
- sources: every page the text rests on.{_feedback(notes)}"""


def actions_prompt(record: OfficialRecord, subject_text: str, notes: Iterable[str], minutes: str = "") -> str:
    kinds = (
        "notable rulings or opinions, court programs, administrative orders"
        if record.is_judge
        else "votes, orders, budgets, ordinances, programs, policies, lawsuits or investigations they led"
    )
    issue_rule = (
        "- issue: always null, because a ruling is not a position."
        if record.is_judge
        else f"- issue: one of {', '.join(issue.value for issue in issues_in_scope(record.office, record.branch))}, or null."
    )
    return f"""{subject_text}{_minutes(minutes)}

Find what this official has actually done in this office: {kinds}.
Look at official records first (minutes, agendas, orders, vote records), then news.{_record_leads(record)}

Record them with save_actions, most important first, at most 8:
- title: what they themselves did, in under 12 words. Do not credit them with a
  body's decision or with something done before they took office.
- description: 1-2 plain sentences on what happened and what came of it. For a
  vote by a body, say how this official voted, and leave it out if you cannot tell.
- date: YYYY-MM-DD if a source gives the full date, otherwise null.
{issue_rule}
- sources: pages that describe this act.
If the record shows nothing after a few searches, call save_actions with an empty list.{_feedback(notes)}"""


def _minutes(excerpts: str) -> str:
    if not excerpts:
        return ""
    return (
        "\n\nFrom the official minutes (item -> what this member did). These are reliable: cite the minutes page in "
        "brackets, and put the item in plain words. Prefer matters of public interest over routine business:\n" + excerpts
    )


def _established(actions: Iterable[Mapping[str, Any]]) -> str:
    """What the actions step recorded, so an issue neither misses nor contradicts it."""
    lines = [
        f"- {action['title']} ({action.get('date') or 'no date'}): {action['description']} "
        f"[{', '.join(source['url'] for source in action['sources'])}]"
        for action in actions
    ]
    if not lines:
        return ""
    return (
        "\n\nAlready established about this official. Use what fits this issue, with its page as a source, "
        "and do not contradict it:\n" + "\n".join(lines)
    )


def issue_prompt(
    record: OfficialRecord,
    subject_text: str,
    issue: str,
    notes: Iterable[str],
    prior: str = "",
    actions: Iterable[Mapping[str, Any]] = (),
    minutes: str = "",
) -> str:
    prior_text = f"\n\n2026 race research recorded this, but its sources could not be confirmed: {prior}" if prior else ""
    return f"""{subject_text}{prior_text}{_established(actions)}{_minutes(minutes)}

Research what this official has done or said on ONE issue: {issue}.
Stay within the powers of their office. In order of weight:
1. What they did in this office: votes, orders, budgets, policies, lawsuits.
2. Their own words in an interview, meeting, statement or official page.
3. Positions from their campaign for this office.{_issue_leads(record, issue)}

Make at least two searches. Then call set_issue_stance once with
candidate_name "{record.name}", issue "{issue}" and:
- stance: 1-2 factual sentences on what they did or said.
- confidence: "high" with several sources, "medium" with one good source.
- sources: the pages it rests on.
If nothing attributable to them turns up, set stance to exactly
"No public position found", confidence "low" and sources [].{_feedback(notes)}"""


REVIEW_SYSTEM = """\
You review a short research profile of one official who is in office now. It was
written from pages fetched from the web, and each cited page was checked to name
this person, their office and their place.

- The cited sources outrank your training data, which may be out of date or
  about someone else with the same name. If you cannot verify a sourced claim,
  that is "info", never "warning".
- "error": the text is about a different person, contradicts itself, contains
  placeholder text, is clearly partisan, or infers a view nobody reported.
- "warning": loaded or one-sided wording, a claim with no source, padding that
  says nothing about this person, or a claim outside the powers of the office.
- A thin profile of a local official that says plainly that little is on record
  is complete and correct. "No public position found" after a recorded search is
  complete too. Never lower the score for either."""

_REVIEW_JUDGE = """\
This official is a judge. Any statement of what the judge believes, supports or
opposes on a political issue is an "error", even with a source, unless it quotes
the judge's own words. Describing a ruling's outcome is fine."""


def review_prompts(record: OfficialRecord, profile_json: str, *, max_flags: int) -> tuple[str, str]:
    """(system, user) for the review panel."""
    user = f"""{subject(record, [])}

Profile:
{profile_json}

Check that it is about this person in this office, that the wording is neutral,
that claims have sources, and that nothing is padded or inferred.
{_REVIEW_JUDGE if record.is_judge else ""}
Score: 90-100 accurate, sourced and neutral, however short; 80-89 minor issues
only; 60-79 repeated warnings; below 60 any wrong-person text, bias or invention.
Any "error" means a score below 80.

Reply with one JSON object and nothing else, at most {max_flags} flags, each
concern and suggestion under 40 words, the summary under 100 words:
{{
  "verdict": "approved|needs_revision|flagged",
  "score": <integer 0-100>,
  "summary": "<specific assessment>",
  "flags": [
    {{"field": "<summary | actions[N] | issues.<Issue>>", "concern": "...", "suggestion": "...", "severity": "info|warning|error"}}
  ]
}}"""
    return REVIEW_SYSTEM, user
