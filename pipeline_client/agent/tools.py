"""OpenRouter/OpenAI-compatible function-calling tool schemas for the research agent.

All editing-tool JSON schemas live here so that ``agent.py`` stays focused on
orchestration logic.  Import the individual constants or the aggregate lists.
"""

from typing import Dict, List

from shared.models import ContestStage

from .roster_contract import QUALIFYING_SOURCE_CLASS_VALUES, RETRIEVAL_STATUS_VALUES

#: Stage values offered to the model. Derived from the canonical enum so the
#: schema cannot advertise a stage the tool rejects, or omit one it accepts —
#: a stage the model is never shown is a stage it can never produce.
CONTEST_STAGE_VALUES: List[str] = [stage.value for stage in ContestStage]

# ---------------------------------------------------------------------------
# Web search / page fetch
# ---------------------------------------------------------------------------

SEARCH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web for current information about candidates, "
            "elections, and political positions. Returns a list of search "
            "results with titles, snippets, and URLs."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query to execute.",
                }
            },
            "required": ["query"],
        },
    },
}

FINISH_NO_CHANGES_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "finish_no_changes",
        "description": (
            "End this maintenance phase immediately after exactly one current web search found no material "
            "change. Use only when the stored data remains correct; otherwise continue normal research and edits."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string"},
                "evidence_url": {"type": "string"},
            },
            "required": ["reason", "evidence_url"],
        },
    },
}

FETCH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "fetch_page",
        "description": (
            "Fetch the full text content of a web page. Use this when a search "
            "result URL looks promising but you need more detail than the snippet "
            "provides — e.g. to read a full article, find an image URL embedded "
            "in a page, or extract specific data from a government site. "
            "Returns the page's readable text (HTML stripped), truncated to ~8000 characters."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The full URL to fetch.",
                }
            },
            "required": ["url"],
        },
    },
}

BALLOTPEDIA_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "ballotpedia_lookup",
        "description": (
            "Look up a political candidate on Ballotpedia and return structured data "
            "directly from their page — without needing to spend a web search or parse HTML. "
            "Returns: a bio extract (intro paragraph), a list of useful external links "
            "(campaign website, FEC profile, VoteSmart, OpenSecrets, social media), "
            "a thumbnail image URL, and the Ballotpedia page URL. "
            "Use this early in research for any candidate to quickly gather their "
            "official website, finance links, and a clean biography."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {
                    "type": "string",
                    "description": "Full name of the candidate to look up (e.g. 'Tom Cotton').",
                }
            },
            "required": ["candidate_name"],
        },
    },
}

BALLOTPEDIA_ELECTION_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "ballotpedia_election_lookup",
        "description": (
            "Fetch a Ballotpedia election page as advisory roster evidence. Its extracted candidate list may "
            "be stale, from a prior cycle or primary, or drawn from an unrelated table. Compare its page URL, "
            "description, and election date with current official election-authority or party qualification "
            "sources before editing the roster. Never add or remove candidates from this result alone. "
            "Returns: found (bool), page_url, candidates list [{name, party, incumbent}], "
            "and a short description paragraph."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "race_id": {
                    "type": "string",
                    "description": "The race identifier (e.g. 'ar-senate-2026', 'ga-governor-2026').",
                }
            },
            "required": ["race_id"],
        },
    },
}

IMAGE_SEARCH_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "web_image_search",
        "description": (
            "Search the web for candidate headshot images. Returns a list of "
            "search results containing direct image URLs (imageUrl), titles, and parent website links."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query to execute (e.g. 'Tommy Tuberville headshot').",
                }
            },
            "required": ["query"],
        },
    },
}

# ---------------------------------------------------------------------------
# Roster editing tools
# ---------------------------------------------------------------------------

ADD_CANDIDATE_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "add_candidate",
        "description": "Add a new candidate to the race. Use when a new entrant has joined the race.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Full name of the candidate."},
                "party": {"type": "string", "description": "Party affiliation (e.g. 'Democratic', 'Republican')."},
                "incumbent": {"type": "boolean", "description": "Whether this candidate is the incumbent."},
                "roster_sources": {
                    "type": "array",
                    "description": "Current-cycle sources proving this candidate is active in this exact race.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {
                                "type": "string",
                                "enum": QUALIFYING_SOURCE_CLASS_VALUES,
                            },
                            "title": {"type": "string"},
                            "evidence": {"type": "string", "description": "Short note explaining what the source confirms."},
                            "evidence_text": {"type": "string", "description": "Alias for evidence."},
                            "text": {"type": "string", "description": "Search-result evidence text; alias for evidence."},
                            "snippet": {"type": "string", "description": "Search-result snippet; alias for evidence."},
                            "context": {
                                "type": "string",
                                "description": "Quoted/search-result context; alias for evidence.",
                            },
                            "retrieved": {"type": "string", "description": "Search-result retrieval date (ISO-8601)."},
                            "date": {"type": "string", "description": "Source publication date (ISO-8601)."},
                            "published_at": {
                                "type": "string",
                                "description": "Publication, filing, or update date (ISO-8601).",
                            },
                            "race_id": {"type": "string", "description": "Exact race ID supported by this source."},
                            "evidence_tier": {
                                "type": "integer",
                                "description": "1 = fetched official/FEC, 2 = fetched other, 3 = snippet.",
                            },
                            "retrieval_status": {"type": "string", "enum": RETRIEVAL_STATUS_VALUES},
                        },
                        "required": ["url", "title"],
                    },
                },
            },
            "required": ["name", "party", "roster_sources"],
        },
    },
}

REMOVE_CANDIDATE_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "remove_candidate",
        "description": (
            "Remove a candidate. Three paths: (1) they exited this race — give a reason naming the "
            "withdrawal, disqualification, or dated primary loss; (2) wrong_contest=true — evidence puts "
            "them in a different office/district; (3) not_on_roster=true — they never were a candidate "
            "here, evidenced by a roster listing for this race that enumerates the field without them."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Exact name of the candidate to remove."},
                "reason": {"type": "string", "description": "Brief reason for removal (e.g. 'withdrew', 'disqualified')."},
                "wrong_contest": {
                    "type": "boolean",
                    "description": "True only when current evidence proves this entry belongs to another office/district.",
                },
                "not_on_roster": {
                    "type": "boolean",
                    "description": (
                        "True when no evidence supports this candidacy and the best roster listing you have for "
                        "this exact race omits them. Cite that listing in `sources`: its evidence text must name "
                        "at least two other candidates on this profile and must not mention the removed name. "
                        "A page that failed to load, returned nothing, or was truncated does not qualify. "
                        "Cannot be used on the incumbent."
                    ),
                },
                "sources": {
                    "type": "array",
                    "description": (
                        "Evidence for the removal: a wrong-contest proof, or (with not_on_roster) the roster "
                        "listing for this race that enumerates the field without the candidate."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string", "enum": QUALIFYING_SOURCE_CLASS_VALUES},
                            "title": {"type": "string"},
                            "evidence": {"type": "string"},
                            "evidence_text": {"type": "string", "description": "Alias for evidence."},
                            "text": {"type": "string", "description": "Search-result evidence text; alias for evidence."},
                            "snippet": {"type": "string", "description": "Search-result snippet; alias for evidence."},
                            "context": {
                                "type": "string",
                                "description": "Quoted/search-result context; alias for evidence.",
                            },
                            "retrieved": {"type": "string", "description": "Search-result retrieval date (ISO-8601)."},
                            "date": {"type": "string", "description": "Source publication date (ISO-8601)."},
                            "published_at": {"type": "string"},
                            "race_id": {"type": "string"},
                            "evidence_tier": {
                                "type": "integer",
                                "description": "1 = fetched official/FEC, 2 = fetched other, 3 = snippet.",
                            },
                            "retrieval_status": {"type": "string", "enum": RETRIEVAL_STATUS_VALUES},
                        },
                    },
                },
            },
            "required": ["name"],
        },
    },
}

RENAME_CANDIDATE_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "rename_candidate",
        "description": "Correct a candidate's name (e.g. fix spelling, use formal name).",
        "parameters": {
            "type": "object",
            "properties": {
                "old_name": {"type": "string", "description": "Current name in the profile."},
                "new_name": {"type": "string", "description": "Corrected name."},
            },
            "required": ["old_name", "new_name"],
        },
    },
}

SET_CANDIDATE_ROSTER_SOURCES_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_candidate_roster_sources",
        "description": "Set source evidence proving that a candidate belongs on the current roster.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "sources": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {
                                "type": "string",
                                "enum": QUALIFYING_SOURCE_CLASS_VALUES,
                            },
                            "title": {"type": "string"},
                            "evidence": {"type": "string"},
                            "evidence_text": {"type": "string", "description": "Alias for evidence."},
                            "text": {"type": "string", "description": "Search-result evidence text; alias for evidence."},
                            "snippet": {"type": "string", "description": "Search-result snippet; alias for evidence."},
                            "context": {
                                "type": "string",
                                "description": "Quoted/search-result context; alias for evidence.",
                            },
                            "retrieved": {"type": "string", "description": "Search-result retrieval date (ISO-8601)."},
                            "date": {"type": "string", "description": "Source publication date (ISO-8601)."},
                            "published_at": {"type": "string"},
                            "race_id": {"type": "string"},
                            "evidence_tier": {
                                "type": "integer",
                                "description": "1 = fetched official/FEC, 2 = fetched other, 3 = snippet.",
                            },
                            "retrieval_status": {"type": "string", "enum": RETRIEVAL_STATUS_VALUES},
                        },
                    },
                },
            },
            "required": ["candidate_name", "sources"],
        },
    },
}

SET_RACE_IDENTITY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_race_identity",
        "description": "Record the locked race identity and contest stage used for roster verification.",
        "parameters": {
            "type": "object",
            "properties": {
                "office": {"type": "string"},
                "state": {"type": "string"},
                "district": {"type": "string"},
                "contest_stage": {"type": "string", "enum": CONTEST_STAGE_VALUES},
                "election_date": {"type": "string"},
                "primary_status": {"type": "string"},
                "primary_date": {
                    "type": "string",
                    "description": (
                        "The date this contest's primary was held, or is scheduled for, as YYYY-MM-DD. Give it "
                        "whenever the evidence states it, for a primary already held as well as an upcoming one. "
                        "Omit it when the contest has no party primary at all, as in Louisiana, where the jungle "
                        "primary is the general election itself."
                    ),
                },
                "official_roster_source_url": {"type": "string"},
                "known_incumbent": {"type": "string"},
                "known_ineligible_or_not_running": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["contest_stage"],
        },
    },
}

FINALIZE_ROSTER_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "finalize_roster",
        "description": (
            "Atomically submit and finish the complete active roster after research. Every proposed candidate must "
            "have current-cycle exact-contest evidence, and retrieved authoritative evidence must prove the roster "
            "itself is complete. Existing profiles are preserved by name while wrong or omitted entries are removed. "
            "Declare the contest_stage this roster belongs to: a pre-primary field and a general-election field are "
            "different sets of people, so the stage is part of the roster you are submitting."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Brief description of the authoritative roster and contest stage used.",
                },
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
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "party": {"type": "string"},
                            "incumbent": {"type": "boolean"},
                            "roster_sources": {
                                "type": "array",
                                "description": (
                                    "Optional additional observed sources for this candidate. A fetched completeness "
                                    "source that names the candidate is automatically reused as membership evidence."
                                ),
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "url": {"type": "string"},
                                        "type": {"type": "string"},
                                        "title": {"type": "string"},
                                        "evidence": {"type": "string"},
                                        "evidence_text": {"type": "string"},
                                        "text": {"type": "string"},
                                        "snippet": {"type": "string"},
                                        "context": {"type": "string"},
                                        "retrieved": {"type": "string"},
                                        "date": {"type": "string"},
                                        "published_at": {"type": "string"},
                                        "race_id": {"type": "string"},
                                        "evidence_tier": {
                                            "type": "integer",
                                            "description": "1 = fetched official/FEC, 2 = fetched other, 3 = snippet.",
                                        },
                                        "retrieval_status": {"type": "string", "enum": RETRIEVAL_STATUS_VALUES},
                                    },
                                    "required": ["url", "title"],
                                },
                            },
                        },
                        "required": ["name", "party"],
                    },
                },
                "source_candidate_names": {
                    "type": "array",
                    "description": (
                        "Every candidate name extracted from the completeness evidence; must match candidates. "
                        "Middle initials and suffixes may differ."
                    ),
                    "items": {"type": "string"},
                },
                "completeness_sources": {
                    "type": "array",
                    "description": (
                        "Retrieved official roster/ballot sources, the Ballotpedia race page, or retrieved reputable "
                        "news reports whose evidence quotes the complete qualified candidate list for this exact "
                        "contest and names every active candidate. Fetch the page first — search snippets are rejected."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string"},
                            "title": {"type": "string"},
                            "evidence": {"type": "string"},
                            "evidence_text": {"type": "string", "description": "Alias for evidence."},
                            "text": {"type": "string"},
                            "snippet": {"type": "string"},
                            "context": {"type": "string"},
                            "retrieved": {"type": "string"},
                            "date": {"type": "string"},
                            "published_at": {"type": "string"},
                            "race_id": {"type": "string"},
                            "evidence_tier": {
                                "type": "integer",
                                "description": "1 = fetched official/FEC, 2 = fetched other, 3 = snippet.",
                            },
                            "retrieval_status": {"type": "string", "enum": RETRIEVAL_STATUS_VALUES},
                        },
                        "required": ["url", "title", "evidence"],
                    },
                },
            },
            "required": ["summary", "contest_stage", "candidates", "source_candidate_names", "completeness_sources"],
        },
    },
}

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

SET_CANDIDATE_FIELD_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_candidate_field",
        "description": ("Update a scalar field on a candidate. Allowed fields: party, incumbent, " "website, image_url."),
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "field": {
                    "type": "string",
                    "enum": ["party", "incumbent", "website", "image_url"],
                    "description": "Field to update.",
                },
                "value": {"description": "New value for the field."},
            },
            "required": ["candidate_name", "field", "value"],
        },
    },
}

SET_CANDIDATE_SUMMARY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_candidate_summary",
        "description": "Rewrite a candidate's biographical summary. Keep it 2-3 sentences, nonpartisan.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "summary": {"type": "string", "description": "New 2-3 sentence nonpartisan summary."},
                "sources": {
                    "type": "array",
                    "description": "Source URLs for the summary.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string"},
                            "title": {"type": "string"},
                        },
                    },
                },
            },
            "required": ["candidate_name", "summary"],
        },
    },
}

FINALIZE_METADATA_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "finalize_metadata",
        "description": (
            "Atomically submit the race description and a sourced biographical summary for every active candidate. "
            "Use this after research so findings cannot be lost when the phase reaches its turn limit."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "description": {
                    "type": "string",
                    "description": "A sourced, nonpartisan 3-4 sentence description of this exact race.",
                },
                "description_sources": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string"},
                            "title": {"type": "string"},
                        },
                        "required": ["url"],
                    },
                },
                "candidates": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "summary": {
                                "type": "string",
                                "description": "A factual, nonpartisan 2-3 sentence biography.",
                            },
                            "sources": {
                                "type": "array",
                                "minItems": 1,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "url": {"type": "string"},
                                        "type": {"type": "string"},
                                        "title": {"type": "string"},
                                    },
                                    "required": ["url"],
                                },
                            },
                        },
                        "required": ["name", "summary", "sources"],
                    },
                },
            },
            "required": ["description", "description_sources", "candidates"],
        },
    },
}

CANDIDATE_TOOLS: List[Dict] = [SET_CANDIDATE_FIELD_TOOL, SET_CANDIDATE_SUMMARY_TOOL]

# ---------------------------------------------------------------------------
# Career, education, and social media tools
# ---------------------------------------------------------------------------

ADD_CAREER_ENTRY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "add_career_entry",
        "description": "Add a career history entry to a candidate's profile.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "title": {"type": "string", "description": "Role or position title."},
                "organization": {"type": "string", "description": "Employer or body."},
                "start_year": {"type": ["integer", "null"], "description": "Year started. Send null if unknown — never 0."},
                "end_year": {
                    "type": ["integer", "null"],
                    "description": "Year ended. Send null if current or unknown — never 0.",
                },
                "description": {"type": "string", "description": "Brief description of the role."},
            },
            "required": ["candidate_name", "title", "organization"],
        },
    },
}

ADD_EDUCATION_ENTRY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "add_education_entry",
        "description": "Add an education entry to a candidate's profile.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "institution": {"type": "string", "description": "School or university name."},
                "degree": {"type": "string", "description": "Degree type (e.g. 'Bachelor of Arts', 'Juris Doctor')."},
                "field": {"type": ["string", "null"], "description": "Major or field of study. Send null if unknown."},
                "year": {"type": ["integer", "null"], "description": "Graduation year. Send null if unknown — never 0."},
            },
            "required": ["candidate_name", "institution", "degree"],
        },
    },
}

SET_SOCIAL_MEDIA_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_social_media",
        "description": "Set a social media URL for a candidate (e.g. twitter, facebook, instagram).",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "platform": {"type": "string", "description": "Platform name (e.g. 'twitter', 'facebook', 'instagram')."},
                "url": {"type": "string", "description": "Full URL to the candidate's profile."},
            },
            "required": ["candidate_name", "platform", "url"],
        },
    },
}

REMOVE_CAREER_ENTRY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "remove_career_entry",
        "description": (
            "Remove a single career history entry from a candidate's profile by matching "
            "title and organization. Use this to surgically delete a fabricated or incorrect "
            "entry without disturbing the rest of the career history."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "organization": {
                    "type": "string",
                    "description": "Organization name to match (case-insensitive, partial match ok).",
                },
            },
            "required": ["candidate_name", "organization"],
        },
    },
}

UPDATE_CAREER_ENTRY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "update_career_entry",
        "description": (
            "Update specific fields of an existing career history entry in-place, matched by "
            "organization name. Use this to correct dates, title, or description without "
            "removing and re-adding the entry. Only provided fields are changed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "organization": {
                    "type": "string",
                    "description": "Organization name to match (case-insensitive, partial match ok).",
                },
                "title": {"type": "string", "description": "Corrected role title (omit if unchanged)."},
                "start_year": {
                    "type": ["integer", "null"],
                    "description": "Corrected start year (omit if unchanged). Send null if unknown — never 0.",
                },
                "end_year": {
                    "type": ["integer", "null"],
                    "description": "Corrected end year (omit if unchanged). Send null if unknown — never 0.",
                },
                "description": {"type": "string", "description": "Corrected description (omit if unchanged)."},
            },
            "required": ["candidate_name", "organization"],
        },
    },
}

UPDATE_EDUCATION_ENTRY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "update_education_entry",
        "description": (
            "Update specific fields of an existing education entry in-place, matched by "
            "institution name. Use this to fill in a missing field or year without "
            "removing and re-adding the entry. Only provided fields are changed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "institution": {
                    "type": "string",
                    "description": "Institution name to match (case-insensitive, partial match ok).",
                },
                "degree": {"type": "string", "description": "Corrected degree type (omit if unchanged)."},
                "field": {
                    "type": ["string", "null"],
                    "description": "Corrected field of study (omit if unchanged). Send null if unknown.",
                },
                "year": {
                    "type": ["integer", "null"],
                    "description": "Corrected graduation year (omit if unchanged). Send null if unknown — never 0.",
                },
            },
            "required": ["candidate_name", "institution"],
        },
    },
}

CLEAR_CAREER_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "clear_career_history",
        "description": "Clear ALL career history entries for a candidate before re-adding correct data. Prefer remove_career_entry for single-entry corrections.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
            },
            "required": ["candidate_name"],
        },
    },
}

CLEAR_EDUCATION_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "clear_education",
        "description": "Clear all education entries for a candidate before re-adding correct data.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
            },
            "required": ["candidate_name"],
        },
    },
}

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

SET_ISSUE_STANCE_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_issue_stance",
        "description": "Set or update a candidate's stance on a canonical issue.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "issue": {"type": "string", "description": "Canonical issue name (e.g. 'Healthcare')."},
                "stance": {"type": "string", "description": "1-2 sentence position description."},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"], "description": "Confidence level."},
                "sources": {
                    "type": "array",
                    "description": "Source URLs supporting this stance.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string"},
                            "title": {"type": "string"},
                        },
                    },
                },
            },
            "required": ["candidate_name", "issue", "stance", "confidence"],
        },
    },
}

ISSUE_TOOLS: List[Dict] = [SET_ISSUE_STANCE_TOOL]

# ---------------------------------------------------------------------------
# Record tools (summary setters + links)
# ---------------------------------------------------------------------------

SET_DONOR_SUMMARY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_donor_summary",
        "description": "Set a candidate's campaign finance summary text and source link.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "summary": {
                    "type": "string",
                    "description": "2-3 sentence summary of who funds the candidate. Do not include inline 'Sources:' text.",
                },
                "source_url": {
                    "type": "string",
                    "description": "URL to full donor data (OpenSecrets, FEC, state portal, etc.).",
                },
                "sources": {
                    "type": "array",
                    "description": "Structured finance sources supporting the donor summary.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string", "description": "Use finance for campaign-finance records."},
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "published_at": {"type": "string"},
                        },
                        "required": ["url"],
                    },
                },
            },
            "required": ["candidate_name", "summary"],
        },
    },
}

SET_VOTING_SUMMARY_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_voting_summary",
        "description": "Set a candidate's voting record summary text and source link.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "summary": {
                    "type": "string",
                    "description": "2-3 sentence summary of the candidate's voting patterns. Do not include inline 'Sources:' text or raw URLs.",
                },
                "source_url": {
                    "type": "string",
                    "description": "Best single URL for the full voting record (VoteSmart, GovTrack, legislature, etc.).",
                },
                "sources": {
                    "type": "array",
                    "description": "Structured sources supporting the voting summary.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {
                                "type": "string",
                                "description": "Use website, government, news, or finance. Put VoteSmart pages under website and GovTrack/legislature pages under government.",
                            },
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "published_at": {"type": "string"},
                        },
                        "required": ["url"],
                    },
                },
            },
            "required": ["candidate_name", "summary"],
        },
    },
}

ADD_LINK_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "add_candidate_link",
        "description": "Add a high-value reference link to a candidate's profile (Ballotpedia, Wikipedia, OpenSecrets, etc.).",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "url": {"type": "string", "description": "Full URL."},
                "title": {"type": "string", "description": "Human-readable page title."},
                "type": {
                    "type": "string",
                    "enum": [
                        "finance",
                        "ballotpedia",
                        "wiki",
                        "official",
                        "legislature",
                        "votesmart",
                        "govtrack",
                        "news",
                        "other",
                    ],
                    "description": "Link category.",
                },
            },
            "required": ["candidate_name", "url", "title", "type"],
        },
    },
}

REMOVE_CANDIDATE_SOURCE_URL_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "remove_candidate_source_url",
        "description": (
            "Remove a broken, duplicate, stale, or low-value URL from one candidate's "
            "summary sources, issue sources, donor/voting sources, scalar source URLs, "
            "and reference links. If it is the last source for a substantive issue stance, "
            "add a replacement source before removing it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "Exact candidate name."},
                "url": {"type": "string", "description": "Exact URL to remove from the candidate profile."},
            },
            "required": ["candidate_name", "url"],
        },
    },
}

RECORD_TOOLS: List[Dict] = [
    SET_DONOR_SUMMARY_TOOL,
    SET_VOTING_SUMMARY_TOOL,
    ADD_LINK_TOOL,
    REMOVE_CANDIDATE_SOURCE_URL_TOOL,
]

# ---------------------------------------------------------------------------
# Race-level tools
# ---------------------------------------------------------------------------

ADD_POLL_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "add_poll",
        "description": "Add a new poll to the race's polling data.",
        "parameters": {
            "type": "object",
            "properties": {
                "pollster": {
                    "type": "string",
                    "description": "Polling organization name only; never append the voter population (LV/RV).",
                },
                "date": {"type": "string", "description": "Date of poll (YYYY-MM-DD)."},
                "sample_size": {"type": "integer", "description": "Number of respondents."},
                "matchups": {
                    "type": "array",
                    "description": "Use an empty list only when the source confirms a poll but does not publish numeric candidate percentages.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "candidates": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                            "percentages": {"type": "array", "items": {"type": "number"}, "minItems": 1},
                        },
                        "required": ["candidates", "percentages"],
                    },
                },
                "source_url": {"type": "string", "description": "URL to poll source."},
            },
            "required": ["pollster", "date", "matchups", "source_url"],
        },
    },
}

REMOVE_POLL_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "remove_poll",
        "description": (
            "Remove an invalid poll entry: a duplicate copy of the same survey, a malformed record with "
            "null/missing result data, a non-poll result, or a poll proven to concern a different contest. "
            "Never remove a distinct survey because a newer poll exists (an older release from the same "
            "pollster is still a valid poll). Identify the poll by pollster name and date."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "pollster": {
                    "type": "string",
                    "description": "Name of the polling organization whose entry should be removed.",
                },
                "date": {
                    "type": "string",
                    "description": "Poll end date (YYYY-MM-DD). Required when the pollster has more than one stored survey; only that survey is removed.",
                },
                "reason": {
                    "type": "string",
                    "description": "Why the entry is invalid (e.g. 'duplicate of the same survey', 'null result data', 'election results, not a poll').",
                },
            },
            "required": ["pollster", "reason"],
        },
    },
}

UPDATE_RACE_FIELD_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "update_race_field",
        "description": "Update a race-level field. Allowed fields: description, office, election_date, polling_note, ballotpedia_url, register_to_vote_url, how_to_vote_url, contest_stage.",
        "parameters": {
            "type": "object",
            "properties": {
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
                "value": {"type": "string", "description": "New value."},
            },
            "required": ["field", "value"],
        },
    },
}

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

SET_FORECAST_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "set_forecast",
        "description": "Set the race-level informational forecast based only on existing race data.",
        "parameters": {
            "type": "object",
            "properties": {
                "predicted_winner_name": {
                    "type": "string",
                    "description": "Predicted winning candidate name, or empty if unknown.",
                },
                "predicted_winner_party": {"type": "string", "description": "Predicted winning party, or empty if unknown."},
                "win_probability": {"type": "number", "minimum": 0, "maximum": 1},
                "party_probabilities": {
                    "type": "object",
                    "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
                    "description": "Party-level win probabilities keyed by normalized party name.",
                },
                "margin_estimate": {"type": "number", "description": "Estimated winner margin in percentage points."},
                "rating": {
                    "type": "string",
                    "enum": [
                        "safe_d",
                        "likely_d",
                        "lean_d",
                        "tilt_d",
                        "tossup",
                        "tilt_r",
                        "lean_r",
                        "likely_r",
                        "safe_r",
                        "other",
                    ],
                },
                "confidence": {"type": "string", "enum": ["high", "medium", "low", "unknown"]},
                "rationale": {"type": "string", "description": "Brief nonpartisan rationale."},
                "takeaway": {
                    "type": "string",
                    "description": "Concise, 1-sentence forecast takeaway summary (e.g., 'Democrats are slightly favored in this highly competitive race...').",
                },
                "key_reasons": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of the 2-3 most important analytical reasons supporting this forecast (e.g., incumbency advantage, recent poll lead, national environment).",
                },
                "uncertainty": {
                    "type": "string",
                    "description": "A single sentence highlighting key caveats or sources of uncertainty (e.g., lack of polling, strong third-party candidates).",
                },
                "based_on_poll_count": {"type": "integer", "minimum": 0},
                "source_urls": {"type": "array", "items": {"type": "string"}},
                "evidence_lineage": {
                    "type": "array",
                    "description": "Claim-to-source mappings for material forecast reasons.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "claim": {"type": "string"},
                            "source_url": {"type": "string"},
                            "kind": {
                                "type": "string",
                                "enum": ["polling", "market", "finance", "race_context", "other"],
                            },
                            "inferred": {"type": "boolean"},
                        },
                        "required": ["claim", "source_url"],
                    },
                },
            },
            "required": [
                "rating",
                "confidence",
                "rationale",
                "based_on_poll_count",
                "party_probabilities",
                "source_urls",
                "evidence_lineage",
            ],
        },
    },
}

FORECAST_TOOLS: List[Dict] = [SET_FORECAST_TOOL]

SUBMIT_FORECAST_ESTIMATE_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "submit_forecast_estimate",
        "description": "Submit your own independent estimate of who wins this race. Numbers only; no prose.",
        "parameters": {
            "type": "object",
            "properties": {
                "party_probabilities": {
                    "type": "object",
                    "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
                    "description": "Each party's probability of winning, keyed by party name. Should sum to about 1.",
                },
                "candidate_probabilities": {
                    "type": "object",
                    "additionalProperties": {"type": "number", "minimum": 0, "maximum": 1},
                    "description": (
                        "Only when every candidate shares one party: each candidate's probability of winning, "
                        "keyed by the exact roster name. Should sum to about 1."
                    ),
                },
                "margin_estimate": {
                    "type": "number",
                    "description": "Expected winning margin, in percentage points, for the party or candidate you think most likely to win.",
                },
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "key_considerations": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 3,
                    "description": "The two or three considerations that most drove your estimate, one short sentence each.",
                },
            },
            "required": ["confidence"],
        },
    },
}

FORECAST_PANEL_TOOLS: List[Dict] = [SUBMIT_FORECAST_ESTIMATE_TOOL]
VOTER_RESOURCE_TOOLS: List[Dict] = [
    _restricted_race_field_tool(
        ["ballotpedia_url", "register_to_vote_url", "how_to_vote_url"],
        "Update a verified voter-resource URL.",
    )
]

RECORD_RACE_RESULT_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "record_race_result",
        "description": "Record what sources report about this general election. Rejected calls explain what to fix.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": [
                        "not_yet_reported",
                        "counting",
                        "too_close",
                        "called",
                        "runoff_required",
                        "rcv_pending",
                        "certified",
                    ],
                },
                "winner_name": {"type": "string", "description": "Exact roster name. Only for called or certified."},
                "called_by": {"type": "string", "description": "The organization that projected the winner, such as AP."},
                "called_at": {"type": "string", "description": "ISO 8601 time of the call."},
                "pct_reporting": {"type": "number", "description": "Estimated share of votes counted, 0-100."},
                "runoff_date": {"type": "string", "description": "YYYY-MM-DD, only for runoff_required."},
                "correction_note": {
                    "type": "string",
                    "description": "Why the previously recorded call or count was wrong. Omit if nothing was recorded or nothing was wrong.",
                },
                "candidates": {
                    "type": "array",
                    "description": (
                        "Counts copied exactly from a page read this run. A called race whose pages print "
                        "no counts may omit this; every other counted status needs it."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "votes": {"type": "integer"},
                            "pct": {"type": "number"},
                        },
                        "required": ["name"],
                    },
                },
                "sources": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "type": {"type": "string", "enum": ["news", "government"]},
                            "title": {"type": "string"},
                            "published_at": {"type": "string"},
                        },
                        "required": ["url", "type"],
                    },
                },
            },
            "required": ["status", "sources"],
        },
    },
}

# ---------------------------------------------------------------------------
# Read-only verification tool
# ---------------------------------------------------------------------------

READ_PROFILE_TOOL: Dict = {
    "type": "function",
    "function": {
        "name": "read_profile",
        "description": (
            "Read the current state of the race profile JSON. Use this to verify "
            "your edits took effect or to check what data already exists."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "enum": ["full", "candidate", "candidates", "issues", "polling", "meta"],
                    "description": "Which section to read. Use 'issues' for a compact issues-only view.",
                },
                "candidate_name": {
                    "type": "string",
                    "description": "Exact candidate name. Required when section is 'candidate'.",
                },
            },
            "required": ["section"],
        },
    },
}
