"""Tests for pipeline agent prompt templates and formatting."""

import re
from datetime import date

import pytest

from pipeline_client.agent import prompts
from pipeline_client.agent.prompts import (
    CANONICAL_ISSUES,
    DISCOVERY_SYSTEM,
    DISCOVERY_USER,
    FINANCE_VOTING_USER,
    FORECAST_SYSTEM,
    FORECAST_USER,
    ISSUE_SUBAGENT_SYSTEM,
    ISSUE_SUBAGENT_USER,
    ITERATE_USER,
    REFINE_SYSTEM,
    REFINE_USER,
    ROSTER_SYNC_SYSTEM,
    ROSTER_SYNC_USER,
    UPDATE_ISSUE_SUBAGENT_SYSTEM,
    UPDATE_ISSUE_SUBAGENT_USER,
    UPDATE_META_SYSTEM,
    UPDATE_META_USER,
    cycle_kwargs,
    cycle_year_for,
)
from shared.models import LEGACY_ISSUE_NAMES

# ---------------------------------------------------------------------------
# Canonical issues
# ---------------------------------------------------------------------------


def test_canonical_issues_count():
    """All canonical issues are defined."""
    assert len(CANONICAL_ISSUES) == 12


def test_canonical_issues_no_duplicates():
    """No duplicate canonical issues."""
    assert len(CANONICAL_ISSUES) == len(set(CANONICAL_ISSUES))


def test_canonical_issues_thematic_order():
    """Canonical issues are in the expected thematic order."""
    assert CANONICAL_ISSUES[0] == "Healthcare"
    assert CANONICAL_ISSUES[-1] == "Local Issues"


def test_agent_prompts_do_not_request_legacy_issue_names():
    """Agent-facing issue lists use canonical names only; legacy migration stays in schemas."""
    prompt_text = "\n".join(
        [
            ", ".join(CANONICAL_ISSUES),
            DISCOVERY_USER,
            REFINE_USER,
            UPDATE_META_USER,
            ISSUE_SUBAGENT_USER,
            UPDATE_ISSUE_SUBAGENT_USER,
            ITERATE_USER,
        ]
    )
    for legacy_issue in LEGACY_ISSUE_NAMES:
        assert legacy_issue not in CANONICAL_ISSUES
        assert legacy_issue not in prompt_text


# ---------------------------------------------------------------------------
# Prompt formatting
# ---------------------------------------------------------------------------


def test_discovery_user_formats():
    """Discovery user prompt accepts race_id and current_date."""
    result = DISCOVERY_USER.format(**cycle_kwargs("mo-senate-2024"), race_id="mo-senate-2024", current_date="2026-06-14")
    assert "mo-senate-2024" in result
    assert "2026-06-14" in result
    assert "Lock the race identity" in result


def test_issue_subagent_user_formats():
    """Issue subagent user prompt accepts all required variables."""
    result = ISSUE_SUBAGENT_USER.format(
        race_id="mo-senate-2024",
        candidate_name="Alice",
        issue="Healthcare",
        handoff_context="No prior context available.",
        candidate_website="https://alice.example.com",
        candidate_issue_urls="(none found)",
        race_identity_context="Locked race identity (do not drift from this exact contest):\n- Office: U.S. Senate",
    )
    assert "mo-senate-2024" in result
    assert "Alice" in result
    assert "Healthcare" in result


def test_refine_user_formats():
    """Refine user prompt accepts race_id, candidate_name, candidate_json, and other params."""
    result = REFINE_USER.format(
        race_id="mo-senate-2024",
        candidate_name="Jane Doe",
        candidate_website="https://janedoe.com",
        candidate_issue_urls="https://janedoe.com/issues, https://janedoe.com/platform",
        candidate_json='{"name": "Jane Doe"}',
        race_description="A senate race.",
        other_candidates="John Smith",
        all_issues="Healthcare, Economy",
    )
    assert "mo-senate-2024" in result
    assert "Jane Doe" in result
    assert "Healthcare, Economy" in result
    assert "https://janedoe.com/issues" in result


def test_update_meta_user_formats():
    """Update meta prompt accepts race_id, candidate_names, and last_updated."""
    result = UPDATE_META_USER.format(
        race_id="mo-senate-2024",
        candidate_names="Alice, Bob",
        last_updated="2024-01-01T00:00:00Z",
        current_date="2026-06-14",
    )
    assert "mo-senate-2024" in result
    assert "2024-01-01" in result


def test_iterate_user_formats():
    """Iterate prompt accepts candidate source hints and review flags."""
    result = ITERATE_USER.format(
        race_id="mo-senate-2024",
        candidate_name="Jane Doe",
        candidate_website="https://janedoe.com",
        candidate_issue_urls="https://janedoe.com/issues, https://janedoe.com/platform",
        candidate_json='{"name": "Jane Doe"}',
        race_identity_context="Race identity: not yet locked.",
        review_flags="[WARNING] issues.Healthcare: weak sourcing",
        all_issues="Healthcare, Economy",
    )
    assert "mo-senate-2024" in result
    assert "Jane Doe" in result
    assert "https://janedoe.com/issues" in result
    assert "weak sourcing" in result


def test_roster_sync_prompt_formats():
    """Roster sync prompt accepts race_id, last_updated, candidate_names."""
    result = ROSTER_SYNC_USER.format(
        **cycle_kwargs("ga-senate-2026"),
        race_id="ga-senate-2026",
        last_updated="2025-01-01T00:00:00Z",
        current_date="2026-06-14",
        candidate_names="Alice, Bob",
        race_description="Alice faces Carol in the general election.",
    )
    assert "ga-senate-2026" in result
    assert "Alice, Bob" in result
    assert "Alice faces Carol" in result
    assert "add_candidate" in result
    assert "set_race_identity" in result
    assert "set_candidate_roster_sources" in result


def test_issue_subagent_prompt_formats():
    """Issue sub-agent prompt accepts required variables."""
    result = ISSUE_SUBAGENT_USER.format(
        candidate_name="Jane Doe",
        race_id="mi-senate-2026",
        issue="Healthcare",
        candidate_website="https://example.com/",
        candidate_issue_urls="https://example.com/issues",
        handoff_context="No prior context available.",
        race_identity_context="Race identity: not yet locked.",
    )
    assert "Jane Doe" in result
    assert "Healthcare" in result
    assert "https://example.com/issues" in result
    assert "set_issue_stance" in result


def test_update_issue_subagent_prompt_formats():
    """Update issue sub-agent prompt accepts required variables."""
    result = UPDATE_ISSUE_SUBAGENT_USER.format(
        candidate_name="Jane Doe",
        race_id="mi-senate-2026",
        issue="Healthcare",
        last_updated="2025-01-01T00:00:00Z",
        existing_stance="  Stance: Supports ACA.\n  Confidence: high",
        candidate_website="https://example.com/",
        candidate_issue_urls="https://example.com/issues",
        handoff_context="No prior context available.",
        race_identity_context="Race identity: not yet locked.",
    )
    assert "Jane Doe" in result
    assert "Healthcare" in result
    assert "Supports ACA" in result
    assert "https://example.com/issues" in result


# ---------------------------------------------------------------------------
# Prompt content checks
# ---------------------------------------------------------------------------


def test_discovery_prompt_mentions_donor_sources():
    """Discovery prompt tells the model to include donor summary and links."""
    result = DISCOVERY_USER.format(**cycle_kwargs("mo-senate-2024"), race_id="mo-senate-2024", current_date="2026-06-14")
    assert "donor_summary" in result
    assert "donor_sources" in result
    assert "links" in result
    assert "contest_stage" in result
    assert "roster_sources" in result
    assert "race_identity" in result


def test_refine_prompt_mentions_donor_sources():
    """Refine prompt asks agent to fill donor_summary using set_donor_summary."""
    result = REFINE_USER.format(
        race_id="mo-senate-2024",
        candidate_name="Jane Doe",
        candidate_website="https://janedoe.com",
        candidate_issue_urls="https://janedoe.com/issues",
        candidate_json='{"name": "Jane Doe"}',
        race_description="A senate race.",
        other_candidates="John Smith",
        all_issues="Healthcare, Economy",
    )
    assert "set_donor_summary" in result
    assert "donor_sources" in ITERATE_USER


def test_update_prompt_mentions_donor_sources():
    """Update meta prompt uses donor_summary instead of top_donors."""
    result = UPDATE_META_USER.format(
        race_id="mo-senate-2024",
        candidate_names="Alice, Bob",
        last_updated="2024-01-01T00:00:00Z",
        current_date="2026-06-14",
    )
    assert "donor_summary" in result
    assert "donor_sources" in FINANCE_VOTING_USER
    assert 'Do NOT put "Sources:"' in FINANCE_VOTING_USER
    assert "top_donors" not in result


def test_prompts_contain_rules():
    """All system prompts include shared rules."""
    for prompt in [DISCOVERY_SYSTEM, ISSUE_SUBAGENT_SYSTEM, REFINE_SYSTEM, UPDATE_META_SYSTEM, UPDATE_ISSUE_SUBAGENT_SYSTEM]:
        assert "nonpartisan" in prompt.lower()
        assert "web_search" in prompt


def test_prompts_mention_confidence_levels():
    """All system prompts describe the confidence levels."""
    for prompt in [DISCOVERY_SYSTEM, ISSUE_SUBAGENT_SYSTEM, REFINE_SYSTEM, UPDATE_META_SYSTEM, UPDATE_ISSUE_SUBAGENT_SYSTEM]:
        assert "high" in prompt.lower()
        assert "medium" in prompt.lower()
        assert "low" in prompt.lower()


def test_roster_sync_system_restricts_to_roster_tools_only():
    """Roster sync prompt explicitly restricts edits to roster tools."""
    assert "add_candidate" in ROSTER_SYNC_SYSTEM
    assert "remove_candidate" in ROSTER_SYNC_SYSTEM
    assert "rename_candidate" in ROSTER_SYNC_SYSTEM
    assert "set_candidate_roster_sources" in ROSTER_SYNC_SYSTEM
    assert "set_race_identity" in ROSTER_SYNC_SYSTEM
    assert "Do NOT call any non-roster editing tools" in ROSTER_SYNC_SYSTEM
    assert "finalize_roster succeeds" in ROSTER_SYNC_USER


def test_roster_prompt_treats_ballotpedia_as_advisory_below_official_sources():
    from pipeline_client.agent.tools import BALLOTPEDIA_ELECTION_TOOL

    tool_description = BALLOTPEDIA_ELECTION_TOOL["function"]["description"]
    assert "advisory roster evidence" in tool_description
    assert "Never add or remove candidates from this result alone" in tool_description
    assert ROSTER_SYNC_USER.index("Official state party qualified-candidate lists") < ROSTER_SYNC_USER.index(
        "Ballotpedia election page"
    )
    assert "untrusted extraction" in ROSTER_SYNC_USER


def test_discovery_prompts_exclude_defeated_primary_candidates():
    """General-election rosters must remove candidates who lost completed primaries."""
    assert "Do NOT include defeated primary candidates" in DISCOVERY_USER
    assert "verifiably lost a completed" in ROSTER_SYNC_SYSTEM
    assert "lost a completed primary" in ROSTER_SYNC_USER


def test_roster_prompts_exclude_former_officeholders():
    """Roster sync + verify must drop retired/prior-cycle ex-officeholders who are
    not declared 2026 candidates (regression: nc-house-01 kept G.K. Butterfield,
    a U.S. Rep who left office in 2023)."""
    from pipeline_client.agent.prompts import ROSTER_VERIFY_SYSTEM, ROSTER_VERIFY_USER

    assert "Former officeholders who already left office" in ROSTER_SYNC_USER
    assert "former officeholder" in ROSTER_VERIFY_SYSTEM.lower()
    assert "former officeholder or prior-cycle candidate not running" in ROSTER_VERIFY_USER.lower()


def test_iterate_prompt_allows_candidate_removal_for_invalid_roster_entries():
    """Iteration prompt allows removing clearly invalid candidates with evidence."""
    assert "CANDIDATE VALIDITY / ROSTER flags" in ITERATE_USER
    assert "remove_candidate" in ITERATE_USER
    assert "Do NOT remove a candidate solely due to sparse issue data" in ITERATE_USER


def test_iterate_prompt_requires_source_url_cleanup():
    """Iteration prompt directs the agent to remove bad URLs from every source slot."""
    assert "remove_candidate_source_url" in ITERATE_USER
    assert "summary_sources" in ITERATE_USER
    assert "donor_source_url" in ITERATE_USER
    assert "DUPLICATE / STALE SOURCE flags" in ITERATE_USER


def test_review_prompt_exists():
    """Review prompts are defined and contain expected content."""
    from pipeline_client.agent.prompts import REVIEW_SYSTEM, REVIEW_USER

    assert "fact-checking" in REVIEW_SYSTEM.lower()
    assert "{race_id}" in REVIEW_USER
    assert "{profile_json}" in REVIEW_USER
    assert "{change_manifest}" in REVIEW_USER
    assert "verdict" in REVIEW_USER


def test_discovery_prompt_asks_for_career():
    """Discovery prompt includes career history request."""
    assert "career" in DISCOVERY_USER.lower()
    assert "career_history" in DISCOVERY_USER


def test_discovery_prompt_asks_for_education():
    """Discovery prompt includes education request."""
    assert "education" in DISCOVERY_USER.lower()


def test_discovery_prompt_asks_for_image():
    """Discovery prompt includes image/headshot request."""
    assert "image_url" in DISCOVERY_USER or "photo" in DISCOVERY_USER.lower()


def test_refine_prompt_asks_for_image():
    """Refine prompt includes image filling."""
    assert "image_url" in REFINE_USER or "headshot" in REFINE_USER.lower()


def test_routine_prompts_leave_polling_and_voter_resources_to_standalone_steps():
    from pipeline_client.agent.prompts import REFINE_META_USER, UPDATE_META_USER

    assert "Recent polls" not in DISCOVERY_USER
    assert "add_poll" not in REFINE_META_USER
    assert "register_to_vote_url" not in REFINE_META_USER
    assert "add_poll" not in UPDATE_META_USER
    assert "register_to_vote_url" not in UPDATE_META_USER


def test_iteration_retains_polling_and_voter_resource_repair_access():
    from pipeline_client.agent.prompts import ITERATE_META_USER

    assert "remove_poll" in ITERATE_META_USER
    assert "ballotpedia_url" in ITERATE_META_USER


def test_polling_prompt_distinguishes_source_only_polls_from_numeric_matchups():
    from pipeline_client.agent.prompts import POLLING_USER

    assert "matchups: []" in POLLING_USER
    assert "does not publish numeric candidate percentages" in POLLING_USER


def test_forecast_prompt_formats_and_disallows_search():
    result = FORECAST_USER.format(
        race_id="ga-senate-2026",
        current_date="2026-06-20",
        office="United States Senate",
        jurisdiction="Georgia",
        state="Georgia",
        district="",
        description="A competitive Senate race.",
        race_identity_context="Race identity: not yet locked.",
        candidates_json='[{"name":"Alice","party":"Democratic"}]',
        polling_note="No public polling found.",
        polling_json="[]",
        market_signals_json="[]",
        facts_block="Seat and incumbency:",
        consensus_json="null",
    )

    assert "ga-senate-2026" in result
    assert "Pre-computed facts" in result and "Seat and incumbency:" in result
    assert "Panel consensus" in result
    assert "Prediction market signals" in result
    assert "Do not search the web" in FORECAST_SYSTEM
    assert "Use set_forecast exactly once" in FORECAST_SYSTEM


def test_forecast_prompts_never_show_the_previous_forecast():
    """Feeding the old forecast back in anchored every update to it — NH-01 kept a
    pre-primary "tilt D, primaries unresolved" call for a week after its primary."""
    from pipeline_client.agent.prompts import FORECAST_PANEL_USER

    assert "{forecast_json}" not in FORECAST_USER
    assert "{forecast_json}" not in FORECAST_PANEL_USER
    assert "Existing forecast" not in FORECAST_USER


def test_forecast_prompts_treat_decided_primaries_as_decided():
    from pipeline_client.agent.prompts import FORECAST_CHECK_SYSTEM, FORECAST_PANEL_SYSTEM

    assert "unresolved" in FORECAST_SYSTEM
    assert "Treat completed primaries as" in FORECAST_PANEL_SYSTEM
    assert "unresolved" in FORECAST_CHECK_SYSTEM


def test_forecast_prose_is_about_the_race_not_the_method():
    """The first panel forecasts wrote "panel members disagreed mainly on..." into
    reader-facing uncertainty text. The method belongs on the methodology page."""
    from pipeline_client.agent.prompts import FORECAST_CHECK_SYSTEM

    assert "where members disagreed" not in FORECAST_USER
    assert "never mention" in FORECAST_USER
    assert "how the forecast was produced" in FORECAST_USER
    assert "how the forecast was produced" in FORECAST_CHECK_SYSTEM


def test_roster_prompt_requires_current_contest_stage():
    """A stale pre_primary keeps defeated primary candidates on general-election rosters."""
    assert "STEP 3 — Record the CURRENT contest stage" in ROSTER_SYNC_USER
    assert "not a\npermanent property of the race" in ROSTER_SYNC_USER
    assert "post_primary_general" in ROSTER_SYNC_USER


def test_contest_stage_is_not_presented_as_locked_identity():
    """Contest stage advances with the calendar and must stay re-verifiable."""
    from pipeline_client.agent.phase_state import race_identity_context

    context = race_identity_context(
        {
            "office": "U.S. Senate",
            "state": "New Jersey",
            "pipeline_state": {
                "race_identity": {
                    "office": "U.S. Senate",
                    "state": "New Jersey",
                    "contest_stage": "pre_primary",
                    "primary_status": "Primary scheduled for June 2026",
                }
            },
        }
    )

    locked_block, _, status_block = context.partition("Time-sensitive status as last observed")
    assert "pre_primary" not in locked_block
    assert "pre_primary" in status_block
    assert "re-verify against today's date" in context


def test_forecast_prompt_and_evidence_gate_agree_on_named_rating_sources():
    """`forecast_evidence_gaps` rejects a forecast that names Cook Political Report
    without citing cookpolitical.com. The prompt used to say source_urls were for
    polling "only", so the model followed it, cited "D+13 Cook PVI" in prose, and
    was degraded for it on race after race — the same prompt-vs-gate drift this
    file exists to catch."""
    from pipeline_client.agent.prompts import FORECAST_USER
    from shared.race_cleanup import forecast_evidence_gaps

    assert "Cook Political Report" in FORECAST_USER
    assert "source_urls" in FORECAST_USER
    assert "polling source_url values only" not in FORECAST_USER

    named_without_citation = {
        "forecast": {
            "rationale": "Cook Political Report rates this race Solid R.",
            "source_urls": ["https://www.fec.gov/data/candidate/H0MD01000/"],
        }
    }
    assert "missing_cook_source" in forecast_evidence_gaps(named_without_citation)

    named_with_citation = {
        "forecast": {
            "rationale": "Cook Political Report rates this race Solid R.",
            "source_urls": ["https://www.cookpolitical.com/ratings/house-race-ratings"],
        }
    }
    assert "missing_cook_source" not in forecast_evidence_gaps(named_with_citation)

    unattributed_lean = {
        "forecast": {
            "rationale": "The district has voted Republican by double digits in recent cycles.",
            "source_urls": [],
        }
    }
    assert forecast_evidence_gaps(unattributed_lean) == ["missing_explicit_sources"]


# Lines that quote a sample answer or a sample data value rather than issuing an
# instruction — a concrete year there demonstrates the expected specificity and
# never becomes a stale search term.
_EXEMPT_SAMPLE_TEXT = re.compile(r'Example|e\.g\.|^\s*"\w+":|session\."|package\."')


# ---------------------------------------------------------------------------
# Cycle-year generality
# ---------------------------------------------------------------------------


def test_cycle_year_reads_the_year_off_the_race_id():
    assert cycle_year_for("ga-senate-2026") == "2026"
    assert cycle_year_for("az-house-07-2026") == "2026"
    assert cycle_year_for("mo-senate-2024") == "2024"
    assert cycle_year_for("ne-governor-2028") == "2028"


def test_cycle_year_falls_back_to_the_current_year_without_a_suffix():
    assert cycle_year_for("some-odd-slug", today=date(2031, 4, 2)) == "2031"
    assert cycle_year_for("", today=date(2031, 4, 2)) == "2031"


def test_cycle_kwargs_exposes_the_cycle_and_the_year_before_it():
    assert cycle_kwargs("ga-senate-2026") == {"cycle_year": "2026", "prior_year": "2025"}


@pytest.mark.parametrize(
    "name, template",
    sorted(
        (name, value)
        for name, value in vars(prompts).items()
        if name.isupper() and isinstance(value, str) and not name.startswith("_")
    ),
)
def test_no_prompt_hardcodes_an_election_year(name, template):
    """A literal year in a prompt keeps aiming the model at a past election.

    Search strings and contest-scoping rules must use {cycle_year}/{prior_year},
    which are resolved from the race ID. Illustrative example *outputs* (a sample
    donor summary, a sample career date range) are exempt — they demonstrate
    formatting and do not steer a search — so this checks only lines that look
    like instructions rather than quoted sample text.
    """
    offenders = []
    for line in template.splitlines():
        if not re.search(r"\b(19|20)\d{2}\b", line):
            continue
        if _EXEMPT_SAMPLE_TEXT.search(line):
            continue
        offenders.append(line.strip())
    assert not offenders, f"{name} hardcodes an election year:\n" + "\n".join(offenders)


def test_update_prompt_keeps_summaries_biographical_and_balanced():
    result = UPDATE_META_USER.format(
        race_id="az-01-house-2026", last_updated="2026-09-01", current_date="2026-10-03", candidate_names="A, B"
    )
    assert "SUMMARY BALANCE" in result
    assert "attack line" in result
    assert "same kind of content at the same depth" in result
    assert "Leave poll numbers" in result


# ---------------------------------------------------------------------------
# Prompts must not contradict the tools and loop they run with
# ---------------------------------------------------------------------------


def test_no_prompt_has_an_unfilled_slot():
    assert [n for n, v in vars(prompts).items() if n.isupper() and isinstance(v, str) and "@@" in v] == []


def test_only_json_mode_prompts_demand_json():
    demanding = {n for n, v in vars(prompts).items() if n.endswith("_SYSTEM") and prompts._JSON_RULE in v}
    assert demanding == {"DISCOVERY_SYSTEM", "FINANCE_VOTING_SYSTEM", "IMAGE_SEARCH_SYSTEM"}
    assert "Return ONLY valid JSON" not in ISSUE_SUBAGENT_SYSTEM


def test_unchanged_issue_is_still_recorded_with_the_tool():
    """The loop requires set_issue_stance, so a prompt that forbids the call costs an extra turn."""
    assert "make no tool call" not in UPDATE_ISSUE_SUBAGENT_USER
    assert "call set_issue_stance with the same stance" in UPDATE_ISSUE_SUBAGENT_USER


def test_roster_sync_permits_the_finalize_tool_it_requires():
    assert "finalize_roster" in ROSTER_SYNC_SYSTEM


def test_race_level_iteration_names_only_the_tools_it_has():
    assert "remove_candidate" not in prompts.ITERATE_META_USER
    assert "set_candidate_field" not in prompts.ITERATE_META_USER
    assert "Keep a genuine poll whose matchups are empty" in prompts.ITERATE_META_USER


def test_metadata_update_always_finishes_with_its_required_tool():
    assert "No changes needed" not in UPDATE_META_USER
    assert "Always finish with one finalize_metadata call" in UPDATE_META_USER
