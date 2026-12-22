"""Prompts for researching one sitting official."""

from __future__ import annotations

from typing import Iterable, List

from shared.official_directory import OfficialRecord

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

{_SHARED_RULES}"""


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


def actions_prompt(record: OfficialRecord, subject_text: str, notes: Iterable[str]) -> str:
    kinds = (
        "notable rulings or opinions, court programs, administrative orders"
        if record.is_judge
        else "votes, orders, budgets, ordinances, programs, policies, lawsuits or investigations they led"
    )
    issue_rule = (
        "- issue: always null, because a ruling is not a position."
        if record.is_judge
        else "- issue: the canonical issue it belongs to, or null."
    )
    return f"""{subject_text}

Find what this official has actually done in this office: {kinds}.
Look at official records first (minutes, agendas, orders, vote records), then news.

Record them with save_actions, most important first, at most 8:
- title: what was done, in under 12 words.
- description: 1-2 plain sentences on what happened and what came of it. For a
  vote by a body, say how this official voted, and leave it out if you cannot tell.
- date: YYYY-MM-DD if a source gives the full date, otherwise null.
{issue_rule}
- sources: pages that describe this act.
If the record shows nothing after a few searches, call save_actions with an empty list.{_feedback(notes)}"""


def issue_prompt(record: OfficialRecord, subject_text: str, issue: str, notes: Iterable[str], prior: str = "") -> str:
    prior_text = f"\n\n2026 race research recorded this, but its sources could not be confirmed: {prior}" if prior else ""
    return f"""{subject_text}{prior_text}

Research what this official has done or said on ONE issue: {issue}.
Stay within the powers of their office. In order of weight:
1. What they did in this office: votes, orders, budgets, policies, lawsuits.
2. Their own words in an interview, meeting, statement or official page.
3. Positions from their campaign for this office.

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
