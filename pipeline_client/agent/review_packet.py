"""What the reviewers are shown: the profile without operational fields, what changed, and how it was researched."""

from __future__ import annotations

import copy
import json
from typing import Any, Dict, List

from shared.models import Candidate, CanonicalIssue, RaceJSON

_OPERATIONAL_RACE_FIELDS = frozenset(
    {
        "agent_metrics",
        "candidate_limit_note",
        "generator",
        "pipeline_state",
        "post_run_analysis",
        "reviews",
        "run_audit",
        "validation_grade",
    }
)
_REVIEWABLE_RACE_FIELDS = tuple(field for field in RaceJSON.model_fields if field not in _OPERATIONAL_RACE_FIELDS)
_REVIEWABLE_CANDIDATE_FIELDS = tuple(Candidate.model_fields)
_ISSUES = tuple(issue.value for issue in CanonicalIssue)

#: Searches and page fetches a "no public position" result needs before it counts as researched.
MIN_ABSENCE_RESEARCH_ACTIONS = 2


def build_semantic_review_packet(race_json: Dict[str, Any]) -> Dict[str, Any]:
    """Copy every modeled field of the profile except the operational ones."""
    packet = {field: copy.deepcopy(race_json.get(field)) for field in _REVIEWABLE_RACE_FIELDS}
    candidates = packet.get("candidates")
    if isinstance(candidates, list):
        packet["candidates"] = [
            {field: candidate.get(field) for field in _REVIEWABLE_CANDIDATE_FIELDS}
            if isinstance(candidate, dict)
            else candidate
            for candidate in candidates
        ]
    return packet


def serialize_semantic_review_packet(packet: Dict[str, Any]) -> str:
    """Compact, key-sorted JSON, so equal packets are equal text."""
    return json.dumps(packet, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def is_documented_absence(stance: str) -> bool:
    normalized = stance.casefold()
    return "no public position found" in normalized or "no publicly stated position" in normalized


def research_actions(audit: Any) -> int:
    """Searches plus page fetches recorded in an issue's research audit."""
    if not isinstance(audit, dict):
        return 0
    return int(audit.get("search_calls", 0) or 0) + int(audit.get("page_fetches", 0) or 0)


def absence_is_researched(audit: Any) -> bool:
    return (
        isinstance(audit, dict)
        and audit.get("status") == "completed"
        and research_actions(audit) >= MIN_ABSENCE_RESEARCH_ACTIONS
    )


def build_issue_research_effort_context(race_json: Dict[str, Any]) -> str:
    """Summarize recorded issue research, so reviewers can tell a documented absence from an omission."""
    state = race_json.get("pipeline_state") if isinstance(race_json.get("pipeline_state"), dict) else {}
    attempts = state.get("issue_attempts") if isinstance(state.get("issue_attempts"), dict) else {}
    research = state.get("issue_research") if isinstance(state.get("issue_research"), dict) else {}
    lines: List[str] = []
    for candidate in race_json.get("candidates") or []:
        if not isinstance(candidate, dict) or not candidate.get("name"):
            continue
        name = str(candidate["name"])
        issues = candidate.get("issues") if isinstance(candidate.get("issues"), dict) else {}
        stances = [str((issues.get(issue) or {}).get("stance") or "") for issue in _ISSUES]
        audits = [research.get(f"issues:{name}:{issue}") for issue in _ISSUES]
        tries = [max(0, int(attempts.get(f"issues:{name}:{issue}", 0) or 0)) for issue in _ISSUES]
        absent = [is_documented_absence(stance) for stance in stances]
        unproven = [missing and not absence_is_researched(audit) for missing, audit in zip(absent, audits)]
        lines.append(
            f"- {name}: {sum(bool(stance.strip()) for stance in stances)}/12 terminal issue outputs; "
            f"{sum(count > 0 for count in tries)}/12 slots with recorded pipeline attempts ({sum(tries)} total attempts); "
            f"{sum(absent)} documented no-position outputs; {sum(research_actions(audit) > 0 for audit in audits)}/12 slots "
            f"with recorded search/fetch activity; {sum(unproven)} no-position outputs without sufficient research provenance."
        )
    return "\n".join(lines) or "- No candidate issue-research attempt evidence is present."


def build_review_change_manifest(previous: Dict[str, Any] | None, current: Dict[str, Any]) -> str:
    """List the field paths that changed since the packet the reviewers last judged."""
    if previous is None:
        return "Initial review. No previous revision is available."

    changed_paths: List[str] = []

    def walk(before: Any, after: Any, path: str) -> None:
        if type(before) is not type(after):
            changed_paths.append(path or "$")
        elif isinstance(before, dict):
            for key in sorted(set(before) | set(after)):
                child = f"{path}.{key}" if path else str(key)
                if key not in before or key not in after:
                    changed_paths.append(child)
                else:
                    walk(before[key], after[key], child)
        elif isinstance(before, list):
            if len(before) != len(after):
                changed_paths.append(path)
            for index, (before_item, after_item) in enumerate(zip(before, after)):
                walk(before_item, after_item, f"{path}[{index}]")
        elif before != after:
            changed_paths.append(path or "$")

    walk(previous, current, "")
    if not changed_paths:
        return "No semantic fields changed since the previous review."
    return "Semantic fields changed since the previous review:\n" + "\n".join(f"- {path}" for path in changed_paths)
