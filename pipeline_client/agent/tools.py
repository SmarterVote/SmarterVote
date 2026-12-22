"""Function-calling tool schemas for the research agent, and the list each phase offers."""

from typing import Dict, List, Optional, Sequence

from shared.models import ContestStage

from .roster_contract import QUALIFYING_SOURCE_CLASS_VALUES, RETRIEVAL_STATUS_VALUES
from .web_tools import _PAGE_MAX_CHARS

CONTEST_STAGE_VALUES: List[str] = [stage.value for stage in ContestStage]


def _tool(name: str, description: str, properties: Dict, required: List[str]) -> Dict:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": _object(properties, required)},
    }


def _object(properties: Dict, required: Sequence[str] = ()) -> Dict:
    schema: Dict = {"type": "object", "properties": properties}
    return {**schema, "required": list(required)} if required else schema


def _str(description: str = "") -> Dict:
    return {"type": "string", "description": description} if description else {"type": "string"}


def _array(items: Dict, description: str = "") -> Dict:
    schema: Dict = {"type": "array", "items": items}
    return {**schema, "description": description} if description else schema


_CANDIDATE_NAME = _str("Exact candidate name.")

_ROSTER_SOURCE_FIELDS = (
    "url",
    "type",
    "title",
    "evidence",
    "evidence_text",
    "text",
    "snippet",
    "context",
    "retrieved",
    "date",
    "published_at",
    "race_id",
)
_ROSTER_SOURCE_NOTES = {
    "evidence_text": "Alias for evidence.",
    "text": "Search-result evidence text; alias for evidence.",
    "snippet": "Search-result snippet; alias for evidence.",
    "context": "Quoted/search-result context; alias for evidence.",
    "retrieved": "Search-result retrieval date (ISO-8601).",
    "date": "Source publication date (ISO-8601).",
}


def _roster_source_schema(
    labelled: bool = False, notes: Optional[Dict[str, str]] = None, required: Sequence[str] = ()
) -> Dict:
    """Schema of one roster-evidence source. *labelled* adds the class enum and describes the aliases."""
    described = {**(_ROSTER_SOURCE_NOTES if labelled else {}), **(notes or {})}
    properties = {field: _str(described.get(field, "")) for field in _ROSTER_SOURCE_FIELDS}
    if labelled:
        properties["type"]["enum"] = QUALIFYING_SOURCE_CLASS_VALUES
    properties["evidence_tier"] = {
        "type": "integer",
        "description": "1 = fetched official/FEC, 2 = fetched other, 3 = snippet.",
    }
    properties["retrieval_status"] = {"type": "string", "enum": RETRIEVAL_STATUS_VALUES}
    return _object(properties, required)


def _simple_source_schema(required: Sequence[str] = ()) -> Dict:
    return _object({"url": _str(), "type": _str(), "title": _str()}, required)


# ---------------------------------------------------------------------------
# Web search / page fetch
# ---------------------------------------------------------------------------

SEARCH_TOOL = _tool(
    "web_search",
    "Search the web for current information about candidates, elections, and political positions. "
    "Returns a list of search results with titles, snippets, and URLs.",
    {"query": _str("The search query to execute.")},
    ["query"],
)

FINISH_NO_CHANGES_TOOL = _tool(
    "finish_no_changes",
    "End this maintenance phase immediately after exactly one current web search found no material "
    "change. Use only when the stored data remains correct; otherwise continue normal research and "
    "edits.",
    {"reason": _str(), "evidence_url": _str()},
    ["reason", "evidence_url"],
)

FETCH_TOOL = _tool(
    "fetch_page",
    "Fetch the full text content of a web page. Use this when a search result URL looks promising "
    "but you need more detail than the snippet provides — e.g. to read a full article, find an "
    "image URL embedded in a page, or extract specific data from a government site. Returns the "
    f"page's readable text (HTML stripped), truncated to {_PAGE_MAX_CHARS:,} characters.",
    {"url": _str("The full URL to fetch.")},
    ["url"],
)

BALLOTPEDIA_TOOL = _tool(
    "ballotpedia_lookup",
    "Look up a political candidate on Ballotpedia and return structured data directly from their "
    "page — without needing to spend a web search or parse HTML. Returns: a bio extract (intro "
    "paragraph), a list of useful external links (campaign website, FEC profile, VoteSmart, "
    "OpenSecrets, social media), a thumbnail image URL, and the Ballotpedia page URL. Use this "
    "early in research for any candidate to quickly gather their official website, finance links, "
    "and a clean biography.",
    {"candidate_name": _str("Full name of the candidate to look up (e.g. 'Tom Cotton').")},
    ["candidate_name"],
)

BALLOTPEDIA_ELECTION_TOOL = _tool(
    "ballotpedia_election_lookup",
    "Fetch a Ballotpedia election page as advisory roster evidence. Its extracted candidate list "
    "may be stale, from a prior cycle or primary, or drawn from an unrelated table. Compare its "
    "page URL, description, and election date with current official election-authority or party "
    "qualification sources before editing the roster. Never add or remove candidates from this "
    "result alone. Returns: found (bool), page_url, candidates list [{name, party, incumbent}], and "
    "a short description paragraph.",
    {"race_id": _str("The race identifier (e.g. 'ar-senate-2026', 'ga-governor-2026').")},
    ["race_id"],
)

IMAGE_SEARCH_TOOL = _tool(
    "web_image_search",
    "Search the web for candidate headshot images. Returns a list of search results containing "
    "direct image URLs (imageUrl), titles, and parent website links.",
    {"query": _str("The search query to execute (e.g. 'Tommy Tuberville headshot').")},
    ["query"],
)

# ---------------------------------------------------------------------------
# Roster editing tools
# ---------------------------------------------------------------------------

ADD_CANDIDATE_TOOL = _tool(
    "add_candidate",
    "Add a new candidate to the race. Use when a new entrant has joined the race.",
    {
        "name": _str("Full name of the candidate."),
        "party": _str("Party affiliation (e.g. 'Democratic', 'Republican')."),
        "incumbent": {"type": "boolean", "description": "Whether this candidate is the incumbent."},
        "roster_sources": {
            "type": "array",
            "description": "Current-cycle sources proving this candidate is active in this exact race.",
            "items": _roster_source_schema(
                labelled=True,
                notes={
                    "evidence": "Short note explaining what the source confirms.",
                    "published_at": "Publication, filing, or update date (ISO-8601).",
                    "race_id": "Exact race ID supported by this source.",
                },
                required=["url", "title"],
            ),
        },
    },
    ["name", "party", "roster_sources"],
)

REMOVE_CANDIDATE_TOOL = _tool(
    "remove_candidate",
    "Remove a candidate. Three paths: (1) they exited this race — give a reason naming the "
    "withdrawal, disqualification, or dated primary loss; (2) wrong_contest=true — evidence puts "
    "them in a different office/district; (3) not_on_roster=true — they never were a candidate "
    "here, evidenced by a roster listing for this race that enumerates the field without them.",
    {
        "name": _str("Exact name of the candidate to remove."),
        "reason": _str("Brief reason for removal (e.g. 'withdrew', 'disqualified')."),
        "wrong_contest": {
            "type": "boolean",
            "description": "True only when current evidence proves this entry belongs to another office/district.",
        },
        "not_on_roster": {
            "type": "boolean",
            "description": (
                "True when no evidence supports this candidacy and the best roster listing you have for this "
                "exact race omits them. Cite that listing in `sources`: its evidence text must name at least "
                "two other candidates on this profile and must not mention the removed name. A page that failed "
                "to load, returned nothing, or was truncated does not qualify. Cannot be used on the incumbent."
            ),
        },
        "sources": {
            "type": "array",
            "description": (
                "Evidence for the removal: a wrong-contest proof, or (with not_on_roster) the roster listing "
                "for this race that enumerates the field without the candidate."
            ),
            "items": _roster_source_schema(labelled=True),
        },
    },
    ["name"],
)

RENAME_CANDIDATE_TOOL = _tool(
    "rename_candidate",
    "Correct a candidate's name (e.g. fix spelling, use formal name).",
    {"old_name": _str("Current name in the profile."), "new_name": _str("Corrected name.")},
    ["old_name", "new_name"],
)

SET_CANDIDATE_ROSTER_SOURCES_TOOL = _tool(
    "set_candidate_roster_sources",
    "Set source evidence proving that a candidate belongs on the current roster.",
    {"candidate_name": _CANDIDATE_NAME, "sources": _array(_roster_source_schema(labelled=True))},
    ["candidate_name", "sources"],
)

SET_RACE_IDENTITY_TOOL = _tool(
    "set_race_identity",
    "Record the locked race identity and contest stage used for roster verification.",
    {
        "office": _str(),
        "state": _str(),
        "district": _str(),
        "contest_stage": {"type": "string", "enum": CONTEST_STAGE_VALUES},
        "election_date": _str(),
        "primary_status": _str(),
        "primary_date": _str(
            "The date this contest's primary was held, or is scheduled for, as YYYY-MM-DD. Give it whenever "
            "the evidence states it, for a primary already held as well as an upcoming one. Omit it when "
            "the contest has no party primary at all, as in Louisiana, where the jungle primary is the "
            "general election itself."
        ),
        "official_roster_source_url": _str(),
        "known_incumbent": _str(),
        "known_ineligible_or_not_running": _array(_str()),
    },
    ["contest_stage"],
)

FINALIZE_ROSTER_TOOL = _tool(
    "finalize_roster",
    "Atomically submit and finish the complete active roster after research. Every proposed "
    "candidate must have current-cycle exact-contest evidence, and retrieved authoritative evidence "
    "must prove the roster itself is complete. Existing profiles are preserved by name while wrong "
    "or omitted entries are removed. Declare the contest_stage this roster belongs to: a "
    "pre-primary field and a general-election field are different sets of people, so the stage is "
    "part of the roster you are submitting.",
    {
        "summary": _str("Brief description of the authoritative roster and contest stage used."),
        "contest_stage": {
            "type": "string",
            "enum": CONTEST_STAGE_VALUES,
            "description": (
                "The contest stage this roster is the field for, as of now. If the primary has been held and "
                "these are the general-election candidates, this is post_primary_general even when the stored "
                "value still says pre_primary. This overwrites the stored stage, so state it from current "
                "evidence rather than repeating the stale value."
            ),
        },
        "candidates": {
            "type": "array",
            "description": "The complete final active roster extracted from the cited completeness sources.",
            "minItems": 1,
            "maxItems": 8,
            "items": _object(
                {
                    "name": _str(),
                    "party": _str(),
                    "incumbent": {"type": "boolean"},
                    "roster_sources": {
                        "type": "array",
                        "description": (
                            "Optional additional observed sources for this candidate. A fetched completeness source that "
                            "names the candidate is automatically reused as membership evidence."
                        ),
                        "items": _roster_source_schema(required=["url", "title"]),
                    },
                },
                ["name", "party"],
            ),
        },
        "source_candidate_names": {
            "type": "array",
            "description": (
                "Every candidate name extracted from the completeness evidence; must match candidates. Middle "
                "initials and suffixes may differ."
            ),
            "items": _str(),
        },
        "completeness_sources": {
            "type": "array",
            "description": (
                "Retrieved official roster/ballot sources, the Ballotpedia race page, or retrieved reputable "
                "news reports whose evidence quotes the complete qualified candidate list for this exact "
                "contest and names every active candidate. Fetch the page first — search snippets are rejected."
            ),
            "items": _roster_source_schema(
                notes={"evidence_text": "Alias for evidence."}, required=["url", "title", "evidence"]
            ),
        },
    },
    ["summary", "contest_stage", "candidates", "source_candidate_names", "completeness_sources"],
)

ROSTER_TOOLS: List[Dict] = [
    ADD_CANDIDATE_TOOL,
    REMOVE_CANDIDATE_TOOL,
    RENAME_CANDIDATE_TOOL,
    SET_CANDIDATE_ROSTER_SOURCES_TOOL,
    SET_RACE_IDENTITY_TOOL,
    FINALIZE_ROSTER_TOOL,
]

# ---------------------------------------------------------------------------
# Candidate field / summary tools
# ---------------------------------------------------------------------------

SET_CANDIDATE_FIELD_TOOL = _tool(
    "set_candidate_field",
    "Update a scalar field on a candidate. Allowed fields: party, incumbent, website, image_url.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "field": {"type": "string", "enum": ["party", "incumbent", "website", "image_url"], "description": "Field to update."},
        "value": {"description": "New value for the field."},
    },
    ["candidate_name", "field", "value"],
)

SET_CANDIDATE_SUMMARY_TOOL = _tool(
    "set_candidate_summary",
    "Rewrite a candidate's biographical summary. Keep it 2-3 sentences, nonpartisan.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "summary": _str("New 2-3 sentence nonpartisan summary."),
        "sources": {"type": "array", "description": "Source URLs for the summary.", "items": _simple_source_schema()},
    },
    ["candidate_name", "summary"],
)

FINALIZE_METADATA_TOOL = _tool(
    "finalize_metadata",
    "Atomically submit the race description and a sourced biographical summary for every active "
    "candidate. Use this after research so findings cannot be lost when the phase reaches its turn "
    "limit.",
    {
        "description": _str("A sourced, nonpartisan 3-4 sentence description of this exact race."),
        "description_sources": {"type": "array", "minItems": 1, "items": _simple_source_schema(required=["url"])},
        "candidates": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": _object(
                {
                    "name": _str(),
                    "summary": _str("A factual, nonpartisan 2-3 sentence biography."),
                    "sources": {"type": "array", "minItems": 1, "items": _simple_source_schema(required=["url"])},
                },
                ["name", "summary", "sources"],
            ),
        },
    },
    ["description", "description_sources", "candidates"],
)

CANDIDATE_TOOLS: List[Dict] = [SET_CANDIDATE_FIELD_TOOL, SET_CANDIDATE_SUMMARY_TOOL]

# ---------------------------------------------------------------------------
# Career, education, and social media tools
# ---------------------------------------------------------------------------

ADD_CAREER_ENTRY_TOOL = _tool(
    "add_career_entry",
    "Add a career history entry to a candidate's profile.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "title": _str("Role or position title."),
        "organization": _str("Employer or body."),
        "start_year": {"type": ["integer", "null"], "description": "Year started. Send null if unknown — never 0."},
        "end_year": {"type": ["integer", "null"], "description": "Year ended. Send null if current or unknown — never 0."},
        "description": _str("Brief description of the role."),
    },
    ["candidate_name", "title", "organization"],
)

ADD_EDUCATION_ENTRY_TOOL = _tool(
    "add_education_entry",
    "Add an education entry to a candidate's profile.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "institution": _str("School or university name."),
        "degree": _str("Degree type (e.g. 'Bachelor of Arts', 'Juris Doctor')."),
        "field": {"type": ["string", "null"], "description": "Major or field of study. Send null if unknown."},
        "year": {"type": ["integer", "null"], "description": "Graduation year. Send null if unknown — never 0."},
    },
    ["candidate_name", "institution", "degree"],
)

SET_SOCIAL_MEDIA_TOOL = _tool(
    "set_social_media",
    "Set a social media URL for a candidate (e.g. twitter, facebook, instagram).",
    {
        "candidate_name": _CANDIDATE_NAME,
        "platform": _str("Platform name (e.g. 'twitter', 'facebook', 'instagram')."),
        "url": _str("Full URL to the candidate's profile."),
    },
    ["candidate_name", "platform", "url"],
)

REMOVE_CAREER_ENTRY_TOOL = _tool(
    "remove_career_entry",
    "Remove a single career history entry from a candidate's profile by matching title and "
    "organization. Use this to surgically delete a fabricated or incorrect entry without disturbing "
    "the rest of the career history.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "organization": _str("Organization name to match (case-insensitive, partial match ok)."),
    },
    ["candidate_name", "organization"],
)

UPDATE_CAREER_ENTRY_TOOL = _tool(
    "update_career_entry",
    "Update specific fields of an existing career history entry in-place, matched by organization "
    "name. Use this to correct dates, title, or description without removing and re-adding the "
    "entry. Only provided fields are changed.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "organization": _str("Organization name to match (case-insensitive, partial match ok)."),
        "title": _str("Corrected role title (omit if unchanged)."),
        "start_year": {
            "type": ["integer", "null"],
            "description": "Corrected start year (omit if unchanged). Send null if unknown — never 0.",
        },
        "end_year": {
            "type": ["integer", "null"],
            "description": "Corrected end year (omit if unchanged). Send null if unknown — never 0.",
        },
        "description": _str("Corrected description (omit if unchanged)."),
    },
    ["candidate_name", "organization"],
)

UPDATE_EDUCATION_ENTRY_TOOL = _tool(
    "update_education_entry",
    "Update specific fields of an existing education entry in-place, matched by institution name. "
    "Use this to fill in a missing field or year without removing and re-adding the entry. Only "
    "provided fields are changed.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "institution": _str("Institution name to match (case-insensitive, partial match ok)."),
        "degree": _str("Corrected degree type (omit if unchanged)."),
        "field": {
            "type": ["string", "null"],
            "description": "Corrected field of study (omit if unchanged). Send null if unknown.",
        },
        "year": {
            "type": ["integer", "null"],
            "description": "Corrected graduation year (omit if unchanged). Send null if unknown — never 0.",
        },
    },
    ["candidate_name", "institution"],
)

CLEAR_CAREER_TOOL = _tool(
    "clear_career_history",
    "Clear ALL career history entries for a candidate before re-adding correct data. Prefer "
    "remove_career_entry for single-entry corrections.",
    {"candidate_name": _CANDIDATE_NAME},
    ["candidate_name"],
)

CLEAR_EDUCATION_TOOL = _tool(
    "clear_education",
    "Clear all education entries for a candidate before re-adding correct data.",
    {"candidate_name": _CANDIDATE_NAME},
    ["candidate_name"],
)

BACKGROUND_TOOLS: List[Dict] = [
    ADD_CAREER_ENTRY_TOOL,
    REMOVE_CAREER_ENTRY_TOOL,
    UPDATE_CAREER_ENTRY_TOOL,
    ADD_EDUCATION_ENTRY_TOOL,
    UPDATE_EDUCATION_ENTRY_TOOL,
    SET_SOCIAL_MEDIA_TOOL,
    CLEAR_CAREER_TOOL,
    CLEAR_EDUCATION_TOOL,
]

# ---------------------------------------------------------------------------
# Issue stance tool
# ---------------------------------------------------------------------------

SET_ISSUE_STANCE_TOOL = _tool(
    "set_issue_stance",
    "Set or update a candidate's stance on a canonical issue.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "issue": _str("Canonical issue name (e.g. 'Healthcare')."),
        "stance": _str("1-2 sentence position description."),
        "confidence": {"type": "string", "enum": ["high", "medium", "low"], "description": "Confidence level."},
        "sources": {"type": "array", "description": "Source URLs supporting this stance.", "items": _simple_source_schema()},
    },
    ["candidate_name", "issue", "stance", "confidence"],
)

ISSUE_TOOLS: List[Dict] = [SET_ISSUE_STANCE_TOOL]

# ---------------------------------------------------------------------------
# Record tools (summary setters + links)
# ---------------------------------------------------------------------------

SET_DONOR_SUMMARY_TOOL = _tool(
    "set_donor_summary",
    "Set a candidate's campaign finance summary text and source link.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "summary": _str("2-3 sentence summary of who funds the candidate. Do not include inline 'Sources:' text."),
        "source_url": _str("URL to full donor data (OpenSecrets, FEC, state portal, etc.)."),
        "sources": {
            "type": "array",
            "description": "Structured finance sources supporting the donor summary.",
            "items": _object(
                {
                    "url": _str(),
                    "type": _str("Use finance for campaign-finance records."),
                    "title": _str(),
                    "description": _str(),
                    "published_at": _str(),
                },
                ["url"],
            ),
        },
    },
    ["candidate_name", "summary"],
)

SET_VOTING_SUMMARY_TOOL = _tool(
    "set_voting_summary",
    "Set a candidate's voting record summary text and source link.",
    {
        "candidate_name": _CANDIDATE_NAME,
        "summary": _str(
            "2-3 sentence summary of the candidate's voting patterns. Do not include inline 'Sources:' text " "or raw URLs."
        ),
        "source_url": _str("Best single URL for the full voting record (VoteSmart, GovTrack, legislature, etc.)."),
        "sources": {
            "type": "array",
            "description": "Structured sources supporting the voting summary.",
            "items": _object(
                {
                    "url": _str(),
                    "type": _str(
                        "Use website, government, news, or finance. Put VoteSmart pages under website and "
                        "GovTrack/legislature pages under government."
                    ),
                    "title": _str(),
                    "description": _str(),
                    "published_at": _str(),
                },
                ["url"],
            ),
        },
    },
    ["candidate_name", "summary"],
)

ADD_LINK_TOOL = _tool(
    "add_candidate_link",
    "Add a high-value reference link to a candidate's profile (Ballotpedia, Wikipedia, OpenSecrets, " "etc.).",
    {
        "candidate_name": _CANDIDATE_NAME,
        "url": _str("Full URL."),
        "title": _str("Human-readable page title."),
        "type": {
            "type": "string",
            "enum": ["finance", "ballotpedia", "wiki", "official", "legislature", "votesmart", "govtrack", "news", "other"],
            "description": "Link category.",
        },
    },
    ["candidate_name", "url", "title", "type"],
)

REMOVE_CANDIDATE_SOURCE_URL_TOOL = _tool(
    "remove_candidate_source_url",
    "Remove a broken, duplicate, stale, or low-value URL from one candidate's summary sources, "
    "issue sources, donor/voting sources, scalar source URLs, and reference links. If it is the "
    "last source for a substantive issue stance, add a replacement source before removing it.",
    {"candidate_name": _CANDIDATE_NAME, "url": _str("Exact URL to remove from the candidate profile.")},
    ["candidate_name", "url"],
)

RECORD_TOOLS: List[Dict] = [
    SET_DONOR_SUMMARY_TOOL,
    SET_VOTING_SUMMARY_TOOL,
    ADD_LINK_TOOL,
    REMOVE_CANDIDATE_SOURCE_URL_TOOL,
]

# ---------------------------------------------------------------------------
# Race-level tools
# ---------------------------------------------------------------------------

ADD_POLL_TOOL = _tool(
    "add_poll",
    "Add a new poll to the race's polling data.",
    {
        "pollster": _str("Polling organization name only; never append the voter population (LV/RV)."),
        "date": _str("Date of poll (YYYY-MM-DD)."),
        "sample_size": {"type": "integer", "description": "Number of respondents."},
        "matchups": {
            "type": "array",
            "description": (
                "Use an empty list only when the source confirms a poll but does not publish numeric candidate " "percentages."
            ),
            "items": _object(
                {
                    "candidates": {"type": "array", "items": _str(), "minItems": 1},
                    "percentages": {"type": "array", "items": {"type": "number"}, "minItems": 1},
                },
                ["candidates", "percentages"],
            ),
        },
        "source_url": _str("URL to poll source."),
    },
    ["pollster", "date", "matchups", "source_url"],
)

REMOVE_POLL_TOOL = _tool(
    "remove_poll",
    "Remove an invalid poll entry: a duplicate copy of the same survey, a malformed record with "
    "null/missing result data, a non-poll result, or a poll proven to concern a different contest. "
    "Never remove a distinct survey because a newer poll exists (an older release from the same "
    "pollster is still a valid poll). Identify the poll by pollster name and date.",
    {
        "pollster": _str("Name of the polling organization whose entry should be removed."),
        "date": _str(
            "Poll end date (YYYY-MM-DD). Required when the pollster has more than one stored survey; only "
            "that survey is removed."
        ),
        "reason": _str(
            "Why the entry is invalid (e.g. 'duplicate of the same survey', 'null result data', 'election "
            "results, not a poll')."
        ),
    },
    ["pollster", "reason"],
)

UPDATE_RACE_FIELD_TOOL = _tool(
    "update_race_field",
    "Update a race-level field. Allowed fields: description, office, election_date, polling_note, "
    "ballotpedia_url, register_to_vote_url, how_to_vote_url, contest_stage.",
    {
        "field": {
            "type": "string",
            "enum": [
                "description",
                "office",
                "election_date",
                "polling_note",
                "ballotpedia_url",
                "register_to_vote_url",
                "how_to_vote_url",
                "contest_stage",
            ],
            "description": "Field to update.",
        },
        "value": _str("New value."),
    },
    ["field", "value"],
)

RACE_TOOLS: List[Dict] = [ADD_POLL_TOOL, REMOVE_POLL_TOOL, UPDATE_RACE_FIELD_TOOL]


def _restricted_race_field_tool(fields: List[str], description: str) -> Dict:
    return {
        "type": "function",
        "function": {
            "name": "update_race_field",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "enum": fields, "description": "Field to update."},
                    "value": {"type": "string", "description": "New value."},
                },
                "required": ["field", "value"],
            },
        },
    }


DESCRIPTION_TOOLS: List[Dict] = [_restricted_race_field_tool(["description"], "Update the race description.")]
POLLING_TOOLS: List[Dict] = [
    ADD_POLL_TOOL,
    REMOVE_POLL_TOOL,
    _restricted_race_field_tool(["polling_note"], "Update the race polling note."),
]

SET_FORECAST_TOOL = _tool(
    "set_forecast",
    "Set the race-level informational forecast based only on existing race data.",
    {
        "predicted_winner_name": _str("Predicted winning candidate name, or empty if unknown."),
        "predicted_winner_party": _str("Predicted winning party, or empty if unknown."),
        "win_probability": {"type": "number", "minimum": 0, "maximum": 1},
        "party_probabilities": {
            "type": "object",
            "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
            "description": "Party-level win probabilities keyed by normalized party name.",
        },
        "margin_estimate": {"type": "number", "description": "Estimated winner margin in percentage points."},
        "rating": {
            "type": "string",
            "enum": ["safe_d", "likely_d", "lean_d", "tilt_d", "tossup", "tilt_r", "lean_r", "likely_r", "safe_r", "other"],
        },
        "confidence": {"type": "string", "enum": ["high", "medium", "low", "unknown"]},
        "rationale": _str("Brief nonpartisan rationale."),
        "takeaway": _str(
            "Concise, 1-sentence forecast takeaway summary (e.g., 'Democrats are slightly favored in this "
            "highly competitive race...')."
        ),
        "key_reasons": _array(
            _str(),
            "List of the 2-3 most important analytical reasons supporting this forecast (e.g., incumbency "
            "advantage, recent poll lead, national environment).",
        ),
        "uncertainty": _str(
            "A single sentence highlighting key caveats or sources of uncertainty (e.g., lack of polling, "
            "strong third-party candidates)."
        ),
        "based_on_poll_count": {"type": "integer", "minimum": 0},
        "source_urls": _array(_str()),
        "evidence_lineage": {
            "type": "array",
            "description": "Claim-to-source mappings for material forecast reasons.",
            "items": _object(
                {
                    "claim": _str(),
                    "source_url": _str(),
                    "kind": {"type": "string", "enum": ["polling", "market", "finance", "race_context", "other"]},
                    "inferred": {"type": "boolean"},
                },
                ["claim", "source_url"],
            ),
        },
    },
    ["rating", "confidence", "rationale", "based_on_poll_count", "party_probabilities", "source_urls", "evidence_lineage"],
)

FORECAST_TOOLS: List[Dict] = [SET_FORECAST_TOOL]

SUBMIT_FORECAST_ESTIMATE_TOOL = _tool(
    "submit_forecast_estimate",
    "Submit your own independent estimate of who wins this race. Numbers only; no prose.",
    {
        "party_probabilities": {
            "type": "object",
            "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
            "description": "Each party's probability of winning, keyed by party name. Should sum to about 1.",
        },
        "candidate_probabilities": {
            "type": "object",
            "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
            "description": (
                "Only when every candidate shares one party: each candidate's probability of winning, keyed by "
                "the exact roster name. Should sum to about 1."
            ),
        },
        "margin_estimate": {
            "type": "number",
            "description": (
                "Expected winning margin, in percentage points, for the party or candidate you think most " "likely to win."
            ),
        },
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "key_considerations": {
            "type": "array",
            "items": _str(),
            "maxItems": 3,
            "description": "The two or three considerations that most drove your estimate, one short sentence each.",
        },
    },
    ["confidence"],
)

FORECAST_PANEL_TOOLS: List[Dict] = [SUBMIT_FORECAST_ESTIMATE_TOOL]
VOTER_RESOURCE_TOOLS: List[Dict] = [
    _restricted_race_field_tool(
        ["ballotpedia_url", "register_to_vote_url", "how_to_vote_url"],
        "Update a verified voter-resource URL.",
    )
]

RECORD_RACE_RESULT_TOOL = _tool(
    "record_race_result",
    "Record what sources report about this general election. Rejected calls explain what to fix.",
    {
        "status": {
            "type": "string",
            "enum": ["not_yet_reported", "counting", "too_close", "called", "runoff_required", "rcv_pending", "certified"],
        },
        "winner_name": _str("Exact roster name. Only for called or certified."),
        "called_by": _str("The organization that projected the winner, such as AP."),
        "called_at": _str("ISO 8601 time of the call."),
        "pct_reporting": {"type": "number", "description": "Estimated share of votes counted, 0-100."},
        "runoff_date": _str("YYYY-MM-DD, only for runoff_required."),
        "correction_note": _str(
            "Why the previously recorded call or count was wrong. Omit if nothing was recorded or nothing " "was wrong."
        ),
        "candidates": {
            "type": "array",
            "description": (
                "Counts copied exactly from a page read this run. A called race whose pages print no counts may "
                "omit this; every other counted status needs it."
            ),
            "items": _object({"name": _str(), "votes": {"type": "integer"}, "pct": {"type": "number"}}, ["name"]),
        },
        "sources": _array(
            _object(
                {
                    "url": _str(),
                    "type": {"type": "string", "enum": ["news", "government"]},
                    "title": _str(),
                    "published_at": _str(),
                },
                ["url", "type"],
            )
        ),
    },
    ["status", "sources"],
)

# ---------------------------------------------------------------------------
# Read-only verification tool
# ---------------------------------------------------------------------------

READ_PROFILE_TOOL = _tool(
    "read_profile",
    "Read the current state of the race profile JSON. Use this to verify your edits took effect or "
    "to check what data already exists.",
    {
        "section": {
            "type": "string",
            "enum": ["full", "candidate", "candidates", "issues", "polling", "meta"],
            "description": "Which section to read. Use 'issues' for a compact issues-only view.",
        },
        "candidate_name": _str("Exact candidate name. Required when section is 'candidate'."),
    },
    ["section"],
)
