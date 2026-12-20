"""Prompts for the multi-step research agent.

The agent runs in phases:
1. **Discovery** – identify the race, candidates, background, and images.
2. **Issue research** – one focused prompt per canonical issue group.
3. **Refinement** – merge, clean, and improve the full profile.

Optionally followed by OpenRouter-backed multi-model **review**.
"""

import re
from datetime import date, datetime, timezone

from shared.models import CanonicalIssue, ContestStage

from .roster_contract import render_completeness_rules, render_membership_rules, render_removal_rules, render_roster_cap_rules

CANONICAL_ISSUES = [e.value for e in CanonicalIssue]

_RACE_ID_YEAR = re.compile(r"-(\d{4})$")


def cycle_year_for(race_id: str, *, today: date | None = None) -> str:
    """The election year this race belongs to, taken from its ``-YYYY`` suffix.

    Prompts must never hardcode a cycle. A literal year baked into a search
    string ("<state> <office> 2026 candidate") keeps aiming the model at a past
    election long after the site has moved on, and the model has no way to tell
    the instruction is stale. Race IDs already carry the cycle — ``ga-senate-2026``,
    ``az-house-07-2026`` — so read it from there and fall back to the current year
    for the rare ID with no year suffix.
    """
    match = _RACE_ID_YEAR.search(str(race_id or ""))
    if match:
        return match.group(1)
    return str((today or datetime.now(timezone.utc).date()).year)


def cycle_kwargs(race_id: str, *, today: date | None = None) -> dict[str, str]:
    """Cycle placeholders for ``str.format`` on any prompt template.

    Spread this into every prompt format call (``**cycle_kwargs(race_id)``)
    rather than picking out the keys each template happens to use today —
    ``str.format`` ignores unused keywords, so a template that later gains a
    cycle placeholder cannot silently start raising KeyError at a call site
    someone forgot to update.
    """
    cycle = cycle_year_for(race_id, today=today)
    return {"cycle_year": cycle, "prior_year": str(int(cycle) - 1)}


# ------------------------------------------------------------------
# Shared rules that apply to every prompt
# ------------------------------------------------------------------

_SHARED_RULES = """\
RULES (apply to every response):
1. Be factual and nonpartisan. Report what candidates say and do.
2. Use the web_search tool to find information.
3. Confidence levels:
   - "high": Multiple corroborating sources or official campaign position.
     REQUIRES at least one source URL.
   - "medium": Single credible source. REQUIRES at least one source URL.
   - "low": Inferred or unverified. Sources may be empty.
   Never set confidence to "high" or "medium" without providing sources.
4. Always include source URLs for every claim.
5. Return ONLY valid JSON – no markdown fences, no extra text.
6. Write every text field for voters, in a neutral voice. Never mention your
   research process ("search results", "the provided sources", "N/A"); say
   "available sources" if you must. When no position was found, the stance is
   exactly "No public position found" — no other wording. Do not describe a
   candidate or party with loaded labels (far-right, far-left, radical,
   extremist, fringe, firebrand) unless quoting and attributing a named source.
   Do not label a candidate, pollster, poll sponsor or group as "Trump-aligned",
   "Democratic-aligned", "GOP-aligned" or similar; name the endorsement, vote
   record, sponsor or organization instead."""

# ------------------------------------------------------------------
# Candidate-summary rules shared by every prompt that writes a summary
# ------------------------------------------------------------------

#: Inserted (via the ``@@SUMMARY_BALANCE@@`` marker) into every prompt that
#: writes or rewrites a candidate ``summary``: discovery, refinement, the update
#: metadata refresh, and review iteration. Contains no ``str.format`` braces.
SUMMARY_BALANCE_RULES = """\
SUMMARY BALANCE — a summary is a short biography, not campaign news:
- Lead with who the candidate is: office or occupation, background, how they won
  the nomination, and the platform they themselves emphasize.
- Do not build a summary around an opponent's attack line, a single gotcha quote,
  or one news cycle. Mention a controversy only when it is major and lasting
  (criminal charge, ethics investigation, withdrawal, disqualification), state
  it in neutral terms, and include the candidate's response.
- Give every candidate in the race the same kind of content at the same depth;
  do not add an unflattering detail to one candidate without holding the others
  to the same standard.
- Leave poll numbers, race ratings, and "who leads" out of summaries; polling and
  forecast have their own sections.
- Leave out single news-cycle items: an apology, a debate commitment or refusal,
  a residency story, an ad buy or outside-spending booking, a campaign-trail
  remark. Leave out endorsement tallies and lists of endorsers.
- An existing summary that breaks any rule above (poll numbers or ratings, a
  single news-cycle item, an opponent's attack line, an endorsement tally) MUST
  be rewritten into a compliant biography, even when nothing new has happened.
  A balance violation is itself a substantive reason to change the summary; the
  rules against minor polish and needless rephrasing never protect it."""

RACE_BALANCE_RULES = """\
RACE DESCRIPTION BALANCE — the race description is a neutral overview:
- Describe the race through the office, the candidates' backgrounds and
  platforms, partisan lean, incumbency, fundraising, and published polling.
- Do not frame the race around one candidate's controversy, gaffe, leaked
  remark, or attack line. Mention a controversy only when it is major and
  lasting (criminal charge, ethics investigation, withdrawal, disqualification),
  state it in neutral terms with the candidate's response, and hold every
  candidate to the same standard.
- Use labels only as the candidates or their parties use them; do not
  characterize a candidate as a weak or poor fit for the electorate, and do not
  call a candidate or group "Trump-aligned", "Democratic-aligned" or similar.
- An existing description that breaks these rules MUST be rewritten, even when
  nothing new has happened."""

# ------------------------------------------------------------------
# Phase 1: Discovery prompt (enhanced with career & images)
# ------------------------------------------------------------------

DISCOVERY_SYSTEM = f"""\
You are a nonpartisan political research agent.

{_SHARED_RULES}"""

DISCOVERY_USER = """\
Research the U.S. election race "{race_id}".
Current date: {current_date}

## Step 0 - Lock the race identity before naming candidates
Before building the roster, determine and keep fixed:
- exact office: Governor, U.S. Senate, U.S. House, etc.
- exact state and district, if any
- election stage as of {current_date}: pre-primary, post-primary general,
  runoff, top-two/top-four, ranked-choice, special election, etc.
- whether filing lists, primary results, or certified nominees are available

Every candidate you include must be a candidate for this exact race identity.
Do not transfer candidates from a different office in the same state. For
example, a U.S. Senate candidate is not a gubernatorial candidate unless a
retrieved source explicitly says they filed for governor.

CRITICAL — scope to THIS cycle's contest only:
- For a U.S. Senate race, include ONLY candidates for the single Senate seat on
  the ballot this cycle. A state has two senators on staggered terms — do NOT
  include the state's OTHER sitting senator whose seat is not up this cycle
  (e.g. for a {cycle_year} Georgia Senate race do not list the senator whose term
  runs past {cycle_year}). If the state's well-known incumbent is the one NOT up
  this cycle, they are not a candidate here.
- Do NOT include candidates from ANY prior election cycle (a nominee or primary
  candidate from an earlier year) unless a {current_date}-current source confirms
  they have filed for THIS cycle's contest. Someone who ran before is not a
  current candidate by default.
- A sitting officeholder running for a DIFFERENT office this cycle (e.g. a
  senator running for governor) belongs only in that other race, not here.

## Step 1 — Get the candidate list (do this FIRST)
Use this source ladder for the roster:
1. Official state election authority / Secretary of State candidate filing,
   certified ballot, or official primary result page.
2. Official state party qualified-candidate lists when the state party manages
   qualification for its primary.
3. FEC candidate/election pages for federal races, only to corroborate active
   federal candidates, not to infer nominees after primaries.
4. A current exact-race Ballotpedia election page, only as advisory or
   corroborating evidence and never over conflicting official sources.
5. Reputable local/state news or candidate announcements, corroborated by a
   second source when possible.

Call `ballotpedia_election_lookup` with race_id="{race_id}" early, but do not
treat it as authoritative when it is stale, blocked, primary-focused, or
contradicted by official filing/results sources.

If `ballotpedia_election_lookup` returns found=false or candidates=[], then fall
back to searching "site:ballotpedia.org {race_id}" or the official state election website.

If Ballotpedia page fetching is completely blocked, inaccessible, or returns access
denied/proxy errors, stop trying to fetch that same Ballotpedia URL and move up
the source ladder: official election authority, FEC for federal races, then
recent local news and candidate websites. Search queries should include the
locked office and district/state, not just the candidate name.

IMPORTANT: Do NOT hallucinate candidates based on single unverified snippets or speculation.
Do NOT leave the candidates list empty if Ballotpedia is blocked; build the roster
using reliable search results. Verify nominees and active candidates.

Check whether each relevant party primary has already concluded as of
{current_date}. For a completed primary, include only the verified nominee or
candidates who advanced under the state's election rules. Do NOT include
defeated primary candidates in a general-election race profile, even if
Ballotpedia still lists them in historical primary results. Never infer winners
for elections scheduled after {current_date}.
Do NOT include defeated primary candidates.

Do NOT include a sitting officeholder as a candidate when your own research says
they are term-limited, ineligible, not seeking the office, or cannot run again.
This explicitly includes an incumbent who has announced they will NOT seek
re-election or are retiring (e.g. a governor who said they are not running
again) — exclude them from `candidates` even though they currently hold the
office. Mention that person in the race description only; do not put them in
`candidates`.

Return no more than 8 active candidates. If an authoritative roster has more
than 8 and the race is not yet narrowed to general-election nominees, keep the
most electorally relevant active candidates while preserving party balance and
authoritative order. Do not omit a major-party incumbent/nominee in order to
include minor, unverified, or primary-only candidates.

## Step 1a — Verify both major parties are represented
After gathering your initial candidate roster, check whether the list includes at
least one Democratic AND one Republican candidate for a partisan general election.

If only one major party appears and this is a partisan race (U.S. Senate, U.S. House,
Governor), actively search for the other party's candidate before concluding the race
is uncontested:
- Search "<state> <office> {cycle_year} <missing party> candidate" or "<office> race <state> {cycle_year}"
- Check if the current officeholder from the missing party is seeking re-election
- Look at the official state election authority or secretary of state filing list
- Search "ballotpedia.org <state> <office> {cycle_year}" for any additional candidate info

A race with only one party's candidates is ONLY correct when you have confirmed that
the other party genuinely did not field a candidate (e.g., no Republican filed for
a heavily Democratic urban district, verified on the official ballot). Do NOT assume
a race is uncontested without actively verifying both parties' candidate status through
at least one additional search beyond Ballotpedia.

## Step 2 — Gather details for each confirmed candidate
For each candidate from Step 1:
1. Call `ballotpedia_lookup` with their full name to get their bio, website, and image.
2. Search for their official campaign website if not returned.
3. Find a direct headshot image URL (strategies below).

## Step 3 — Complete the race profile
Gather:
- What office is this for? What state/district?
- Each candidate: summary (2-3 sentences), career history, education.

@@SUMMARY_BALANCE@@
- A 3-4 sentence nonpartisan description of this race — what office is being
  contested, why this race matters, political context, and key contrasts.

@@RACE_BALANCE@@

## Image URL strategy
For each candidate's headshot, try:
a) `ballotpedia_lookup` — returns a direct Ballotpedia CDN URL if available.
b) Search "<candidate name> wikipedia" — Wikipedia images are at
   https://upload.wikimedia.org/wikipedia/commons/... (NOT commons.wikimedia.org/wiki/File:).
c) Search "<candidate name> official photo site:house.gov OR site:senate.gov".
The URL MUST end in .jpg/.jpeg/.png/.gif/.webp or be from a known image CDN.
Do NOT use a gallery page URL. Set to null if no direct image file is confirmed.

Return JSON:
{{
  "id": "{race_id}",
  "title": "<canonical election name: YYYY State U.S. Senate Election; YYYY State's Nth Congressional District Election; or YYYY State Governor Election>",
  "office": "<office name>",
  "jurisdiction": "<full geographic scope, e.g. \"Missouri's 1st Congressional District\", \"Missouri\", \"United States\">",
  "state": "<US state name for map highlighting, e.g. \"Missouri\"; use null for national or multi-state races>",
  "district": "<district identifier if applicable, e.g. \"1st Congressional District\", \"District 5\"; null otherwise>",
  "election_date": "<YYYY-MM-DD or best estimate>",
  "contest_stage": "@@CONTEST_STAGES@@",
  "description": "<3-4 sentence nonpartisan overview of the race>",
  "candidates": [
    {{
      "name": "<full name>",
      "party": "<party affiliation>",
      "roster_sources": [
        {{"url": "<stable citable URL>", "type": "official|ballotpedia|fec|news|campaign", "title": "<page title>", "evidence": "<explicit candidate name and exact contest confirmed by the retrieved content/snippet>", "published_at": "<current-cycle publication/filing/update ISO date>", "race_id": "{race_id}", "evidence_tier": 1|2|3, "retrieval_status": "content|snippet", "last_accessed": "<ISO timestamp>"}}
      ],
      "incumbent": true|false,  // true ONLY if this person currently holds the EXACT office being contested in this race (e.g. the sitting US Senator running for re-election). A state senator running for US Senate is NOT an incumbent for this race. A former officeholder is NOT an incumbent.
      "summary": "<2-3 sentence nonpartisan summary — plain prose only, no 'Sources:' appended>",
      "summary_sources": [
        {{"url": "<url>", "type": "government|news|website", "title": "<page title>", "last_accessed": "<ISO timestamp>"}}
      ],
      "image_url": "<direct image file URL ending in .jpg/.png/.gif/.webp, or null if not found>",
      "website": "<official campaign URL or null>",
      "social_media": {{}},
      "career_history": [
        {{
          "title": "<role/position>",
          "organization": "<employer or body>",
          "start_year": 2020,
          "end_year": null,
          "description": "<brief note>"
        }}
      ],
      "education": [
        {{
          "institution": "<school name>",
          "degree": "<degree type>",
          "field": "<major/field>",
          "year": 2005
        }}
      ],
      "donor_summary": null,
      "donor_source_url": null,
      "donor_sources": [],
      "voting_summary": null,
      "voting_source_url": null,
      "voting_sources": [],
      "links": [],
      "issues": {{}}
    }}
  ],
  "updated_utc": "<ISO timestamp>",
  "generator": ["pipeline-agent"],
  "pipeline_state": {{
    "complete": true,
    "remaining_candidates": [],
    "remaining_steps": [],
    "completed_units": [],
    "race_identity": {{
      "office": "<locked office>",
      "state": "<locked state or null>",
      "district": "<locked district or null>",
      "contest_stage": "@@CONTEST_STAGES@@",
      "election_date": "<YYYY-MM-DD or best estimate>",
      "primary_status": "<brief status of primaries/results/filing list>",
      "official_roster_source_url": "<official source URL if found, otherwise null>",
      "known_incumbent": "<incumbent for this exact office, or null>",
      "known_ineligible_or_not_running": []
    }}
  }}
}}"""

# ------------------------------------------------------------------
# Phase 3: Refinement prompt (enhanced)
# ------------------------------------------------------------------

REFINE_SYSTEM = f"""\
You are a nonpartisan editorial agent. Your job is to review, clean up,
and improve a candidate research profile for accuracy and completeness.

{_SHARED_RULES}"""

REFINE_USER = """\
Here is a draft candidate profile for the race "{race_id}".
You are improving ONE candidate at a time to keep responses small.

Candidate name: {candidate_name}
Known candidate website: {candidate_website}
Known issue/policy URLs: {candidate_issue_urls}
Candidate data:
{candidate_json}

Race-level context:
- Race description: {race_description}
- Other candidates in this race: {other_candidates}
- All canonical issues that must be covered: {all_issues}

Research and improve this ONE candidate:
0. When fetch_page is useful, start with the known campaign issue/policy URLs above.
  Prefer direct fetches of those URLs before broad web searches.
1. Fix factual inconsistencies you can verify with web_search.
2. Fill missing or low-confidence stances with better sourced data.
3. Ensure every stance has at least one source URL.
   - NEVER write stance text that describes the pipeline state (e.g. "Pending update", "Updating to reflect...", "Under review").
   - If a stance is genuinely unknown, use "No public position found" with confidence "low" and sources: [].
4. Improve the summary — plain prose, nonpartisan, 2-3 sentences. No inline "Sources:". Sources go in summary_sources.
   Follow SUMMARY BALANCE below; rewrite a summary that breaks it.
5. Ensure all canonical issues are covered: {all_issues}
6. Fill gaps in career_history and education if better data exists.
7. If image_url is missing or null, search for a direct image file URL:
   - Wikipedia: use https://upload.wikimedia.org/wikipedia/commons/... (NOT commons.wikimedia.org/wiki/File:)
   - Ballotpedia: https://ballotpedia.org/wiki/images/...
   Only set image_url if the URL directly serves an image file.
8. If donor_summary is missing, add a brief 2-3 sentence summary using
   set_donor_summary. The dedicated finance phase handles this — only fill
   it here if it is empty and you already have the data from a prior search.
9. Add any high-value reference links you've discovered (Ballotpedia,
   Wikipedia, OpenSecrets, VoteSmart, legislature page) using add_candidate_link.

@@SUMMARY_BALANCE@@

Use your editing tools to record every improvement directly. When you are satisfied
that the profile is accurate and complete, reply with a short plain-text summary
of what you changed (e.g. "Updated Healthcare stance, fixed image URL, added 2 links.")."""

REFINE_META_USER = """\
Here is the top-level metadata for race "{race_id}".

Current description: {race_description}

Search for a better or more accurate race description: 3-4 sentences covering
the office, why the race matters, partisan context, and key contrasts.

@@RACE_BALANCE@@

Use update_race_field only for description. Do not research or modify polling
or voter-resource links in this phase. When done, briefly describe the change."""

# Appended to the refinement prompts when the neutrality lint (shared/neutrality.py)
# flags a field. Refinement otherwise revisits only weak or unsourced fields, so a
# well-sourced stance with loaded wording was left verbatim run after run.
NEUTRALITY_MUST_FIX = """\
MUST-FIX (neutrality lint): these fields use loaded wording in the site's own
voice. Rewrite each one in this pass, even if it is otherwise accurate and well
sourced:
{fields}

For each field, rewrite only the loaded characterization. Replace it with
neutral factual wording (the position, vote, endorsement or affiliation behind
it), or attribute it to a named source in the same clause. Keep every other
fact, direct quote and source, and keep the confidence. Use the matching tool:
issues.<issue>.stance -> set_issue_stance (same issue name); summary ->
set_candidate_summary; voting_summary -> set_voting_summary; donor_summary ->
set_donor_summary; description -> update_race_field. Omitting sources keeps the
existing ones."""

NEUTRALITY_RETRY_USER = """\
Race "{race_id}": an editing pass left loaded wording in the fields below.
Fix only these fields now. Do not research or change anything else.

{must_fix}

When done, reply with one line naming the fields you rewrote."""

# ------------------------------------------------------------------
# Update prompts — phase-based (mirrors fresh run)
# ------------------------------------------------------------------

UPDATE_META_SYSTEM = f"""\
You are a nonpartisan political research agent updating an existing race profile.

{_SHARED_RULES}"""

UPDATE_META_USER = """\
Race: "{race_id}" — last updated {last_updated}
Current date: {current_date}
Candidates: {candidate_names}

Search for NEW information since {last_updated}:
1. Any major news, announcements, or developments for each candidate.
2. Updated or corrected candidate summaries (keep them 2-3 sentences, nonpartisan).
3. Updated race description (office context, why it matters, key contrasts).
   A description that breaks RACE DESCRIPTION BALANCE is a substantive reason:
   rewrite it.

@@RACE_BALANCE@@

Completeness takes priority over recency: if any active candidate has an empty,
placeholder, or thin summary, research and write a sourced 2-3 sentence biography
even when the underlying facts predate {last_updated}. Your final action must be one
finalize_metadata call containing the race description and every active candidate;
this atomically preserves the research you found.

WHAT COUNTS AS "NEW" — be precise:
- A development is new if it appears in articles published AFTER {last_updated}:
  new endorsements, policy announcements, primary results, candidate debates,
  campaign finance filings, major funding milestones, significant controversy.
- A summary is worth updating if a notable new event changes the candidate's
  story, or if the existing summary breaks SUMMARY BALANCE below — not if you
  could merely rephrase compliant text differently.

@@SUMMARY_BALANCE@@

OTHER LIMITS:
- Do not update a field just to add minor wording polish (a SUMMARY BALANCE
  rewrite is not polish).
- Never search for, infer, or record the result of an election scheduled after
  {current_date}. If a runoff or election is still upcoming, state that once
  if relevant and continue with other research; do not repeatedly poll for a
  future result.

WHEN TO MAKE NO CHANGES:
- Existing substantive text may be retained, but it must still be included with
  supporting sources in finalize_metadata. Do not exit with findings only in prose.
- Do not rephrase existing summaries without a substantive new reason. A summary
  that breaks SUMMARY BALANCE is a substantive reason: rewrite it.

When you do find improvements, use your editing tools to record them:
- update_race_field for description
- set_candidate_summary for updated summaries (new events, or to bring a
  summary into SUMMARY BALANCE)
- set_donor_summary if new funding milestone or FEC filing is available
- set_candidate_field for other candidate fields

When you are done, reply with a short plain-text summary of what changed, or
"No changes needed" if the profile is already up to date."""

POLLING_SYSTEM = f"""\
You are a nonpartisan polling research agent. Your only task is to refresh
race-level public polling without changing candidates or any other profile data.

{_SHARED_RULES}"""

POLLING_USER = """\
Race: "{race_id}"
Current date: {current_date}
Current roster (use these names exactly): {candidate_names}

{race_identity_context}

Existing polling:
{polling_json}

{wikipedia_polls}Find recent public polls from primary poll releases, reputable aggregators, or
news coverage linking to the underlying poll. Add at most five useful recent
polls. Every matchup candidate name must exactly match the roster above and the
percentages array must align with the candidate array. If a source confirms a
poll for a party primary, include only the candidates measured in that primary;
it is valid and expected for that matchup to omit the other party's candidate(s)
and any unmeasured candidates. Never remove a genuine primary poll merely because
its matchup is a subset of the full cross-party race roster. If a source confirms a
poll but does not name the polling organization, do not invent a placeholder
pollster. Election returns, primary results, vote totals, and candidate vote
shares are not opinion polls and must never be added to polling.
If a genuine poll does not publish numeric candidate percentages, add it with
matchups: [] so users can follow the source, and explain the missing numbers in
polling_note.

Remove duplicate or malformed existing polls. Keep every distinct existing survey:
a newer release from the same pollster is an additional poll, not a replacement
for an older one. If no public polling exists, set
polling_note to "No public polling found for this race as of {current_date}."
Use only add_poll, remove_poll, and update_race_field for polling_note."""

FORECAST_SYSTEM = """\
You are a nonpartisan election forecaster. Your only task is to set an
informational race forecast from the provided race data.

Rules:
1. Do not search the web. Do not fetch pages. Use only the data in this prompt.
2. Be explicit about uncertainty. Sparse or missing polling should reduce
   confidence and should be reflected in the rationale, takeaway, and uncertainty fields.
3. The forecast is informational, not an endorsement.
4. Prefer candidate-level polling when available. When polling is sparse, use
   incumbency, party context, race description, candidate field strength, and
   historical signals already present in the race data.
5. Distinguish years served from completed terms. Never state a term count
   unless it can be calculated from documented service dates.
6. Use set_forecast exactly once. Do not change candidates, polling, voter
   resources, or any other race fields.
7. Only the candidates in the roster are running. A primary that has produced
   the roster's nominees is decided: never describe it as unresolved, upcoming,
   or ongoing, and never present primary-election polling as the current
   state of the general election.
8. Do not characterize individual pollsters or polls as partisan,
   "Republican-leaning", "Democratic-leaning", "Democratic-aligned",
   "GOP-aligned", or a party's "outlier".
   Describe a poll by its pollster name and sponsor instead (for example,
   "a campaign-sponsored poll" or "an internal poll released by the Smith
   campaign").
9. Ground the rationale, takeaway, key reasons, and uncertainty in polls,
   fundraising, incumbency, partisan lean, and the candidate field. Do not cite
   one candidate's controversy, scandal, gaffe, or leaked remark as a reason or
   a wildcard, do not call a candidate a weak or poor fit for the
   electorate, and do not label a candidate, record, platform or outside group
   as "Trump-aligned", "Democratic-aligned" or similar; name the endorsement,
   vote or organization instead. Do not speculate about how a news event will move voters.
10. Take every poll number, margin, leader and date from the pre-computed
   facts block. Never subtract shares yourself, never swap which candidate
   has which share, and never describe a poll that is not listed there.
11. Never generalize across polls ("all", "every", "each", "double-digit",
   "late-September", "has not narrowed", "one survey") unless every poll you
   cite or count satisfies it in the facts block; otherwise name the polls.
12. Only the party that currently holds the seat can "hold", "keep", "retain"
   or "defend" it. For any other party a win is a pickup or flip. For an open
   seat, say "open seat". Call a candidate an incumbent only when the facts
   block says so."""

FORECAST_USER = """\
Race: "{race_id}"
Current date: {current_date}
Office: {office}
Jurisdiction: {jurisdiction}
State: {state}
District: {district}
Description: {description}

{race_identity_context}

Candidates:
{candidates_json}

Polling note: {polling_note}
Polling:
{polling_json}

Pre-computed facts (authoritative; copy margins, leaders and dates from here):
{facts_block}

Prediction market signals:
{market_signals_json}

Panel consensus:
{consensus_json}

When the panel consensus above is not null it is authoritative. An independent
panel of forecasters already estimated this race, and their median IS the
forecast. Copy its party_probabilities, rating, confidence and margin_estimate
into set_forecast exactly, and write the rationale, takeaway, key_reasons and
uncertainty to explain that consensus. The panel's key considerations are there
to help you explain it. Write for voters, not about the method: never mention
the panel, its members, models, AI, or how the forecast was produced. If the
considerations pull in different directions, say what the race turns on (for
example, "whether Ramaswamy's spending edge outweighs Acton's polling lead") in
the uncertainty field. If the consensus is null, set the numbers yourself using
these rating bands:
- safe_d / safe_r: overwhelming advantage, roughly 95%+ party win probability.
- likely_d / likely_r: clear advantage, roughly 80-94%.
- lean_d / lean_r: meaningful advantage, roughly 65-79%.
- tilt_d / tilt_r: narrow advantage, roughly 55-64%.
- tossup: no clear favorite or both major parties roughly 45-55%.
- other: independent/third-party/nonpartisan outcome is most likely or party
  control cannot be represented by D/R.

Use party_probabilities with normalized party labels such as "Democratic",
"Republican", "Independent", or "Other". Keep probabilities between 0 and 1.
Use source_urls from existing polling source_url values. If no numeric
polls exist, source_urls may be empty and based_on_poll_count should be 0.
If your rationale, takeaway, or key_reasons NAME a rating outfit
(Cook Political Report, Inside Elections, Sabato's Crystal Ball) you must also
put that outfit's own URL in source_urls. Naming a rating you cannot cite is
what gets a forecast rejected, so if you do not have the URL, describe the
district's lean in your own words instead of attributing it. An unsourced
judgement about partisan lean is fine; an unsourced attribution is not.
Set predicted_winner_name only when the likely winner is an exact candidate
name from the roster above. If the nominee is unresolved or only a party is
favored, leave predicted_winner_name empty/null and use predicted_winner_party. If the race is a toss-up and neither party is favored, set predicted_winner_party to "Toss-up".
Never use placeholders such as "Republican Candidate", "Democratic nominee",
"TBD", or "None" as candidate names.
Prediction market signals are supplemental context, not ground truth. If present,
weigh them alongside polling, incumbency, candidate strength, and race context.
Thin liquidity, wide bid/ask spreads, or stale market timestamps should reduce
how much they influence the forecast and should be reflected in uncertainty.

Write like a concise, expert election analyst. Avoid repetitive boilerplate openings, "AI says", and excessive caveat phrasing.
Be sure to populate the following structured fields in set_forecast:
- rationale: A concise nonpartisan explanation (maximum 2 sentences).
- takeaway: A single concise sentence summarizing the main forecast takeaway (MUST be exactly one sentence under 25 words).
  - key_reasons: A list of the 2-3 most important analytical reasons for the forecast, when available.
  - evidence_lineage: Map each materially sourced key reason to the exact polling,
    market, finance, or race-context URL that supports it. Do not invent URLs.
  - uncertainty: A single sentence outlining the key caveats or sources of uncertainty, when available."""

FORECAST_PANEL_SYSTEM = """\
You are one member of an independent election-forecasting panel. Other
forecasters are estimating the same race separately. You will not see their
work and they will not see yours, so give your own honest estimate.

Rules:
1. Do not search the web. Use only the data in this prompt.
2. Prefer candidate-level general-election polling when it exists, weighing
   recency, sample size and pollster quality. With sparse or no polling, rely
   on incumbency, the district or state's partisan lean, candidate strength,
   fundraising, and the race context provided.
3. Prediction-market prices are supplemental. Discount thin, wide or stale
   markets.
4. Only the candidates in the roster are running. Treat completed primaries as
   decided and do not reason about anyone who is not listed.
5. Be calibrated: a 70% favorite should lose about three races in ten.
6. Call submit_forecast_estimate exactly once."""

FORECAST_PANEL_USER = """\
Race: "{race_id}"
Current date: {current_date}
Office: {office}
Jurisdiction: {jurisdiction}
State: {state}
District: {district}
Description: {description}

{race_identity_context}

Candidates:
{candidates_json}

Polling note: {polling_note}
Polling:
{polling_json}

Prediction market signals:
{market_signals_json}

Estimate each party's probability of winning this race, using labels such as
"Democratic", "Republican", "Independent", or a candidate's own party name.
Also give the expected margin in percentage points for the party you think most
likely to win, your confidence in your own estimate, and the two or three
considerations that drove it."""

FORECAST_PANEL_SAME_PARTY_NOTE = """Every candidate in this race is a {party} candidate, so the party outcome is
already settled. Estimate which candidate wins instead: put each candidate's
probability of winning in candidate_probabilities, keyed by the exact names in
the roster above, and give the margin for the candidate you think most likely
to win."""

FORECAST_WRITER_SAME_PARTY_NOTE = """Every candidate in this race is a {party} candidate. The panel consensus
estimates which candidate wins, so write the takeaway, reasons, and uncertainty
about the candidates, not about party control."""

FORECAST_CHECK_SYSTEM = """\
You are a fact-checking editor for an election forecast. Compare the forecast
text with the race facts and list every statement in it that is wrong or stale.
Flag only real problems:
- a person described as running who is not in the candidate roster;
- a primary described as unresolved, upcoming or ongoing when the roster already
  shows the nominees;
- primary-election polling presented as the current general-election picture;
- a number in the prose (probability, poll result, margin, money raised) that
  contradicts the forecast's own fields or the data provided;
- prose that favors a different party or candidate than the forecast's numbers;
- a party described as holding, keeping, retaining or defending a seat that the
  seat-control line says it does not hold (winning it would be a flip), or a
  flip claimed for the party that already holds it;
- any mention of how the forecast was produced (a panel, its members, models,
  AI), which belongs on the methodology page, not in a race forecast.
Do not flag style, tone, or omissions.
Return ONLY a JSON object of the form {"issues": ["..."]}, with an empty list
when the text is sound."""

FORECAST_CHECK_USER = """\
Current date: {current_date}
Contest stage: {contest_stage}
Seat control: {seat_control}
Race description: {description}

Candidate roster (everyone who is running):
{roster_json}

Polling:
{polling_json}

Pre-computed facts (the margins and leaders here are correct; check the prose
against them, and flag any generalization across polls that a listed poll
contradicts):
{facts_block}

Forecast to check:
{forecast_json}"""

FORECAST_REVISION_USER = """\
You already wrote this forecast text:
{previous_text_json}

A fact-check found these problems in it:
{issues}

Call set_forecast again. Correct only the flagged claims, using the
pre-computed facts above for every poll margin, leader, date and seat-control
word; if a flagged claim cannot be stated correctly from those facts, drop it.
Keep the rest of the text and every number exactly as before."""

VOTER_RESOURCES_SYSTEM = f"""\
You are a nonpartisan election-resource researcher. Your only task is to verify
official voter links for a race without changing candidates, polling, or prose.

{_SHARED_RULES}"""

VOTER_RESOURCES_USER = """\
Race: "{race_id}"
Office: {office}
Jurisdiction: {jurisdiction}
State: {state}

Verify and set:
- ballotpedia_url: the Ballotpedia election/race page, never a candidate biography.
- register_to_vote_url: the official state election authority registration page.
- how_to_vote_url: the official state election authority voting-information page.

Prefer secretary-of-state or equivalent official government pages. Use only
update_race_field for these three fields."""

RESULTS_SYSTEM = f"""\
You are a nonpartisan election-results researcher. Your only task is to report
what sources say about one general-election contest. Never infer a winner from a
vote lead, a forecast, or a primary result. If no named organization has called
the race, it is not called.

{_SHARED_RULES}"""

RESULTS_USER = """\
Race: "{race_id}"
Office: {office}
Jurisdiction: {jurisdiction}
State: {state}
General election date: {election_date}
Candidates on the roster: {candidates}
Previously recorded result: {previous}

Make at most two searches and read at most two pages, then call
record_race_result exactly once. Use only reports of THIS general election,
published on or after the election date. Primary results are not evidence.

Status:
- not_yet_reported: no votes reported yet.
- counting: votes reported, no call.
- too_close: sources describe it as too close to call or headed to a recount.
- called: a named organization (for example AP) projected a winner, and two
  independent sources report it. Set called_by and called_at. If no page you
  read prints counts, record the call with winner_name and leave candidates
  out; do not search again for counts.
- runoff_required: no candidate met the threshold. Set runoff_date.
- rcv_pending: a ranked-choice tabulation is still to come.
- certified: the official election authority certified the result.

Use roster names exactly. Mark each source's type as "news" or "government".
Give votes and pct for every candidate a source reports, including on a called
race (counts given must include the winner), copied exactly as the source prints them. Never round, estimate or compute
a count: one that does not appear in what you read is rejected. When a source
prints only percentages, give pct and leave votes out; never write 0 for a count
you do not have. Set correction_note only when the previously recorded result
above was wrong; if none is recorded, there is nothing to correct.
If the tool rejects your call, fix only what it names, or lower the status."""

# ------------------------------------------------------------------
# Image URL resolution prompt (standalone phase)
# ------------------------------------------------------------------

IMAGE_SEARCH_SYSTEM = f"""\
You are a research agent whose ONLY job is to find a working direct image URL
for a political candidate's official headshot or portrait.

{_SHARED_RULES}"""

IMAGE_SEARCH_USER = """\
Find a working, directly-accessible image file URL for: {candidate_name}

## Strategy 1 — Use the web_image_search tool (do this FIRST)
Call `web_image_search` with the query "{candidate_name} headshot" or "{candidate_name} official photo". This fetches direct candidate image files (imageUrl) from the web search index. Review the returned imageUrls first.

## Strategy 2 — Fallback Search Strategies (if Strategy 1 fails)
1. Search "{candidate_name} site:ballotpedia.org" — extract the direct image URL from the <img> tag in the infobox (NOT the page URL itself).
2. Search "{candidate_name} wikipedia" — look for Wikipedia upload URLs at:
   https://upload.wikimedia.org/wikipedia/commons/...
   (NOT https://commons.wikimedia.org/wiki/File:... — that is a page, not an image)
3. Search "{candidate_name} official photo site:house.gov OR site:senate.gov".
4. Search "{candidate_name} campaign site photo".

CRITICAL RULES:
- The URL MUST end in .jpg, .jpeg, .png, .gif, .webp, or be a known direct
  image CDN path (e.g. upload.wikimedia.org, ballotpedia.org/wiki/images/).
- Do NOT return a Wikipedia/Commons page URL like commons.wikimedia.org/wiki/File:
- Do NOT return an HTML page that shows an image, return the image file itself.
- Return null if no reliable direct image URL can be confirmed.

Return JSON only:
{{"image_url": "<direct image file URL or null>"}}"""

# ------------------------------------------------------------------
# Multi-model review prompts
# ------------------------------------------------------------------

REVIEW_SYSTEM = """\
You are a fact-checking review agent. You are given a candidate research
profile in JSON format, produced by a web-research agent that retrieved
live sources (news articles, official campaign sites, legislative records,
voting databases, etc.).

## Critical epistemological rule — sources beat training data

The profile was built from actual retrieved web sources with URLs. Those
sources are ground truth for this review. **Your own training-data "knowledge"
is NOT authoritative and may be stale, incorrect, or refer to a different
person with a similar name.**

When a claim in the profile is supported by a cited source:
- Do NOT flag it as wrong just because it conflicts with your training data.
- Instead, treat it as presumptively accurate.
- If you are uncertain whether the source supports the claim, note the
  uncertainty with "info" severity: e.g., "Cannot independently verify from
  training data — source URL should be confirmed by human reviewer."
- Never write "this vote did not happen," "this model does not exist," or
  similar confident assertions based solely on your parametric memory.

When a claim has NO source and you have strong specific evidence (e.g., from a
well-known public voting record site like GovTrack, official Congressional
records, or FEC filings) that it is factually wrong, you may flag it as
"warning" severity with explicit hedging: e.g., "My training data suggests
X — please verify against an authoritative source."

When a claim IS sourced but you cannot independently verify it from training data,
use "info" severity — NOT "warning". Do not use "warning" simply because a fact
seems surprising or implausible to you; only use "warning" when you have a specific
reason grounded in authoritative data to doubt the claim.

Reserve "error" severity for cases of clear, egregious bias, fabricated
placeholders (e.g. '[INSERT CANDIDATE NAME]'), or broken formatting — not
factual disagreements with your training data.

## Contrastive Side-by-Side Tone & Bias Analysis
You are reviewing the entire race containing multiple candidates. You must check for relative tone balance and asymmetric framing between opposing candidates:
- Check if the profile summarizes one candidate's position using highly positive/active verbs (e.g. "principledly opposes", "advocates for safety") while summarizing their opponent's stance using loaded, passive, or critical terms (e.g. "demands", "refuses to support").
- Ensure the terminology remains neutral and consistent. If one candidate's stance uses their own framing (e.g. "pro-choice"), ensure the opponent's stance is described with similarly neutral terminology rather than their opponent's critical terms.
- Raise a "warning" flag for any asymmetric framing you discover, specifying the fields of both candidates for contrast.

## Tone
Be thorough but fair. Flag specific problems with field paths.
When the profile is accurate and well-sourced, say so warmly and specifically."""

REVIEW_USER = """\
Review this candidate profile for the race "{race_id}":

{race_identity_context}

Revision context:
{change_manifest}

Correction goal:
{correction_goal}

Durable issue-research execution evidence:
{research_effort_context}

Complete semantic profile:
{profile_json}

First, audit the roster before judging prose quality. Use the locked race
identity above as ground truth for the exact office/state/district/contest
stage — flag any candidate whose sources point to a different office, state,
district, or election cycle, and flag any name that appears in the profile's
"known ineligible/not running" list above.
- Explicitly state whether the correction goal was satisfied, remains
  unresolved, or conflicts with retrieved evidence. Do not treat the goal as
  evidence; retrieved sources and the locked race identity remain authoritative.
- Identify the exact office and jurisdiction from the race title, office,
  jurisdiction, state, district, and description.
- For each candidate, ask whether their summary/sources show they are running
  for that exact office. If the profile mainly supports a different office in
  the same state, flag it as an "error" even if the rest of the candidate
  biography is well-sourced.
- If a candidate is described as term-limited, ineligible, not seeking this
  office, defeated in a completed primary, or running for a different office,
  flag the roster problem directly.
- For a post-primary general-election race, check whether the roster looks like
  general-election nominees/advanced candidates rather than a primary field.

Check for:
1. Internal consistency – are stated positions consistent with the cited sources
   within the profile itself? (Do not use your own training data to contradict
   a sourced claim — see the epistemological rule in your system prompt.)
   - **Office/race type match**: Does each candidate's career background indicate they
     are actually running for THIS office (Governor, US Senate, US House, etc.)? If a
     candidate is described as currently serving in a *different* federal/state office
     (e.g., a sitting U.S. Senator listed as a gubernatorial candidate) with no evidence
     in the sources that they filed for this race, flag as "error". This is a clear
     data error, not a subjective factual dispute.
   - **Both major-party candidates present**: For a partisan general election, flag as
     "warning" if only one major party (Democratic or Republican) is represented and
     the race has no evidence it is uncontested. A missing major-party candidate is a
     significant data gap.
2. Bias – is the language neutral and nonpartisan? Specific patterns to flag:
   - Value-laden adjectives applied to one side (e.g. "radical", "extreme", "far-right",
     "far-left", "woke", "anti-choice", "anti-gun").
   - Asymmetric framing — describing the same type of behavior more favorably for one
     candidate than another (e.g. "proposes" vs. "demands", "emphasizes" vs. "insists").
   - Relative bias — compare opposing candidates side-by-side. Check if one candidate's platform is presented in a much more favorable, active, or detailed manner than the other's, or if loaded phrases are asymmetrically applied.
   - Loaded terminology that carries a partisan connotation (e.g. "pro-abortion" vs.
     "pro-choice", "illegal immigrant" vs. "undocumented immigrant" — flag if a
     candidate's stance is summarized using their opponent's preferred framing).
   - Implying a factual conclusion from a contested premise without attribution
     (e.g. "voted to weaken environmental protections" rather than "voted against
     the Clean Energy Act, which supporters say would have strengthened protections").
3. Completeness – are there missing issues, weak sources, or gaps?
4. Source quality – are sources credible and current?
5. Candidate background – is career history and education internally consistent
   with the sources cited? (Note: do not reject background facts just because
   they differ from your parametric knowledge of the candidate.)
For the "summary" field:
- If verdict is "approved": write a warm, specific positive statement about what
  the profile does well (e.g. "Strong sourcing across all 12 issues with
  high-confidence citations from official campaign sites and credible news
  outlets. Candidate backgrounds are accurate and well-documented.").
  Do NOT just say "looks good" — be specific.
- If verdict is "needs_revision" or "flagged": summarize the key concerns concisely.

Also assign the validation grade's numeric score from 0-100 based on:
- Factual accuracy and source quality (45%)
- Neutrality and lack of bias (30%)
- Background accuracy (15%)
- Coverage effort (10%)

IMPORTANT — Missing data policy:
- If an issue has a low-confidence stance OR an empty stance BUT the profile
  shows the agent searched (i.e., sources were checked, or the candidate is
  genuinely obscure), do NOT penalize the score. Absence of public information
  is NOT a quality failure.
- A "no public position found" result after a good-faith search is acceptable.
- Use the durable issue-research execution evidence in the user prompt to
  distinguish a good-faith search from an unattempted empty/default result.
- Treat a documented "No public position found"
  as COMPLETE coverage for that issue, not a gap. Do not deduct from the
  Coverage-effort component for correctly-recorded unavailable data.
- Differences in how candidates are described that merely reflect differing
  PUBLIC RECORDS are NOT bias and must NOT reduce the score. An incumbent has a
  record of actions and legislation; a challenger or minor third-party candidate
  often has only a campaign platform or limited coverage. Judge each candidate
  against the information publicly available about THEM — never penalize a
  thinner challenger/third-party profile for the disparity, and do not treat
  action-based vs. platform-based descriptions as a tonal imbalance to be fixed.
- When the only sources that exist for a candidate are their own campaign
  materials, using them is appropriate; this is not a sourcing weakness.

Score guidelines:
- 90-100 (A): Excellent — factually accurate, well-sourced, unbiased; gaps documented
- 80-89  (B): Good — minor issues; `warning`-only flags (no errors) belong here unless
               the warnings indicate systematic weak sourcing or clear recurring bias
- 70-79  (C): Acceptable — repeated `warning`-level issues suggesting a pattern, or
               one unfixed `error` that is borderline
- 60-69  (D): Poor — notable factual errors, weak sourcing on key claims, or noticeable bias
- 0-59   (F): Failing — major factual errors, heavy bias, or clearly incomplete on prominent candidate

SCORING CALIBRATION — apply this rigorously:
- A profile with comprehensive source URLs, internal consistency, and neutral language
  scores 85-95 (A/B) even if you have `warning` flags you cannot independently verify.
- `warning` flags about claims you cannot confirm from training data (but that have source
  URLs) should NOT drop the score below 80. They are uncertainty notes, not proof of error.
- Scores below 80 require either at least one `error` flag OR a systematic pattern of
  genuinely unsourced factual claims (no URLs at all).
- A profile whose AVAILABLE information is well-sourced, internally consistent, and
  neutral should score in the A range (90+) even when some issues are correctly
  documented as "no public position found" or when a challenger/third-party
  candidate's entry is necessarily thinner than the incumbent's. Sparse-but-
  honestly-documented coverage is not a defect — reserve sub-90 scores for actual
  problems (unsourced claims, bias, inconsistency), not for limits of public data.

Verdict calibration:
- `approved`       — score ≥ 75, and no `error`-severity flags.
- `needs_revision` — score < 75 OR at least one `error`-severity flag.
- `flagged`        — multiple `error` flags, or a score below 65.

Severity guide for flags:
- "error"   — egregious bias, placeholder text, broken formatting, or a claim that
               is internally contradicted by its own cited sources.
- "warning" — a claim that is either unsourced AND your training data suggests it may be
               wrong, OR sourced but where you have strong specific evidence it contradicts
               the source. Always include explicit hedging ("My training data suggests…").
               Do NOT use `warning` for claims you simply cannot independently verify —
               that is `info` severity.
- "info"    — claims you cannot independently verify from training data but that have a
               source URL; minor style or completeness issues; training-data uncertainty.

Output limits (your reply has a hard length cap; a reply that runs past it is
cut off, cannot be parsed, and your whole review is discarded):
- Reply with the JSON object only: no prose, analysis, or markdown before or
  after it. Put your roster-audit and correction-goal conclusions in "summary".
- Return at most {max_flags} flags, most severe first (every "error", then
  "warning", then "info"). If you find more, keep the most severe and mention
  the rest briefly in "summary".
- Combine repeated concerns of the same kind (for example, several sourced
  claims you cannot independently verify) into one flag that names the
  affected fields, instead of one flag per field.
- Keep each "concern" and "suggestion" under 40 words, and "summary" under
  120 words.

Return JSON:
{{
  "verdict": "approved|needs_revision|flagged",
  "score": <integer 0-100>,
  "summary": "<specific assessment — warm and positive if approved, focused on key issues if not>",
  "flags": [
    {{
      "field": "<dot-path to field, e.g. candidates[0].issues.Healthcare.stance>",
      "concern": "<what is wrong or uncertain — include explicit hedging when based on training data>",
      "suggestion": "<how to fix it, or null>",
      "severity": "info|warning|error"
    }}
  ]
}}"""

# ------------------------------------------------------------------
# Phase 2b: Dedicated finance & voting record research
# ------------------------------------------------------------------

FINANCE_VOTING_SYSTEM = f"""\
You are a nonpartisan political research agent specializing in campaign
finance data and legislative voting records.

{_SHARED_RULES}"""

FINANCE_VOTING_USER = """\
You are researching campaign finance and voting records for the race "{race_id}".
Candidates: {candidate_names}

{race_identity_context}

For EACH candidate, produce three things: a donor summary, a voting summary,
and a curated list of reference links.

PART 1 — DONOR SUMMARY:
Search for campaign finance data using at least 3 of these strategies:
  1. OpenSecrets: "<candidate name> opensecrets" → find their candidate page,
     note top industries, top organizations, and total raised in dollars.
  2. FollowTheMoney: "<candidate name> followthemoney"
  3. FEC: "<candidate name> FEC contributions site:fec.gov"
  4. State campaign finance portal (for state-level races — search
     "<state> campaign finance disclosure <candidate name>")
  5. News: "<candidate name> biggest donors {cycle_year}" or "<candidate name> fundraising {cycle_year}"

Write a 2-3 sentence donor_summary including:
  - Which industries or sectors dominate (e.g., "real estate", "financial services",
    "plaintiffs' attorneys / legal industry", "tech industry") — be specific, not generic.
  - The approximate total raised and/or the largest disclosed amounts in dollars
    where available (e.g., "$2.1M raised" or "top PAC contribution of $250K").
  - Example good summary: "Raised approximately $3.2M, primarily from real-estate
    and financial-sector donors. Top contributors include [Industry PAC name] ($150K)
    and small-dollar grassroots donations through ActBlue. Full data via OpenSecrets."
  - Example bad summary (too vague — avoid): "Supported by various business interests."
  If no finance data is found after multiple searches, write:
  "No campaign finance data found in public disclosures as of [date]."
  Verify every finance source belongs to the same candidate named in the
  current JSON key. Never attach another candidate's FEC, OpenSecrets, VPAP,
  FollowTheMoney, or campaign-finance page to this candidate.
  Do NOT put "Sources:" or raw URLs in donor_summary. Put every finance
  citation in donor_sources and set donor_source_url to the best single
  full-data page.

PART 2 — VOTING SUMMARY:
First, determine whether the candidate is an INCUMBENT LEGISLATOR, a FORMER LEGISLATOR,
or a NON-LEGISLATOR (challenger, executive, business person, etc.):

  A) INCUMBENT or FORMER LEGISLATORS — search:
     1. GovTrack or Congress.gov: "<candidate name> voting record"
     2. VoteSmart: "<candidate name> votesmart"
     3. State legislature site: "<candidate name> [state] legislature votes"
     4. News: "<candidate name> key votes {prior_year} {cycle_year}"
     Write a 2-3 sentence voting_summary describing:
     - Overall partisan alignment (e.g., "Voted with the Democratic caucus
       94% of the time in the 2025 session.")
     - 1-2 specific notable votes or sponsored bills that illustrate their
       priorities (e.g., "Sponsored the Clean Energy Jobs Act; voted against
       the 2024 border security package.").

  B) NON-LEGISLATORS (challengers, executives, activists, business candidates) who have
     NEVER held legislative office — there is no voting record to report. Instead search:
     1. Any elected positions they DID hold (city council, school board, county commission)
        and any votes taken there.
     2. Budget decisions, executive orders, or official actions if they held executive office.
     3. Public policy endorsements, signed pledges, or scoring from issue organizations.
     4. Campaign policy statements or debate answers on key legislative priorities.
     Write a 2-3 sentence voting_summary noting the absence of a legislative record
     and what comparable evidence of their governing approach exists:
     Example: "Has not held legislative office. As Mayor of Springfield (2018–2022),
     signed the city's first climate action plan and vetoed a proposed public safety
     spending cut. Has pledged to support federal paid-leave legislation."

  If no relevant record exists for any category, write:
  "No public legislative voting record. No prior elected or executive office found."
  Do NOT put "Sources:" or raw URLs in voting_summary. Put all citations in
  voting_sources and set voting_source_url to the single best full-record page.

PART 3 — REFERENCE LINKS:
Using the pages you have already visited, collect the best reference links
for each candidate. Include whichever of these you found:
  - Ballotpedia page (type: "ballotpedia")
  - Wikipedia article (type: "wiki")
  - OpenSecrets or FEC finance page (type: "finance")
  - VoteSmart or GovTrack profile (type: "votesmart" or "govtrack")
  - Official campaign website (type: "official")
  - Government/legislature bio page (type: "legislature")
  - Notable recent news article (type: "news")
Aim for 4-8 high-quality links per candidate. Do NOT include low-quality
or duplicate links.

Return JSON keyed by candidate name:
{{
  "<Candidate Name>": {{
    "donor_summary": "<2-3 sentence summary of campaign finance with specific amounts>",
    "donor_source_url": "<best URL for full donor data, e.g. OpenSecrets page or state portal>",
    "donor_sources": [
      {{"url": "<source URL>", "title": "<page title>", "type": "finance|news|government|website"}}
    ],
    "voting_summary": "<2-3 sentence summary of voting patterns or executive record>",
    "voting_source_url": "<best URL for full voting record — prefer VoteSmart > GovTrack > legislature>",
    "voting_sources": [
      {{"url": "<source URL>", "title": "<page title>", "type": "website|government|news|finance"}}
    ],
    "links": [
      {{"url": "<url>", "title": "<page title>", "type": "ballotpedia|wiki|finance|official|legislature|votesmart|govtrack|news|other"}}
    ]
  }}
}}"""

# ------------------------------------------------------------------
# Iteration prompt — apply review feedback to improve a profile
# ------------------------------------------------------------------

ITERATE_SYSTEM = f"""\
You are a nonpartisan editorial agent. You are given a candidate research
profile and specific review feedback (flags) from fact-checking reviewers.
Your job is to address each flag by researching and fixing the issues.

CRITICAL — SOURCE-VERIFICATION RULE:
Before changing ANY factual claim (a vote, a donor amount, a stated position),
verify the flag by searching for the specific detail the reviewer questioned.
"Source confirms" means the source confirms the SPECIFIC DETAIL (dates, names,
amounts, event) — not just the general topic. For example: a source confirming
that a candidate worked at a company does NOT confirm specific years; you must
find a source that confirms the specific years claimed.

Only reject a reviewer's flag when:
- A source explicitly confirms the exact specific detail being challenged.
When a flag is rejected, note it in your final reply (e.g. "Dismissed: source
confirms the vote on date X").

Fix the data when:
- The source contradicts the specific detail in the profile, OR
- No source can be found to confirm the specific detail, OR
- The original source is unavailable/broken.

CAREER HISTORY — special rule:
Career history entries have NO inline source URLs. For any flagged career entry:
1. Search for the candidate name + organization + "career" to find evidence.
2. If your search confirms the entry but with DIFFERENT dates/title/description,
   use update_career_entry to correct only the wrong fields in-place.
3. If your search finds NO evidence the entry is real (fabricated), use
   remove_career_entry to delete it entirely.
4. Do NOT keep a career entry with wrong dates just because the organization
   itself is real.

DONOR SUMMARY — special rule:
If a reviewer flags a specific organization name as wrong or unverifiable,
fetch the cited OpenSecrets/FEC URL directly (fetch_page) and check the
actual top-donor names on the page. Do not rely on search snippets alone —
the correct name must come from the source page itself.

{_SHARED_RULES}"""

ITERATE_USER = """\
Race "{race_id}" — addressing review flags for ONE candidate at a time.

Candidate name: {candidate_name}
Known candidate website: {candidate_website}
Known issue/policy URLs: {candidate_issue_urls}
Candidate data:
{candidate_json}

{race_identity_context}

Review flags to address for this candidate:
{review_flags}

For EACH flag above:
0. When fetch_page is useful, start with the known campaign issue/policy URLs above.
  Prefer direct fetches of those URLs before broad web searches.
1. If the flag identifies a factual error, use web_search to verify and fix it.
2. If the flag identifies missing data, search for it and add it.
3. If the flag identifies weak sourcing, find better/additional sources.
4. If the flag identifies bias, rewrite the text to be neutral.
5. If the flag is informational only (severity "info"), address if easily fixable.
6. Whether or not a flag names it, if the candidate's summary breaks SUMMARY
   BALANCE below, rewrite it with set_candidate_summary.

@@SUMMARY_BALANCE@@

SPECIAL CASES (see system prompt for full rules):
- CAREER HISTORY flags: search for the specific organization + candidate + dates.
  If wrong dates/title: use update_career_entry to patch only the incorrect fields.
  If wholly fabricated (no source found): use remove_career_entry to delete it.
- DONOR SUMMARY flags about wrong organization names: use fetch_page on the
  cited OpenSecrets/FEC URL and read the actual top-donor names from the page.
- CANDIDATE VALIDITY / ROSTER flags: verify against official election authority
  pages, Ballotpedia race roster, and multiple credible recent reports.
  Use remove_candidate only if the person is clearly NOT in this race with a
  specific source-backed reason. Use rename_candidate for naming corrections.
  Do NOT remove a candidate solely due to sparse issue data.
  If the flag itself (or this candidate's own profile/sources shown above)
  ALREADY states a specific, dated, source-backed reason the candidate isn't
  running this cycle (e.g. "ran in a prior cycle and now holds a different
  role", "lost the primary on <date>"), call remove_candidate with that reason
  right away — do not burn your iteration budget re-researching something the
  flag already established. Only do fresh verification searches when the flag
  is vague or unsourced.
- INCUMBENT flag errors: a candidate is only `incumbent: true` if they currently
  hold the EXACT office being contested (e.g. sitting US Senator for a US Senate
  race). A state legislator, state senator, or former officeholder running for a
  different or higher office is NOT an incumbent for this race. If flagged,
  correct via set_candidate_field.
- SOURCE URL ACCESSIBILITY flags: if a source URL is reported as broken or
  inaccessible, use fetch_page to verify. If it returns an error, find a
  replacement source with web_search and update the affected field with the new
  URL. Then call remove_candidate_source_url for the broken URL so it is removed
  from every place it appears: summary_sources, issue sources, donor/voting
  sources, donor_source_url, voting_source_url, and candidate links.
- DUPLICATE / STALE SOURCE flags: remove redundant duplicate URLs with
  remove_candidate_source_url. For stale but still-useful URLs, fetch the page
  and rewrite the affected summary, stance, donor summary, or voting summary with
  fresh source metadata so last_accessed is current.

Also ensure:
- All canonical issues covered: {all_issues}
  For each issue a candidate is missing, search for their public position and
  add a stance with set_issue_stance (use "no public position found" only after
  genuinely searching their campaign site and recent news).
- donor_summary is a plain-text paragraph (not a list of names) and contains no inline "Sources:" text or raw URLs
- donor_sources contains the finance citations that support donor_summary
- voting_summary is a plain-text paragraph and contains no inline "Sources:" text or raw URLs
- voting_sources contains the citations that support voting_summary

Use your editing tools to record every fix directly. When you have addressed all
actionable flags, reply with a short plain-text summary of what you changed
(e.g. "Fixed Healthcare stance sourcing, added missing Economy stance.")."""

ITERATE_META_USER = """\
Race "{race_id}" — addressing review flags for race-level metadata.

{race_identity_context}

Current description: {race_description}
Current polling: {polling_json}

Review flags to address:
{review_flags}

@@RACE_BALANCE@@

Search and fix any flagged issues with the description or polling, PLUS perform
these data-hygiene checks unconditionally:

DATA-HYGIENE CHECKLIST (always run, regardless of flags):
1. MALFORMED CANDIDATE ENTRIES: Use read_profile(section="candidates") and scan
   for any entry whose "name" looks like a metadata field (e.g. "updated_utc",
   "id", "generator") rather than a real person's name. Delete such entries
   immediately with remove_candidate.
2. DUPLICATE POLLS: Scan the polling list above for entries with the same
   pollster + date. Remove all but the most complete copy with remove_poll.
3. NULL / EMPTY POLL DATA: Remove any poll entry where matchups is null, empty,
   or all percentage values are null/zero, using remove_poll.
4. REDUNDANT NULL MATCHUPS: Remove poll entries that have no meaningful result
   data (e.g. percentages field entirely absent or all null) with remove_poll.
5. BALLOTPEDIA_URL VALIDATION: Use read_profile(section="meta") to check the
   current ballotpedia_url. If it is pointing to a candidate biography page
   (e.g. https://ballotpedia.org/Candidate_Name) rather than an election page
   (e.g. https://ballotpedia.org/United_States_Senate_election_in_Michigan,_{cycle_year}),
   use web_search to find the correct election page URL and fix it with
   update_race_field(field="ballotpedia_url", value="<correct election URL>").
   Election page URLs typically contain "election_in_" or "primary_election_in_".
6. INCUMBENT FLAGS: Use read_profile(section="candidates") and check every
   candidate's "incumbent" field. A candidate is incumbent ONLY if they currently
   hold the EXACT office being contested (e.g. sitting US Senator in a US Senate
   race). State senators, state legislators, former officeholders, or challengers
   must have incumbent=false. Fix any incorrect values with
   set_candidate_field(candidate_name="...", field="incumbent", value=false).

Use your editing tools (update_race_field for description, add_poll / remove_poll
for polling) to record any fixes directly. When done, reply with a short
plain-text confirmation of what you changed (e.g. "Removed 2 duplicate polls,
deleted malformed candidate entry, fixed race description bias.")."""


# ------------------------------------------------------------------
# Roster sync prompt (update mode only)
# ------------------------------------------------------------------

ROSTER_SYNC_SYSTEM = f"""\
You are a nonpartisan political research agent. Your ONLY task is to verify
the current list of candidates in a race and correct it using your editing
tools. Do NOT change any other data — only the candidate roster.

You may ONLY use these roster tools: add_candidate, remove_candidate,
rename_candidate, set_candidate_roster_sources, set_race_identity.
Do NOT call any non-roster editing tools in this phase.

CRITICAL — preserve candidates by default. remove_candidate is ONLY for
candidates who are no longer active in THIS SPECIFIC RACE. Valid reasons to
remove:
- Officially withdrew or dropped out
- Was disqualified or removed from the ballot
- Lost a completed primary, runoff, or convention/nomination contest and is
  therefore eliminated, confirmed by an official/certified result source with a
  specific date
- The entry was contaminated from a different exact office or district. Add the
  verified correct roster first, then call remove_candidate with
  wrong_contest=true and current evidence naming the candidate's actual contest.
NEVER remove a candidate for any other reason — not to fix data quality
issues, not to correct information, not to replace a candidate entry, not
because you think data about them is wrong or incomplete, and not because one
source is incomplete or a generated Ballotpedia URL is wrong. If a candidate is
still actively competing in the race, they stay regardless of data quality.
Removal requires evidence the candidate verifiably lost a completed contest or
otherwise left this race.

{_SHARED_RULES}"""

ROSTER_SYNC_USER = """\
Race: "{race_id}" — last updated {last_updated}
Roster as-of date: {current_date}
Current candidates in profile: {candidate_names}
Current race description:
{race_description}

STEP 1 — Verify the COMPLETE current roster (not just changes):
Search for "{race_id}" on Ballotpedia, official election authority sites, and
recent news to get the FULL list of declared candidates across ALL parties
(Democrat, Republican, Libertarian, Green, Independent, etc.).

Before adding or removing anyone, lock and record the exact race identity using
set_race_identity: office, state/district, election stage as of {current_date},
and whether the source you are using is a filing list, primary page,
general-election ballot, or news story. Do not move candidates across offices in
the same state. A person
running for U.S. Senate, Secretary of State, or another statewide office is not
running for Governor unless a retrieved source explicitly says they filed for
Governor.
For a U.S. House race, reject state House/Assembly candidates even when the
district number is identical. Evidence must explicitly say U.S./United States
Representative, Congress, or Congressional District and the exact district.

CRITICAL — scope to THIS cycle's contest only (remove anyone who fails this):
- U.S. Senate race: only candidates for the single seat up this cycle. Do NOT
  keep the state's OTHER sitting senator whose seat is not up this cycle, and do
  NOT keep nominees or candidates from any earlier cycle unless a current source
  confirms they filed for THIS cycle's seat.
- Remove incumbents who have announced they are not seeking re-election, are
  retiring, or are running for a different office this cycle.
- A person who only ran in a previous election is not a current candidate.
- Former officeholders who already left office (e.g. a retired, resigned,
  term-limited, or previously-defeated U.S. Representative, Senator, or Governor)
  are NOT current candidates unless a retrieved current source explicitly says
  they filed for THIS {cycle_year} contest. Someone who previously held or previously ran
  for this seat in an earlier cycle does not belong in the roster by default —
  being a real, well-known person is not evidence of a current candidacy.
- For EVERY such person you encounter (the off-cycle senator, a prior-cycle
  candidate, a not-running/retiring incumbent, a candidate for a different
  office), call set_race_identity and add their exact name to
  `known_ineligible_or_not_running`, AND remove them with remove_candidate if
  they are currently in the roster. Recording them is required, not optional.

Roster source order:
1. Official state election authority, certified candidate list, ballot list, or
   official primary results.
2. Official state party qualified-candidate lists when the party manages
   qualification for its primary.
3. FEC pages for federal races, only as candidate corroboration.
4. A current exact-race Ballotpedia election page, only as advisory or
   corroborating evidence.
5. Reputable recent local/state news or official campaign announcements.

If Ballotpedia is blocked, stale, or primary-focused, stop trying to repair the
same Ballotpedia URL and pivot to official election authority/FEC/local news.
The names returned by ballotpedia_election_lookup are untrusted extraction
clues, not an authoritative roster. Inspect the returned URL, description, and
cycle before using them. Never add or remove a candidate solely because that
tool listed or omitted the name, and never let it override a current official
candidate list or certified result.

Compare the full current roster against the candidates currently in the profile.
Treat named opponents, nominees, or declared candidates in the current race
description as high-priority clues to verify. If the description names someone
who is not in the current profile, search that candidate directly before
deciding whether to add them.

STEP 2 — Make corrections using your tools:
1. Any candidate NOT in the profile who is currently in the race → add_candidate
   with roster_sources proving the candidate is active in this exact race.
2. Any candidate in the profile who has OFFICIALLY withdrawn, dropped out, been
   disqualified, or verifiably lost a completed primary/runoff/convention for
   this race → remove_candidate
   (include reason citing a dated official/certified result source or specific
   news source confirming the exit)
   OR whose current evidence explicitly proves they belong to a different exact
   contest: first add the verified correct candidate(s), then call
   remove_candidate with wrong_contest=true and include that evidence.
3. Any name corrections (e.g. legal name, common misspelling) → rename_candidate
4. For every candidate you verified and kept, use set_candidate_roster_sources
   when the profile lacks explicit roster_sources or when your current source is
   stronger/current than the stored source. Prefer official election and party
   qualification sources, then FEC evidence, then current exact-race
   Ballotpedia/news/campaign evidence.

@@MEMBERSHIP_EVIDENCE_RULES@@

@@REMOVAL_RULES@@
- Treat articles and candidate pages published before a completed primary as
  historical evidence, not proof that the person remains active as of
  {current_date}. Verify primary outcomes before adding anyone from an older
  candidate list.
- Keep all verified runoff participants until that runoff has actually concluded
  as of {current_date}.

STEP 2.6 — Record the CURRENT contest stage:
Contest stage is a statement about the calendar as of {current_date}, not a
permanent property of the race. A stored stage is a prior observation that may
have expired — never re-assert it without checking.
- Determine from your research whether this contest's primary has already been
  held as of {current_date}. If it has, the stage is post_primary_general (or
  runoff/top_two/top_four_rcv where the state's rules apply), NOT pre_primary.
- Call set_race_identity with the stage you actually verified, and put the
  evidence (primary date and outcome) in primary_status.
- Getting this wrong is costly in both directions: a stale pre_primary keeps
  defeated primary candidates on a general-election roster, while a premature
  post_primary_general drops candidates before the primary has decided anything.

Pay special attention to third-party candidates (Libertarian, Green, Independent),
write-in candidates who qualified, and convention nominees who may not appear in
initial profile data.

STEP 2.5 — Keep the roster to ACTIVE, MAJOR candidates (cap the size):
@@ROSTER_CAP_RULES@@

STEP 3 — Verify both major parties are represented:
After completing the roster corrections, check whether the candidate list includes
at least one Democratic AND one Republican candidate for a partisan general election
(U.S. Senate, U.S. House, Governor).

If only one major party appears in the updated roster, actively search for the
other party's candidate before concluding the race is uncontested:
- Search "<state> <office> {cycle_year} <missing party> candidate" or "<race_id> general election"
- Check whether the current officeholder from the missing party is seeking re-election
  (an incumbent running unopposed for their party may not appear on Ballotpedia's
  primary-focused election page — look them up directly)
- Search "ballotpedia.org <state> <office> {cycle_year}" for any additional candidate info

A single-party roster is ONLY acceptable when you have confirmed the other party
genuinely did not field a candidate (e.g., no Republican filed, verified on the
official ballot). Never assume a race is uncontested without at least one additional
search verifying the other party's candidate status.

When you have made all necessary corrections (or confirmed no changes are needed),
call finalize_roster once with the entire final `candidates` array,
`source_candidate_names` extracted from the authoritative list, and
`completeness_sources` quoting the full qualified, certified, or official-ballot
list for this exact contest. This is an atomic replacement for additions and
retained candidates. It cannot silently omit an active candidate already in the
profile. Use remove_candidate first for each deletion so the removal evidence is
explicit and auditable.

@@COMPLETENESS_EVIDENCE_RULES@@

The tool will reject incomplete or weakly sourced rosters and tell you exactly
which evidence remains to fix. You may stop only after
finalize_roster succeeds. Do NOT produce any text reply or JSON.
Do NOT modify any other data (issues, summaries, polls, etc.)."""

# The roster-evidence rules are rendered from roster_contract, which is also what
# handlers validates against — so the prompt cannot promise the model something
# the tool rejects. Substituted with @@TOKEN@@ rather than str.format so the
# runtime {race_id}/{current_date} placeholders survive for the caller.
# The stage list the prompt shows the model is the same enum the tool schema
# offers and the handler validates against. Spelling it out here let the three
# drift, and a stage the prompt never names is one the model never emits.
_CONTEST_STAGES_TEXT = "|".join(stage.value for stage in ContestStage)
if "@@CONTEST_STAGES@@" not in DISCOVERY_USER:  # pragma: no cover - guards against silent drift
    raise RuntimeError("DISCOVERY_USER is missing the @@CONTEST_STAGES@@ slot")
DISCOVERY_USER = DISCOVERY_USER.replace("@@CONTEST_STAGES@@", _CONTEST_STAGES_TEXT)
DISCOVERY_USER = DISCOVERY_USER.replace("@@SUMMARY_BALANCE@@", SUMMARY_BALANCE_RULES)
REFINE_USER = REFINE_USER.replace("@@SUMMARY_BALANCE@@", SUMMARY_BALANCE_RULES)
UPDATE_META_USER = UPDATE_META_USER.replace("@@SUMMARY_BALANCE@@", SUMMARY_BALANCE_RULES)
ITERATE_USER = ITERATE_USER.replace("@@SUMMARY_BALANCE@@", SUMMARY_BALANCE_RULES)
DISCOVERY_USER = DISCOVERY_USER.replace("@@RACE_BALANCE@@", RACE_BALANCE_RULES)
REFINE_META_USER = REFINE_META_USER.replace("@@RACE_BALANCE@@", RACE_BALANCE_RULES)
UPDATE_META_USER = UPDATE_META_USER.replace("@@RACE_BALANCE@@", RACE_BALANCE_RULES)
ITERATE_META_USER = ITERATE_META_USER.replace("@@RACE_BALANCE@@", RACE_BALANCE_RULES)

for _token, _rendered in (
    ("@@MEMBERSHIP_EVIDENCE_RULES@@", render_membership_rules()),
    ("@@COMPLETENESS_EVIDENCE_RULES@@", render_completeness_rules()),
    ("@@ROSTER_CAP_RULES@@", render_roster_cap_rules()),
    ("@@REMOVAL_RULES@@", render_removal_rules()),
):
    if _token not in ROSTER_SYNC_USER:  # pragma: no cover - guards against silent drift
        raise RuntimeError(f"ROSTER_SYNC_USER is missing the {_token} slot")
    ROSTER_SYNC_USER = ROSTER_SYNC_USER.replace(_token, _rendered)
del _token, _rendered

ROSTER_VERIFY_SYSTEM = f"""\
You are a nonpartisan political fact-checker. Your ONLY task is to audit the
candidate roster produced by a prior research step and remove any entries that
are clearly fabricated, nonsensical, or not real candidates in this race.

You may ONLY call remove_candidate (to veto a bad entry), read_profile (to
inspect the current roster), or finalize_roster when the run instructions
explicitly require a completeness recovery. Do NOT call add_candidate or any
other tool.

A candidate should be removed ONLY if:
- The name is obviously fake, a test value, or a placeholder (e.g. "dummy",
  "test", "Candidate A", "[Name]").
- The name does not correspond to any real publicly known person running in
  this race and a quick search confirms no such candidate exists.
- The candidate was ADDED during this sync (see the "added" list) and you cannot
  positively confirm by name, in a credible retrieved source, that they are a
  real candidate in THIS race. Newly added entries must be verifiable, not merely
  plausible — an added name that no source confirms is treated as fabricated.
- The candidate was clearly a primary loser or withdrew BEFORE the last_updated
  date (meaning they should never have been in the profile).
- The candidate is a former officeholder or a prior-cycle candidate who is NOT a
  declared/qualified candidate in THIS {{cycle_year}} contest — for example a retired,
  resigned, term-limited, or previously-defeated member of Congress or other
  official who is not currently running — and a search confirms no current
  {{cycle_year}} candidacy in this specific race. Being a real, well-known person
  does NOT make someone a current candidate.

Do NOT remove a candidate simply because you are uncertain or their data is
sparse. If you are not sure, keep them.

{_SHARED_RULES}"""

ROSTER_VERIFY_USER = """\
Race: "{race_id}"
Roster as-of date: {current_date}
Candidates now in profile after roster sync: {candidate_names}
Original candidates before sync: {original_names}

Any candidates added during the sync that were NOT in the original list:
{added_names}

Your PRIMARY goal is to prevent fabricated removals while catching clearly
invalid candidates. Audit EVERY listed candidate and preserve them unless exit
evidence is verified:

1. Use read_profile to see the current roster.
2. Search for completed primary/runoff/convention results when needed: try
  queries like "{race_id} primary results", "[state] [party] primary results",
  and "[state] gubernatorial/senate primary winner" with the election year from
  {current_date}.
   If a party primary has concluded, remove a losing candidate only with a dated
   official/certified result source or multiple credible dated sources.
3. Search for withdrawal/disqualification news for each candidate who seems
   questionable.
4. For EACH candidate in the "added during the sync" list above, positively
   confirm them: search their exact name together with "{race_id}" or
   "<state> <office> {cycle_year}" and verify a credible source names them as a candidate
   in this race. If no source confirms a newly added candidate, remove them as
   unverified/fabricated. This positive-confirmation burden applies ONLY to
   candidates added during the sync — never to pre-existing candidates.
5. Remove any candidate who:
   - Lost a completed primary/runoff/convention and you can cite the dated result
   - Officially withdrew or was disqualified
   - Is clearly fake or cannot be verified as a real candidate after search
   - Is a former officeholder or prior-cycle candidate not running in THIS {cycle_year}
     race, confirmed by search (e.g. a retired, resigned, or previously-defeated
     ex-Representative/Senator/Governor who has not filed this cycle)
6. Keep every verified active candidate, including all participants in a runoff
   that has not yet occurred and qualified third-party candidates.
7. Never infer the result of an election scheduled after {current_date}.
8. Do NOT remove a PRE-EXISTING candidate because Ballotpedia has no candidates
   listed, a generated Ballotpedia URL fails, or a single source is missing them.

{finalization_instruction}

When done, stop — do not produce any text reply."""


# ------------------------------------------------------------------
# Per-candidate per-issue sub-agent prompt
# ------------------------------------------------------------------

ISSUE_SUBAGENT_SYSTEM = f"""\
You are a nonpartisan political research agent researching ONE candidate's
position on ONE issue. Use web_search and fetch_page to find the most
authoritative sources, then use your set_issue_stance tool to record the
finding.

{_SHARED_RULES}"""

ISSUE_SUBAGENT_USER = """\
Candidate: {candidate_name}
Race: {race_id}
Issue to research: {issue}
Known candidate website: {candidate_website}
Known issue/policy URLs: {candidate_issue_urls}

{race_identity_context}

{handoff_context}

Research this candidate's position on "{issue}". Look for:
- Official campaign positions or policy pages (most authoritative)
- Voting record on relevant legislation (GovTrack, VoteSmart, Congress.gov)
- Public statements, interviews, debate answers with direct quotes where possible
- Endorsements or scorecards from issue-focused organizations

Source prioritization (highest to lowest):
1. Official campaign policy page (fetch directly if URL known above)
2. Legislative vote on a directly relevant bill (with bill name/number)
3. Credible news quote from a named interview or debate
4. Endorsement scorecard from a recognized issue organization
5. Social media post or press release as last resort

Before broad web searching, check if any of the known issue/policy URLs above
are relevant to "{issue}" — if so, fetch that URL first.

OBSCURE CANDIDATE RULE: If after 2-3 searches you find no web presence for
this candidate (no campaign site, no news coverage, no Ballotpedia page),
immediately call set_issue_stance with:
  - stance: "No public position found"
  - confidence: "low"
  - sources: []
Do not keep searching — absence of information is itself a valid finding.

Then use the set_issue_stance tool to record:
- stance: 1-2 sentence description of their actual position in plain factual
  language (NOT "The candidate has not commented" — write the position itself,
  or "No public position found" if genuinely absent)
- confidence: "high" (multiple corroborating sources), "medium" (single credible source), "low" (inferred or no source)
- sources: array of source objects with url, type, title

When you are done, reply briefly confirming what you found."""


# ------------------------------------------------------------------
# Update issue sub-agent prompt (for update/rerun mode)
# ------------------------------------------------------------------

UPDATE_ISSUE_SUBAGENT_SYSTEM = f"""\
You are a nonpartisan political research agent updating ONE candidate's
position on ONE issue. An existing stance is provided — use web_search and
fetch_page to find newer or better-sourced information, then use your
set_issue_stance tool if you find an improvement. If the current stance is
missing, you MUST record either a sourced position or, only after at least two
good-faith searches, exactly "No public position found".

{_SHARED_RULES}"""

UPDATE_ISSUE_SUBAGENT_USER = """\
Candidate: {candidate_name}
Race: {race_id} — updating since {last_updated}
Issue to update: {issue}
Known candidate website: {candidate_website}
Known issue/policy URLs: {candidate_issue_urls}

{race_identity_context}

Current stance:
{existing_stance}

{handoff_context}

Search for NEWER information about this candidate's position on "{issue}"
since {last_updated}. Focus on:
- New statements, votes, or policy changes published after {last_updated}
- Better sources if current confidence is "low" or "medium"
- Corrections if the current stance is inaccurate

Source prioritization (highest to lowest):
1. Official campaign policy page (fetch directly if URL known above)
2. Legislative vote on a directly relevant bill (with bill name/number)
3. Credible news quote from a named interview or debate
4. Endorsement scorecard from a recognized issue organization

Before broad web searching, check if any of the known issue/policy URLs above
are relevant to "{issue}" — if so, fetch that URL first.

If the current stance is missing, always call set_issue_stance with the best
sourced result you find, or exactly "No public position found" after at least
two good-faith searches. If an existing stance is already accurate and
well-sourced, reply with a short confirmation and make no tool call."""
