"""Deterministic roster sanitization, run before and around the discovery and roster-sync model calls."""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List

from shared.race_titles import STATE_NAMES

from .. import roster
from ._common import _candidate_name

_TERM_LIMITED_NON_CANDIDATE_RE = re.compile(
    r"\b(term[- ]limited|cannot run|can't run|cannot seek|not seeking re-?election|"
    r"not running|ineligible|not eligible|from running again)\b",
    re.IGNORECASE,
)

# The phrase above only says *someone* is ineligible, so it counts only when this candidate is the clause's
# subject ("Her predecessor was term-limited" is not). ``known_ineligible_or_not_running`` is the primary
# removal path, so missing an unusual phrasing here is the safe failure.
_NEGATION_BEFORE_PHRASE_RE = re.compile(r"(?:\bnot|n['’]t|\bnever)\s+(?:\w+\s+)?$", re.IGNORECASE)
_DENIAL_IN_GAP_RE = re.compile(
    r"\b(?:denied|denies|deny|dismissed|dismisses|rejected|rejects|refuted|refutes)\b", re.IGNORECASE
)
_FALSE_AFTER_PHRASE_RE = re.compile(
    r"\b(?:is|are|was|were|proved|proven)\s+(?:\w+\s+)?(?:false|untrue|incorrect|inaccurate|wrong|unfounded)\b",
    re.IGNORECASE,
)


def _exclusion_is_negated(gap: str, after: str) -> bool:
    """True when the matched exclusion phrase is negated, denied, or called false."""
    return bool(
        _NEGATION_BEFORE_PHRASE_RE.search(gap) or _DENIAL_IN_GAP_RE.search(gap) or _FALSE_AFTER_PHRASE_RE.search(after)
    )


_ROSTER_CLAUSE_SPLIT_RE = re.compile(r"[.;:!?|–—]+|\s-\s")
_OFFICE_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:incumbent|former|outgoing|current|gov|governor|lt|lieutenant|sen|senator|rep|representative|"
    r"mayor|state|attorney|general|secretary|treasurer|comptroller|auditor|commissioner|del|delegate|"
    r"assemblymember|councilmember|judge|justice|dr|mr|mrs|ms)\.?\s+)+",
    re.IGNORECASE,
)
_OTHER_PERSON_CUES = frozenset(
    "predecessor predecessors successor opponent opponents rival rivals challenger challengers whose "
    "father mother wife husband son daughter brother sister boss".split()
)
_STATE_NAME_WORDS = frozenset(word.lower() for state in STATE_NAMES.values() for word in state.split())
_SUBJECT_GAP_MAX_WORDS = 12


def _gap_introduces_other_person(gap: str) -> bool:
    words = re.findall(r"[A-Za-z][\w'’-]*", gap)
    if len(words) > _SUBJECT_GAP_MAX_WORDS:
        return True
    for word in words:
        base = re.sub(r"['’]s$", "", word).lower()
        if base in _OTHER_PERSON_CUES:
            return True
        if word[0].isupper() and base not in _STATE_NAME_WORDS:
            return True
    return False


def _subject_name_variants(name: str) -> List[str]:
    """Return the full-name and surname forms a clause subject may use."""
    full = " ".join(name.split())
    tokens = [token.strip(".,") for token in full.split()]
    tokens = [token for token in tokens if token and token.lower() not in roster.NAME_SUFFIXES]
    variants = [full] if full else []
    if tokens and tokens[-1] not in variants:
        variants.append(tokens[-1])
    return variants


def _text_names_candidate_ineligible(name: str, text: str) -> bool:
    """True when a clause in *text* says this candidate, as its subject, cannot or will not run."""
    variants = _subject_name_variants(name)
    if not variants:
        return False
    for clause in _ROSTER_CLAUSE_SPLIT_RE.split(text):
        clause = _OFFICE_TITLE_PREFIX_RE.sub("", clause.strip())
        lowered = clause.lower()
        for variant in variants:
            if not lowered.startswith(variant.lower()):
                continue
            rest = clause[len(variant) :]
            if rest[:1].isalnum() or rest[:1] in {"'", "’"}:
                continue  # "Young" must not match "Youngkin"; "Doe's predecessor" is not Doe
            match = _TERM_LIMITED_NON_CANDIDATE_RE.search(rest)
            if not match:
                continue
            gap = rest[: match.start()]
            if _exclusion_is_negated(gap, rest[match.end() :]):
                continue
            if not _gap_introduces_other_person(gap):
                return True
    return False


def _candidate_roster_texts(candidate: Dict[str, Any]) -> List[str]:
    """Return the candidate's summary and source titles, kept separate so clauses never merge."""
    pieces: List[str] = []
    summary = candidate.get("summary")
    if isinstance(summary, str):
        pieces.append(summary)
    for source in candidate.get("summary_sources") or []:
        if isinstance(source, dict):
            title = source.get("title")
            if isinstance(title, str):
                pieces.append(title)
    return pieces


def _remove_ineligible_officeholders(race_json: Dict[str, Any], log: Any | None = None) -> None:
    """Drop current officeholders the discovery output says cannot run in this race."""
    candidates = race_json.get("candidates")
    if not isinstance(candidates, list):
        return

    kept: List[Any] = []
    removed: List[str] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            kept.append(candidate)
            continue
        name = _candidate_name(candidate)
        if candidate.get("incumbent") is True and any(
            _text_names_candidate_ineligible(name, text) for text in _candidate_roster_texts(candidate)
        ):
            removed.append(str(candidate.get("name") or "unknown"))
            continue
        kept.append(candidate)

    if removed:
        race_json["candidates"] = kept
        if log:
            log(
                "warning",
                "Removed ineligible incumbent/non-candidate entries from discovery roster: " + ", ".join(removed),
            )


def _remove_inactive_candidates(race_json: Dict[str, Any], log: Any | None = None) -> None:
    """Drop candidates explicitly marked withdrawn by the roster tools.

    Never infer an exit from summary text, which can mention past primary losses; that goes through
    the ``remove_candidate`` guards.
    """
    candidates = race_json.get("candidates")
    if not isinstance(candidates, list):
        return

    kept: List[Any] = []
    removed: List[str] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            kept.append(candidate)
            continue

        if candidate.get("withdrawn") is True:
            removed.append(str(candidate.get("name") or "unknown"))
            continue

        kept.append(candidate)

    if removed:
        race_json["candidates"] = kept
        if log:
            log("warning", "Removed inactive candidates from discovery roster: " + ", ".join(removed))


def _remove_known_ineligible_candidates(race_json: Dict[str, Any], log: Any | None = None) -> None:
    """Drop candidates the model listed in ``known_ineligible_or_not_running`` but left in ``candidates``."""
    state = race_json.get("pipeline_state")
    identity = state.get("race_identity") if isinstance(state, dict) else None
    if not isinstance(identity, dict):
        return
    banned = identity.get("known_ineligible_or_not_running")
    if not isinstance(banned, list) or not banned:
        return
    banned_norm = {str(name).strip().lower() for name in banned if isinstance(name, str) and str(name).strip()}
    if not banned_norm:
        return
    candidates = race_json.get("candidates")
    if not isinstance(candidates, list):
        return
    kept: List[Dict[str, Any]] = []
    removed: List[str] = []
    for candidate in candidates:
        name = _candidate_name(candidate) if isinstance(candidate, dict) else ""
        if name and name.strip().lower() in banned_norm:
            removed.append(name)
        else:
            kept.append(candidate)
    if removed:
        race_json["candidates"] = kept
        if log:
            log("info", f"    Removed known-ineligible/not-running candidate(s): {', '.join(removed)}")


def _sanitize_roster(race_json: Dict[str, Any], log: Any | None = None) -> None:
    """Apply deterministic roster constraints before downstream fan-out."""
    roster.normalize_candidate_entries(race_json, log)
    _remove_ineligible_officeholders(race_json, log)
    _remove_inactive_candidates(race_json, log)
    _remove_known_ineligible_candidates(race_json, log)
    roster.cap_roster(race_json, log)
    race_json.pop("candidate_limit_note", None)


def _record_provisional_roster(race_json: Dict[str, Any], log: Any | None = None) -> None:
    """Mark the roster as evidenced but possibly incomplete, and say why.

    Routine before a primary, when no qualified-candidate list has been published yet.
    """
    from shared.run_health import RunFailureReason, record_step_failure

    identity = (race_json.get("pipeline_state") or {}).get("race_identity") or {}
    primary_status = str(identity.get("primary_status") or "").strip()
    contest_stage = str(identity.get("contest_stage") or "").strip()

    links: List[str] = []
    for candidate_url in (identity.get("official_roster_source_url"), race_json.get("ballotpedia_url")):
        url = str(candidate_url or "").strip()
        if url and url not in links:
            links.append(url)

    names = [_candidate_name(candidate) for candidate in race_json.get("candidates") or []]
    names = [name for name in names if name]

    note_parts = [
        f"We could not confirm the complete candidate field for this contest. "
        f"The {len(names)} candidate(s) listed are each supported by their own sources, "
        f"but no authoritative qualified, certified, or ballot list was retrievable, "
        f"so others may be missing."
    ]
    if primary_status:
        note_parts.append(primary_status)
    if contest_stage == "pre_primary":
        note_parts.append("Expect this to firm up once the filing deadline passes and an official list is published.")
    else:
        note_parts.append("This should be updated as official sources become available.")
    if links:
        note_parts.append("Sources consulted: " + "; ".join(links))
    # Model-supplied text such as primary_status rarely ends in punctuation.
    note = " ".join(part if part.rstrip().endswith((".", "!", "?")) else f"{part.rstrip()}." for part in note_parts)

    pipeline_state = race_json.setdefault("pipeline_state", {})
    pipeline_state["roster_research"] = {
        "finalized_at": datetime.now(timezone.utc).isoformat(),
        "contest_stage": str(race_json.get("contest_stage") or "unknown"),
        "summary": note,
        "active_candidate_count": len(names),
        "candidate_names": names,
        "completeness_sources": [],
        "completeness_status": "unproven",
        "completeness_note": note,
        "completeness_reference_urls": links,
    }

    record_step_failure(race_json, "discovery", RunFailureReason.ROSTER_COMPLETENESS_UNPROVEN, note)
    if log:
        log("warning", f"    Roster kept as provisional: complete field unconfirmed ({len(names)} candidate(s))")
