"""Deterministic repair of the race JSON the agent writes, so every save fits the RaceJSON schema."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional

from shared.models import LEGACY_ISSUE_NAMES, CanonicalIssue, RaceJSON
from shared.run_health import RunFailureReason, is_placeholder_junk_stance, record_step_failure

from .evidence import preserve_baseline_evidence
from .llm import _normalize_candidate
from .phases.discovery import _sanitize_roster
from .polling_quality import (
    dedupe_same_survey_polls,
    is_near_date_duplicate,
    is_sponsor_label,
    merge_relabeled_survey_polls,
    polling_semantic_problem,
)
from .roster import candidate_name
from .roster_contract import SOURCE_CLASSES
from .source_trace import trace_issue_sources
from .stance import is_missing_stance_text, is_no_position_stance
from .utils import iso_timestamp_or_now

Log = Callable[[str, str], Any]

_CANONICAL_ISSUES = frozenset(issue.value for issue in CanonicalIssue)
_LINK_TYPES = frozenset(
    {"finance", "ballotpedia", "wiki", "official", "legislature", "votesmart", "govtrack", "news", "other"}
)


def _no_log(_level: str, _message: str) -> None:
    pass


def _candidates(race_json: Dict[str, Any]) -> Iterator[tuple[int, Dict[str, Any]]]:
    for index, candidate in enumerate(race_json.get("candidates") or []):
        if isinstance(candidate, dict):
            yield index, candidate


# --- polling ---


def _poll_cycle_start_year(race_json: Dict[str, Any]) -> int | None:
    """First calendar year whose polls can measure this election: the year before election day."""
    match = re.match(r"\s*(\d{4})", str(race_json.get("election_date") or ""))
    return int(match.group(1)) - 1 if match else None


def _poll_year(poll: Dict[str, Any]) -> int | None:
    match = re.match(r"\s*(\d{4})-\d{2}", str(poll.get("date") or poll.get("end_date") or ""))
    return int(match.group(1)) if match else None


def _matchup_problem(matchup: Dict[str, Any], active_names: set[str]) -> str | None:
    names = matchup.get("candidates")
    percentages = matchup.get("percentages")
    if active_names and isinstance(names, list):
        if any(name and name not in active_names for name in (str(name).strip() for name in names)):
            return "references non-roster candidates"
    if not isinstance(names, list) or not names:
        return "has no candidate names"
    if not isinstance(percentages, list) or not percentages:
        return "has no numeric percentages"
    if len(names) != len(percentages):
        return "has mismatched candidates/percentages"
    if any(not isinstance(pct, (int, float)) or not 0 <= pct <= 100 for pct in percentages):
        return "has invalid percentages"
    return None


def _is_no_poll_placeholder(poll: Dict[str, Any]) -> bool:
    """True for an entry like "No public polling found" that carries no numbers."""
    pollster = str(poll.get("pollster") or "").lower()
    return "no " in pollster and ("poll" in pollster or "public" in pollster) and not poll["matchups"]


def _drop_near_date_duplicates(polls: List[Dict[str, Any]]) -> tuple[List[Dict[str, Any]], List[str]]:
    """Keep one of each near-date duplicate, preferring the pollster's own entry over its sponsor's."""
    kept: List[Dict[str, Any]] = []
    removed: List[str] = []
    for poll in polls:
        index = next((i for i, existing in enumerate(kept) if is_near_date_duplicate(existing, poll)), None)
        if index is None:
            kept.append(poll)
            continue
        dropped = poll
        if is_sponsor_label(kept[index].get("pollster")) and not is_sponsor_label(poll.get("pollster")):
            dropped, kept[index] = kept[index], poll
        removed.append(str(dropped.get("pollster") or ""))
    return kept, removed


def _sanitize_polling(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    """Drop polling entries that are malformed, placeholders, from another cycle, or duplicates."""
    polling = race_json.get("polling")
    if not isinstance(polling, list):
        if polling is not None:
            log("warning", "Polling field was not a list; dropping malformed polling data")
        race_json["polling"] = []
        return

    active_names = {name for candidate in race_json.get("candidates") or [] if (name := candidate_name(candidate))}
    cycle_start_year = _poll_cycle_start_year(race_json)
    polls: List[Dict[str, Any]] = []
    for index, poll in enumerate(polling):
        if not isinstance(poll, dict):
            continue
        semantic_problem = polling_semantic_problem(poll, race_json.get("polling_note"))
        if semantic_problem:
            log("warning", f"Dropping non-poll entry at polling[{index}]: {semantic_problem}")
            continue
        poll_year = _poll_year(poll)
        if cycle_start_year is not None and poll_year is not None and poll_year < cycle_start_year:
            # A rematch makes a previous cycle's poll look relevant, but it measured a different election.
            log("warning", f"Dropping prior-cycle poll at polling[{index}] ({poll.get('pollster')}, {poll_year})")
            continue
        matchups = poll.get("matchups")
        if not isinstance(matchups, list):
            if matchups is not None:
                log("warning", f"Poll {index} matchups was not a list; dropping malformed matchups")
            matchups = []
        poll["matchups"] = []
        for matchup_index, matchup in enumerate(matchups):
            if not isinstance(matchup, dict):
                continue
            problem = _matchup_problem(matchup, active_names)
            if problem:
                log("warning", f"Poll {index} matchup {matchup_index} {problem}; dropping")
            else:
                poll["matchups"].append(matchup)
        if not _is_no_poll_placeholder(poll):
            polls.append(poll)

    # One survey released for likely and registered voters is one poll, not two.
    polls, same_survey_removed = dedupe_same_survey_polls(polls)
    if same_survey_removed:
        log("warning", "Removed same-survey population variant(s): " + ", ".join(same_survey_removed))

    # One survey stored at its field end date and its release date under two spellings of the pollster.
    polls, relabeled_removed = merge_relabeled_survey_polls(polls)
    if relabeled_removed:
        log("warning", "Merged relabeled copies of the same survey: " + ", ".join(relabeled_removed))

    polls, duplicates_removed = _drop_near_date_duplicates(polls)
    if duplicates_removed:
        note = str(race_json.get("polling_note") or "")
        names_removed_poll = any(label and label.casefold() in note.casefold() for label in duplicates_removed)
        if names_removed_poll or (is_sponsor_label(note) and any(map(is_sponsor_label, duplicates_removed))):
            race_json["polling_note"] = None
        log("warning", "Removed equivalent near-date polling duplicate(s): " + ", ".join(duplicates_removed))

    if polls != polling:
        dropped = len(polling) - len(polls)
        race_json["polling"] = polls
        log(
            "warning",
            f"Dropped {dropped} malformed, placeholder, or duplicate polling entr{'y' if dropped == 1 else 'ies'}",
        )


# --- candidates ---


def _normalized_link(link: Any) -> Optional[Dict[str, str]]:
    if isinstance(link, str):
        link = {"url": link}
    if not isinstance(link, dict):
        return None
    url = str(link.get("url") or "").strip()
    if not url:
        return None
    link_type = str(link.get("type") or "other").strip()
    return {
        "url": url,
        "title": str(link.get("title") or url).strip() or url,
        "type": link_type if link_type in _LINK_TYPES else "other",
    }


def _sanitize_candidate_links(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    for index, candidate in _candidates(race_json):
        links = candidate.get("links")
        if not isinstance(links, list):
            if links is not None:
                log("warning", f"Candidate {index} links was not a list; dropping malformed links")
            candidate["links"] = []
            continue
        by_url: Dict[str, Dict[str, str]] = {}
        for link in filter(None, map(_normalized_link, links)):
            by_url.setdefault(link["url"], link)
        normalized = list(by_url.values())
        if normalized != links:
            candidate["links"] = normalized
            name = candidate_name(candidate) or f"candidate {index}"
            log("warning", f"Normalized malformed reference links for {name}")


def _issue_quality(issue: Dict[str, Any]) -> tuple[int, int]:
    sources = issue.get("sources")
    has_stance = not is_missing_stance_text(str(issue.get("stance") or "").strip())
    return (int(has_stance), len(sources) if isinstance(sources, list) else 0)


def _sanitize_candidate_issues(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    """Map legacy issue names, drop unknown ones, and replace placeholder stances."""
    for index, candidate in _candidates(race_json):
        issues = candidate.get("issues")
        if not isinstance(issues, dict):
            candidate["issues"] = {}
            continue

        normalized: Dict[str, Any] = {}
        for raw_key, raw_issue in issues.items():
            key = LEGACY_ISSUE_NAMES.get(str(raw_key), str(raw_key))
            if key not in _CANONICAL_ISSUES:
                log("warning", f"Removed noncanonical issue key candidates[{index}].issues.{raw_key}")
                continue
            if not isinstance(raw_issue, dict):
                log("warning", f"Removed malformed issue value candidates[{index}].issues.{raw_key}")
                continue
            issue = dict(raw_issue)
            issue_name = str(issue.get("issue") or key)
            issue["issue"] = LEGACY_ISSUE_NAMES.get(issue_name, issue_name)
            stance = str(issue.get("stance") or "").strip()
            if is_missing_stance_text(stance):
                if is_no_position_stance(stance):
                    issue["stance"] = "No public position found"
                    issue["confidence"] = "low"
                    issue.setdefault("sources", [])
                else:
                    if is_placeholder_junk_stance(stance):
                        record_step_failure(
                            race_json,
                            "issues",
                            RunFailureReason.PLACEHOLDER_CONTENT,
                            f"{candidate_name(candidate)}/{key}: literal placeholder stance {stance!r}",
                        )
                    issue["stance"] = ""
                log("warning", f"Normalized placeholder stance for candidates[{index}].issues.{key}")
            if key not in normalized or _issue_quality(issue) > _issue_quality(normalized[key]):
                normalized[key] = issue

        candidate["issues"] = normalized
        if set(normalized) != set(issues):
            log("warning", f"Normalized legacy/duplicate issue keys for candidate '{candidate_name(candidate)}'")


def _sanitize_roster_sources(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    """Clamp roster_sources[].type to the schema enum: discovery writes them without the tool's checks."""
    for index, candidate in _candidates(race_json):
        sources = candidate.get("roster_sources")
        invalid = [
            source
            for source in (sources if isinstance(sources, list) else [])
            if isinstance(source, dict) and str(source.get("type") or "other").strip().lower() not in SOURCE_CLASSES
        ]
        for source in invalid:
            source["type"] = "other"
        if invalid:
            name = candidate_name(candidate) or f"candidate {index}"
            log("warning", f"Normalized invalid roster_sources type(s) for {name}")


# --- sources, anywhere in the document ---


def _source_dicts(value: Any) -> Iterator[Dict[str, Any]]:
    """Every dict with a ``url`` key, at any depth."""
    if isinstance(value, dict):
        if "url" in value:
            yield value
        for nested in value.values():
            yield from _source_dicts(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _source_dicts(nested)


def _sanitize_optional_source_dates(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    """Convert blank source dates to ``None``: one ``""`` fails validation of the whole document."""
    blank = [
        source
        for source in _source_dicts(race_json)
        if isinstance(source.get("published_at"), str) and not source["published_at"].strip()
    ]
    for source in blank:
        source["published_at"] = None
    if blank:
        log("warning", f"Normalized {len(blank)} blank optional source published_at value(s)")


def _sanitize_source_last_accessed(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    """Repair any unparseable ``last_accessed``.

    The write paths validate it, but baseline sources are carried over verbatim, so a bad value never self-heals.
    """
    repaired = 0
    for source in _source_dicts(race_json):
        if "last_accessed" in source:
            fixed = iso_timestamp_or_now(source["last_accessed"], source.get("retrieved"))
            if fixed != source["last_accessed"]:
                source["last_accessed"] = fixed
                repaired += 1
    if repaired:
        log("warning", f"Repaired {repaired} unparseable source last_accessed value(s)")


# --- the whole document ---


def normalize_schema_fields(race_json: Dict[str, Any], log: Log = _no_log) -> None:
    """Apply schema defaults and migrations in place, keeping pipeline-only fields such as ``agent_metrics``."""
    if not isinstance(race_json.get("schema_version"), str) or not race_json.get("schema_version"):
        race_json["schema_version"] = "0.3"
    _sanitize_candidate_issues(race_json, log)
    _sanitize_polling(race_json, log)
    _sanitize_candidate_links(race_json, log)
    _sanitize_roster_sources(race_json, log)
    _sanitize_optional_source_dates(race_json, log)
    _sanitize_source_last_accessed(race_json, log)
    try:
        race_json.update(RaceJSON.model_validate(race_json).model_dump(mode="json"))
    except Exception:
        return  # The final schema check in run_agent logs what is wrong.


def settle_model_edits(
    race_json: Dict[str, Any], baseline: Optional[Dict[str, Any]], log: Log, *, cause: str, trace_prefix: str = ""
) -> None:
    """Normalize the profile after model edits and put back the baseline citations they dropped.

    Replaces nested dicts, so references into *race_json* taken before this call are stale after it.
    """

    def normalize(stage: str) -> None:
        normalize_schema_fields(race_json, log)
        trace_issue_sources(race_json, f"{trace_prefix}{stage}", log)

    now_iso = datetime.now(timezone.utc).isoformat()
    race_json["updated_utc"] = now_iso
    for _, candidate in _candidates(race_json):
        _normalize_candidate(candidate, now_iso)
    _sanitize_roster(race_json, log)
    normalize("after_normalize_schema_fields")
    restored = preserve_baseline_evidence(race_json, baseline)
    trace_issue_sources(race_json, f"{trace_prefix}after_preserve_baseline_evidence", log)
    if restored:
        log("warning", f"Restored {restored} baseline source citation(s) {cause}")
        normalize("after_restoration_normalize_schema_fields")
