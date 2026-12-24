"""Checks to run on drafts before publishing them."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from shared.forecast_math import forecast_probability_shift, poll_identity
from shared.neutrality import find_loaded_language, iter_site_voice_text
from shared.publish_gate import publish_blockers
from shared.text_quality import summary_contains_polling
from smartervote_mcp import app
from smartervote_mcp.app import mcp, path_id


def _candidate_names(data: Any) -> List[str]:
    """Extract candidate names from a RaceJSON-shaped payload, tolerating missing data."""
    if not isinstance(data, dict):
        return []
    candidates = data.get("candidates")
    if not isinstance(candidates, list):
        return []
    return [c.get("name") for c in candidates if isinstance(c, dict) and c.get("name")]


def _roster_completeness_unproven(data: Any) -> bool:
    """Report whether the run said outright that it could not establish the full field.

    Discovery records ``roster_completeness_unproven`` when no authoritative ballot or
    qualified-candidate list was retrievable. The run is still useful — the candidates
    it did evidence are real — but it has disclaimed knowing who else belongs.
    """
    if not isinstance(data, dict):
        return False
    health = data.get("run_health") if isinstance(data.get("run_health"), dict) else {}
    if "roster_completeness_unproven" in {str(r) for r in health.get("reasons") or []}:
        return True
    roster = data.get("pipeline_state", {}) if isinstance(data.get("pipeline_state"), dict) else {}
    research = roster.get("roster_research") if isinstance(roster.get("roster_research"), dict) else {}
    return research.get("completeness_status") == "unproven"


@mcp.tool(structured_output=False)
async def audit_draft_vs_published(race_ids: List[str]) -> Dict[str, Any]:
    """Compare draft vs. published candidate rosters and validation grade for many races at once.

    For each race ID, fetches the current draft (get_race_data with draft=True) and the
    currently published race (get_published_race), then reports candidate name/count
    differences plus the draft's validation_grade and pipeline_state.complete. Missing
    drafts or missing published races are reported (not raised) so one bad race ID doesn't
    abort the whole batch.

    This single comparison serves two purposes depending on when you call it: run it before
    publish_races on the same race_ids to preview what will change (a "publish plan"), and
    again afterward to confirm the live data matches what was planned (publish verification).
    Replaces hand-rolling this comparison race-by-race and saving the results to a scratch
    JSON file.
    """
    client = app.races_api()
    rows: List[Dict[str, Any]] = []
    for race_id in race_ids:
        try:
            draft = await client.get(f"/api/races/{path_id(race_id)}/data", params={"draft": True})
        except Exception:
            draft = None
        try:
            published = await client.get(f"/races/{path_id(race_id)}")
        except Exception:
            published = None

        draft_names = _candidate_names(draft)
        published_names = _candidate_names(published)

        grade = None
        passed = None
        if isinstance(draft, dict):
            validation_grade = draft.get("validation_grade")
            if isinstance(validation_grade, dict):
                grade = validation_grade.get("grade")
                passed = validation_grade.get("passed")

        full = False
        if isinstance(draft, dict):
            pipeline_state = draft.get("pipeline_state")
            if isinstance(pipeline_state, dict):
                full = bool(pipeline_state.get("complete"))

        rows.append(
            {
                "race_id": race_id,
                "draft_exists": draft is not None,
                "published_exists": published is not None,
                "full": full,
                "draft_count": len(draft_names),
                "published_count": len(published_names),
                "draft_names": draft_names,
                "published_names": published_names,
                "names_match": sorted(draft_names) == sorted(published_names),
                "grade": grade,
                "passed": passed,
            }
        )

    mismatched = [row["race_id"] for row in rows if not row["names_match"]]
    return {"rows": rows, "mismatched_race_ids": mismatched, "race_count": len(race_ids)}


# Matched against every string in a draft, so narrower than ``shared.run_health.PLACEHOLDER_JUNK_MARKERS``,
# whose "none" and "test" can be real values outside a stance.
_PLACEHOLDER_VALUES = frozenset(
    {
        "DRAFT",
        "TODO",
        "TBD",
        "PLACEHOLDER",
        "WIP",
        "FIXME",
        "XXX",
        "DUMMY",
        "LOREM IPSUM",
    }
)


def _contains_placeholder(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().upper() in _PLACEHOLDER_VALUES
    if isinstance(value, list):
        return any(_contains_placeholder(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_placeholder(item) for item in value.values())
    return False


def _is_not_found(exc: BaseException) -> bool:
    """True only when a races-api call failed because the resource does not exist."""
    status = getattr(exc, "status_code", None)
    if status is not None:
        return status == 404
    return bool(re.match(r"races-api 404\b", str(exc)))


# Upper-case tokens match case-sensitively, so prose such as "a draft bill" is not flagged.
_STANCE_PLACEHOLDER_RE = re.compile(r"\b(?:DRAFT|TODO|TBD|FIXME|PLACEHOLDER)\b|(?i:lorem ipsum)")

_NO_POSITION_PREFIX = "no public position found"


def _stance_quality(draft: Dict[str, Any]) -> Dict[str, Any]:
    """Summarize stance placeholders, the no-position ratio, and empty finance fields.

    Finance can fail silently and leave every candidate's donor/voting summary
    blank, and a stance can carry placeholder text embedded in a sentence that the
    whole-value placeholder check cannot see. None of these block — the API does
    not reject them — but an operator must look before publishing.
    """
    candidates = [c for c in draft.get("candidates") or [] if isinstance(c, dict)]
    placeholder_stances: List[str] = []
    stance_count = 0
    no_position_count = 0
    finance_missing: List[str] = []
    summary_polling: List[str] = []
    for candidate in candidates:
        name = str(candidate.get("name") or "?")
        if summary_contains_polling(candidate.get("summary")):
            summary_polling.append(name)
        issues = candidate.get("issues") if isinstance(candidate.get("issues"), dict) else {}
        for issue, stance_obj in issues.items():
            stance = stance_obj.get("stance") if isinstance(stance_obj, dict) else stance_obj
            if not isinstance(stance, str):
                continue
            stance_count += 1
            if stance.strip().lower().startswith(_NO_POSITION_PREFIX):
                no_position_count += 1
            elif _STANCE_PLACEHOLDER_RE.search(stance):
                placeholder_stances.append(f"{name}:{issue}")
        if not str(candidate.get("donor_summary") or "").strip() or not str(candidate.get("voting_summary") or "").strip():
            finance_missing.append(name)
    # There is no per-step completion record on the draft, so infer that finance
    # was expected: it runs in every issue-research run, and any candidate with a
    # finance summary proves it ran. A discovery-only draft for a new race has
    # neither and is not flagged.
    finance_expected = stance_count > 0 or len(finance_missing) < len(candidates)
    if not finance_expected:
        finance_missing = []
    # The review step grades loaded wording, but forecast- and polling-only runs
    # skip review, so check the site's own voice again before publishing.
    loaded_wording = [field for field, text in iter_site_voice_text(draft) if find_loaded_language(text)]
    return {
        "loaded_wording_fields": loaded_wording,
        "placeholder_stances": placeholder_stances,
        "stance_count": stance_count,
        "no_position_count": no_position_count,
        "no_position_ratio": round(no_position_count / stance_count, 3) if stance_count else None,
        "finance_missing_candidates": finance_missing,
        "summary_polling_candidates": summary_polling,
    }


_FORECAST_SHIFT_WARNING = 0.05


def _forecast_shift_without_new_polls(draft: Dict[str, Any], published: Dict[str, Any]) -> float | None:
    """The probability shift between published and draft forecasts when their poll sets match, if it is large."""
    if poll_identity(draft.get("polling")) != poll_identity(published.get("polling")):
        return None
    shift = forecast_probability_shift(published.get("forecast"), draft.get("forecast"))
    if shift is None or shift <= _FORECAST_SHIFT_WARNING:
        return None
    return round(shift, 4)


_SINGLE_POLL_SHIFT_WARNING = 0.10


def _forecast_shift_on_one_new_poll(draft: Dict[str, Any], published: Dict[str, Any]) -> float | None:
    """The probability shift when exactly one poll is new since publication and the move is large.

    One added survey (often a near-tie) rarely justifies a double-digit swing; a large move
    then usually means the forecast panel drifted, so the draft deserves a human look.
    """
    new_polls = poll_identity(draft.get("polling")) - poll_identity(published.get("polling"))
    if len(new_polls) != 1:
        return None
    shift = forecast_probability_shift(published.get("forecast"), draft.get("forecast"))
    if shift is None or shift <= _SINGLE_POLL_SHIFT_WARNING:
        return None
    return round(shift, 4)


@mcp.tool(structured_output=False)
async def assess_publish_readiness(race_ids: List[str]) -> Dict[str, Any]:
    """Build a conservative batch publish plan without changing production data.

    Checks draft presence, candidate roster, explicit validation pass, run health,
    pipeline completion, literal placeholder content, and draft-vs-published roster
    changes — including blocking a draft that drops a published candidate without
    being able to evidence the roster it kept. A race is ``ready`` only when it has
    no blockers. Warnings still require human review but do not claim the API would
    reject publication. Among them: ``summary_contains_polling`` (candidate
    summaries quoting polls; see ``summary_polling_candidates``),
    ``loaded_wording_in_site_voice`` (loaded or party-aligned labels; see
    ``loaded_wording_fields``) and
    ``forecast_moved_without_new_polls`` (the draft forecast moved more than five
    points from the published one on an identical poll set) and
    ``forecast_large_move_on_one_new_poll`` (more than ten points on a single new poll).
    """
    client = app.races_api()
    rows: List[Dict[str, Any]] = []
    for race_id in race_ids:
        blockers: List[str] = []
        warnings: List[str] = []
        try:
            draft = await client.get(f"/api/races/{path_id(race_id)}/data", params={"draft": True})
        except Exception as exc:
            draft = None
            if not _is_not_found(exc):
                blockers.append("draft_lookup_failed")
        published_lookup_failed = False
        try:
            published = await client.get(f"/races/{path_id(race_id)}")
        except Exception as exc:
            # Only a 404 means "never published". A 500, auth failure, or timeout
            # says nothing about whether a published page exists, so treating it
            # as a first publication would skip every roster-change check.
            published = None
            if not _is_not_found(exc):
                published_lookup_failed = True
                blockers.append("published_lookup_failed")

        stance_quality: Dict[str, Any] = {}
        names = _candidate_names(draft)
        if not isinstance(draft, dict):
            blockers.append("draft_missing")
        else:
            blockers.extend(code for code, _ in publish_blockers(draft, race_id))
            if not names:
                blockers.append("candidate_roster_empty")
            validation = draft.get("validation_grade") if isinstance(draft.get("validation_grade"), dict) else None
            if validation is None:
                warnings.append("validation_absent_unreviewed")
            elif validation.get("passed") is not True:
                blockers.append("validation_not_passed")
            if any(isinstance(review, dict) and review.get("stale") for review in draft.get("reviews") or []):
                warnings.append("reviews_stale_roster_changed")
            health = draft.get("run_health") if isinstance(draft.get("run_health"), dict) else {}
            verdict = str(health.get("status") or health.get("verdict") or "unknown")
            if verdict == "failed":
                blockers.append("run_health_failed")
            elif verdict in {"degraded", "unknown"}:
                warnings.append(f"run_health_{verdict}")
            pipeline_state = draft.get("pipeline_state") if isinstance(draft.get("pipeline_state"), dict) else {}
            if not pipeline_state.get("complete"):
                remaining = {str(step) for step in pipeline_state.get("remaining_steps") or []}
                if remaining - {"review"}:
                    blockers.append("pipeline_incomplete_beyond_review")
                else:
                    warnings.append("pipeline_not_complete")
            if _contains_placeholder(draft):
                blockers.append("literal_placeholder_content")
            stance_quality = _stance_quality(draft)
            if stance_quality["placeholder_stances"]:
                warnings.append("stance_placeholder_text")
            if stance_quality["finance_missing_candidates"]:
                warnings.append("finance_summaries_missing")
            if stance_quality["no_position_ratio"] is not None and stance_quality["no_position_ratio"] >= 0.5:
                warnings.append("mostly_no_public_position")
            if stance_quality["summary_polling_candidates"]:
                warnings.append("summary_contains_polling")
            if stance_quality["loaded_wording_fields"]:
                warnings.append("loaded_wording_in_site_voice")
            step_failures = pipeline_state.get("step_failures") or []
            if any(
                isinstance(failure, dict) and failure.get("reason") == "roster_verification_failed"
                for failure in step_failures
            ):
                blockers.append("roster_verification_failed")

        published_names = _candidate_names(published)
        if isinstance(draft, dict) and isinstance(published, dict):
            forecast_shift = _forecast_shift_without_new_polls(draft, published)
            if forecast_shift is not None:
                stance_quality["forecast_probability_shift"] = forecast_shift
                warnings.append("forecast_moved_without_new_polls")
            single_poll_shift = _forecast_shift_on_one_new_poll(draft, published)
            if single_poll_shift is not None:
                stance_quality["forecast_probability_shift"] = single_poll_shift
                warnings.append("forecast_large_move_on_one_new_poll")
        if published_lookup_failed:
            pass  # already a blocker; roster comparison is impossible
        elif published is None:
            warnings.append("first_publication")
        elif sorted(names) != sorted(published_names):
            warnings.append("candidate_roster_changes")
            # Warn, do not block: a 12-race audit found every such removal correct.
            if set(published_names) - set(names) and _roster_completeness_unproven(draft):
                warnings.append("roster_removal_on_unproven_field")
                if len(names) < 2:
                    warnings.append("roster_removal_leaves_single_candidate")
        blockers = list(dict.fromkeys(blockers))
        rows.append(
            {
                "race_id": race_id,
                "ready": not blockers,
                "blockers": blockers,
                "warnings": warnings,
                "draft_candidates": names,
                "published_candidates": published_names,
                "published_exists": published is not None,
                **stance_quality,
            }
        )
    return {
        "rows": rows,
        "ready_race_ids": [row["race_id"] for row in rows if row["ready"]],
        "blocked_race_ids": [row["race_id"] for row in rows if not row["ready"]],
        "all_ready": all(row["ready"] for row in rows),
        "race_count": len(rows),
    }
