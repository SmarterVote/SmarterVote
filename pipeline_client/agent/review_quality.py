"""Deterministic quality rules, run beside the model reviewers."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import unquote, urlparse

from shared.models import CanonicalIssue, RaceJSON
from shared.neutrality import neutrality_flags

from .polling_quality import polling_semantic_problem
from .review_packet import absence_is_researched, build_semantic_review_packet, is_documented_absence

Flag = Dict[str, Any]

_STALE_ACCESS_THRESHOLD = timedelta(days=365)
_REQUIRED_ISSUES = frozenset(issue.value for issue in CanonicalIssue)


def _flag(field: str, severity: str, concern: str, suggestion: str) -> Flag:
    return {"field": field, "concern": concern, "suggestion": suggestion, "severity": severity}


def is_substantive_race_description(description: Any, title: Any = "") -> bool:
    """Return True when a race description is meaningfully more than its title."""
    if not isinstance(description, str):
        return False
    text = " ".join(description.split())
    normalized_title = " ".join(str(title or "").split()).casefold()
    if len(text) < 120 or len(text.split()) < 20:
        return False
    if normalized_title and text.casefold() == normalized_title:
        return False
    return sum(text.count(mark) for mark in ".!?") >= 2


def _implausible_incumbency_claim(race_json: Dict[str, Any]) -> Optional[str]:
    office = str(race_json.get("office") or "").casefold()
    term_years = 2 if "house" in office or "representative" in office else 6 if "senate" in office else None
    if term_years is None:
        return None
    election_date = str(race_json.get("election_date") or "")
    try:
        election_year = int(election_date[:4])
    except (TypeError, ValueError):
        return None

    plausible_terms = []
    for candidate in race_json.get("candidates") or []:
        if not isinstance(candidate, dict) or not candidate.get("incumbent"):
            continue
        starts = [
            entry.get("start_year")
            for entry in candidate.get("career_history") or []
            if isinstance(entry, dict)
            and isinstance(entry.get("start_year"), int)
            and (
                "representative" in str(entry.get("title") or "").casefold()
                or "senator" in str(entry.get("title") or "").casefold()
            )
        ]
        if starts:
            plausible_terms.append(max(1, (election_year - min(starts) + term_years - 1) // term_years))
    if not plausible_terms:
        return None

    forecast_text = json.dumps(race_json.get("forecast") or {}, ensure_ascii=True)
    for match in re.finditer(r"\b(\d+)[ -]term\b", forecast_text, flags=re.IGNORECASE):
        claimed_terms = int(match.group(1))
        if claimed_terms > max(plausible_terms) + 1:
            return f"Forecast claims a {claimed_terms}-term incumbency, but candidate career dates support at most about {max(plausible_terms)} completed terms."
    return None


# --- image filenames ---

# Words a photo's filename carries that are not its subject's name.
_IMAGE_NAME_STOPWORDS = frozenset(
    """
    congress congressional senate senator house rep representative gov governor candidate campaign official
    portrait headshot photo image img pic picture profile avatar thumb thumbnail final small medium large web
    square crop cropped edit edited copy new updated scaled resized for the and of district county state
    committee party democratic republican libertarian green independent press news media release jr sr ii iii iv
    dr mr mrs ms screenshot untitled design picsart envato labs base dpi
    """.split()
)
_IMAGE_NAME_TOKEN = re.compile(r"[A-Za-z][a-z]{2,}")


def _fold_accents(text: str) -> str:
    """Strip diacritics so `Duenas` matches `Dueñas`."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(ch))


def _image_basename(url: str) -> str:
    try:
        basename = unquote(urlparse(str(url)).path).rsplit("/", 1)[-1]
    except Exception:
        return ""
    return re.sub(r"\.[A-Za-z0-9]{1,5}$", "", _fold_accents(basename))


def _image_filename_name_tokens(url: str) -> set[str]:
    """Name-like words in an image filename; empty for an opaque one such as a UUID or a hash."""
    tokens = {match.group(0).lower() for match in _IMAGE_NAME_TOKEN.finditer(_image_basename(url))}
    # A name word has a vowel; the upload id `fu_scd4d3djdzh8w2c` otherwise reads as two names.
    return {token for token in tokens if token not in _IMAGE_NAME_STOPWORDS and re.search(r"[aeiouy]", token)}


def _candidate_name_tokens(name: str) -> set[str]:
    parts = {part.strip(".,'\"").lower() for part in re.split(r"[\s\-']+", _fold_accents(name or "")) if part.strip()}
    return {part for part in parts if len(part) > 2 and part not in _IMAGE_NAME_STOPWORDS}


def image_filename_contradicts_candidate(url: Any, name: Any) -> bool:
    """True when the filename names somebody, and it is not this candidate.

    It needs two name-like words, since one may be a nickname, photographer or event, and a miss on every token.
    co-house-04 stored `JohnPadoraJr2025.jpg`, a real and reachable portrait, as Douglas Mangeris.
    """
    if not url or not name:
        return False
    filename_tokens = _image_filename_name_tokens(url)
    candidate_tokens = _candidate_name_tokens(name)
    if len(filename_tokens) < 2 or not candidate_tokens or filename_tokens & candidate_tokens:
        return False
    # The tokenizer splits "LaLota" and cannot split "dougmangeris", so compare the flattened basename as well.
    flattened = re.sub(r"[^a-z]", "", _image_basename(url).lower())
    return not any(token in flattened for token in candidate_tokens)


# --- rules ---


def _is_stale(last_accessed: Any, now: datetime) -> bool:
    try:
        accessed_at = datetime.fromisoformat(str(last_accessed).replace("Z", "+00:00"))
    except ValueError:
        return False
    if accessed_at.tzinfo is None:
        accessed_at = accessed_at.replace(tzinfo=timezone.utc)
    return now - accessed_at > _STALE_ACCESS_THRESHOLD


def _source_flags(race_json: Dict[str, Any]) -> Iterator[Flag]:
    """URLs repeated within one source list, and long-unchecked sources, anywhere in the reviewed profile.

    One source may support several claims: advice to remove a shared citation would strip it from all of them.
    """
    now = datetime.now(timezone.utc)
    duplicates: List[tuple[str, str]] = []
    stale: List[str] = []

    def scan(value: Any, path: str) -> None:
        if isinstance(value, dict):
            if value.get("url") and value.get("last_accessed") and _is_stale(value["last_accessed"], now):
                stale.append(path)
            for key, child in value.items():
                scan(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            first_path: Dict[str, str] = {}
            for index, child in enumerate(value):
                child_path = f"{path}[{index}]"
                url = child.get("url") if isinstance(child, dict) else None
                if isinstance(url, str) and url and first_path.setdefault(url, child_path) != child_path:
                    duplicates.append((child_path, first_path[url]))
                scan(child, child_path)

    scan(build_semantic_review_packet(race_json), "")
    for path, original in sorted(duplicates):
        concern = f"Duplicate source URL also appears at {original}."
        yield _flag(path, "info", concern, "Remove the redundant source entry.")
    for path in sorted(stale):
        yield _flag(
            f"{path}.last_accessed",
            "warning",
            "Source access verification is more than one year old.",
            "Re-open the source and refresh last_accessed before publishing.",
        )


def _stance_flags(path: str, issue_data: Dict[str, Any], recorded_audit: Any) -> Iterator[Flag]:
    stance = str(issue_data.get("stance") or "").strip()
    if not stance or issue_data.get("sources"):
        return  # A sourced absence is itself evidence of research; older drafts predate audits.
    if not is_documented_absence(stance):
        # Error, not warning: an unsourced claim about a named person is the one defect that does real harm if it ships.
        yield _flag(
            f"{path}.sources",
            "error",
            "Substantive issue stance has no supporting sources.",
            "Add a source, or replace the stance with a documented no-position result.",
        )
        return
    # The stance's own audit is durable; pipeline_state covers only candidates the latest run touched.
    audit = issue_data.get("research_audit")
    if not isinstance(audit, dict):
        audit = recorded_audit
    if audit is None:
        yield _flag(
            f"{path}.stance",
            "info",
            "No-position result has no recorded research telemetry; this legacy draft predates provenance logging.",
            "Retain supporting sources when available; future issue runs will record search provenance.",
        )
    elif not absence_is_researched(audit):
        yield _flag(
            f"{path}.stance",
            "error",
            "No-position result lacks a completed audit with at least two recorded research actions.",
            "Run the issues phase so absence is documented after an actual bounded search.",
        )


def _candidate_flags(
    path: str, candidate: Dict[str, Any], issue_research: Dict[str, Any], *, issues_step_ran: bool
) -> Iterator[Flag]:
    if image_filename_contradicts_candidate(candidate.get("image_url"), candidate.get("name")):
        yield _flag(
            f"{path}.image_url",
            "warning",
            "Stored image filename names a different person than this candidate; the photo may belong to somebody else.",
            "Open the image and confirm it shows this candidate; clear image_url if it does not.",
        )
    issues = candidate.get("issues") if isinstance(candidate.get("issues"), dict) else {}
    missing_issues = sorted(_REQUIRED_ISSUES - set(issues))
    if missing_issues:
        yield _flag(
            f"{path}.issues",
            "error" if issues_step_ran else "info",
            f"Candidate is missing canonical issues: {', '.join(missing_issues)}.",
            "Complete all canonical issue stances before final review."
            if issues_step_ran
            else "Issue research was not part of this run; queue the issues step when depth is wanted.",
        )
    summary = candidate.get("summary")
    if isinstance(summary, str) and summary.strip() and not candidate.get("summary_sources"):
        yield _flag(
            f"{path}.summary_sources",
            "warning",
            "Candidate summary has no supporting sources.",
            "Add sources supporting the biographical and campaign claims in the summary.",
        )
    for kind, concern, suggestion in (
        (
            "donor",
            "Candidate finance summary has no supporting sources.",
            "Add an FEC filing or another reliable campaign-finance source.",
        ),
        (
            "voting",
            "Candidate voting or public-record summary has no supporting sources.",
            "Add official legislative, government, or reliable public-record sources.",
        ),
    ):
        sourced = candidate.get(f"{kind}_sources") or candidate.get(f"{kind}_source_url")
        if str(candidate.get(f"{kind}_summary") or "").strip() and not sourced:
            yield _flag(f"{path}.{kind}_sources", "warning", concern, suggestion)
    for issue_name, issue_data in issues.items():
        if isinstance(issue_data, dict):
            recorded = issue_research.get(f"issues:{candidate.get('name')}:{issue_name}")
            yield from _stance_flags(f"{path}.issues.{issue_name}", issue_data, recorded)


def _profile_flags(race_json: Dict[str, Any], *, issues_step_ran: bool) -> Iterator[Flag]:
    try:
        RaceJSON.model_validate(race_json)
    except Exception as exc:
        concern = f"RaceJSON schema validation failed: {exc}"
        yield _flag("$", "error", concern, "Correct the schema errors before publishing.")
    if not is_substantive_race_description(race_json.get("description"), race_json.get("title")):
        yield _flag(
            "description",
            "error",
            "Race description is missing, title-like, or too brief to explain the contest.",
            "Write a 3-4 sentence nonpartisan overview covering the office, candidates, political context, "
            "and key contrasts.",
        )
    yield from _source_flags(race_json)
    for index, poll in enumerate(race_json.get("polling") or []):
        problem = polling_semantic_problem(poll, race_json.get("polling_note"))
        if problem:
            yield _flag(
                f"polling[{index}]",
                "error",
                problem,
                "Remove the entry or replace it with a genuine opinion poll from a named polling organization.",
            )
    incumbency_problem = _implausible_incumbency_claim(race_json)
    if incumbency_problem:
        yield _flag(
            "forecast.rationale",
            "error",
            incumbency_problem,
            "Recalculate years and completed terms from the candidate's documented service dates.",
        )
    state = race_json.get("pipeline_state") if isinstance(race_json.get("pipeline_state"), dict) else {}
    issue_research = state.get("issue_research") if isinstance(state.get("issue_research"), dict) else {}
    for index, candidate in enumerate(race_json.get("candidates") or []):
        if isinstance(candidate, dict):
            yield from _candidate_flags(f"candidates[{index}]", candidate, issue_research, issues_step_ran=issues_step_ran)
    yield from neutrality_flags(race_json)


def check_profile_quality(race_json: Dict[str, Any], *, issues_step_ran: bool = True) -> Dict[str, Any]:
    """Review the profile against the deterministic rules.

    Without *issues_step_ran*, missing stances are information only: a refresh must not fail over work it never did.
    """
    flags = list(_profile_flags(race_json, issues_step_ran=issues_step_ran))
    return {
        "model": "automated-profile-quality",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "verdict": "flagged" if flags else "approved",
        "score": None,
        "flags": flags,
        "summary": f"Found {len(flags)} profile quality issue(s)."
        if flags
        else "Deterministic profile quality checks passed.",
    }
