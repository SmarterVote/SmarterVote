"""Tools that decide who is in the race: add, remove, rename, cite, identify and finalize.

Every free check runs before ``require_verdicts``, so the adjudicator is paid only for evidence that could be accepted.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Callable, Dict

from ..evidence import url_key
from ..roster import ROSTER_CAP, blank_candidate, is_placeholder_name
from ..roster_adjudicator import Claim
from ..roster_contract import CONTEST_STAGES, lacks_tier3_corroboration, removal_grounds_sentence
from ..roster_evidence import (
    _adjudicator_reason,
    _adjudicator_supports,
    _canonical_roster_name,
    _normalize_observed_roster_sources,
    _qualifying_candidate_addition_sources,
    _record_verdict_on_source,
    _roster_completeness_source_rejection_reason,
    _roster_source_rejection_summary,
    _roster_source_text,
    _source_omits_candidate_from_roster,
    _source_proves_different_contest,
    _source_states_field_size,
    _text_names_candidate,
    require_verdicts,
)
from .common import Handler, active_candidates, find_candidate, with_candidate
from .other_races import _get_other_state_candidates

# Metadata field names stored as candidates ("updated_utc") are clearly not human names.
_METADATA_KEY_RE = re.compile(r"^[a-z][a-z0-9_]+$")

_FINALIZE_BLOCKED = "ERROR: roster finalization blocked. "


def _race_id(race_json: Dict[str, Any]) -> str:
    return str(race_json.get("id") or "").strip()


def _stored_content_sources(race_json: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Roster sources retrieved by earlier runs, by URL."""
    return {
        url_key(source["url"]): dict(source)
        for candidate in race_json.get("candidates", [])
        if isinstance(candidate, dict)
        for source in candidate.get("roster_sources") or []
        if isinstance(source, dict)
        and str(source.get("url") or "").strip()
        and source.get("retrieval_status") == "content"
        and source.get("evidence_tier") in {1, 2}
        and source.get("evidence")
    }


def _existing_nominee(race_json: Dict[str, Any], party: str) -> tuple[str, str] | None:
    """Return the (name, party) of a stored candidate already described as *party*'s nominee."""
    party_key = "democratic" if "democrat" in party.lower() else "republican" if "republican" in party.lower() else ""
    if not party_key:
        return None
    for existing in race_json.get("candidates", []):
        if not isinstance(existing, dict) or party_key not in str(existing.get("party") or "").lower():
            continue
        profile_text = " ".join(str(existing.get(field) or "") for field in ("summary", "donor_summary", "voting_summary"))
        if re.search(r"\b(?:the )?(?:democratic|republican|gop)?\s*nominee\b", profile_text, re.IGNORECASE):
            return existing.get("name") or "existing candidate", party_key.title()
    return None


def _submitted_completeness_sources(
    args: Dict[str, Any], race_id: str, stored: Dict[str, Dict[str, Any]]
) -> list[Dict[str, Any]]:
    """The submitted sources this run fetched, plus the stored copy of any submitted URL an earlier run fetched."""
    sources = _normalize_observed_roster_sources(
        args.get("completeness_sources"),
        race_id=race_id,
        research_trace=args.get("_research_trace"),
        require_fetch=True,
        infer_fetched_news=True,
    )
    seen = {url_key(source.get("url")) for source in sources}
    for submitted in args.get("completeness_sources") or []:
        key = url_key(submitted.get("url")) if isinstance(submitted, dict) else None
        if key in stored and key not in seen:
            sources.append(dict(stored[key]))
            seen.add(key)
    return sources


def _completeness_error(args: Dict[str, Any], rejections: list[str]) -> str:
    if rejections:
        detail = "; ".join(rejections)
    elif args.get("completeness_sources"):
        # Say they were unfetched, or the model searches for more URLs instead of calling fetch_page.
        submitted_count = len([source for source in args["completeness_sources"] if isinstance(source, dict)])
        detail = (
            f"{submitted_count} source(s) were supplied but discarded because they were never "
            "retrieved in this run — call fetch_page on the roster URL first, then cite it"
        )
    else:
        detail = "no sources were supplied"
    return (
        f"{_FINALIZE_BLOCKED}Candidate-level evidence proves membership, not completeness. "
        "Provide retrieved completeness_sources quoting the authoritative qualified/certified/ballot list "
        f"for this exact contest ({detail})."
    )


def _proposed_candidates(
    race_json: Dict[str, Any], args: Dict[str, Any], completeness: list[Dict[str, Any]]
) -> tuple[list[Dict[str, Any]], str | None]:
    """Build the submitted roster without storing it. Returns ``(candidates, problem)``."""
    specs = args["candidates"]
    if not isinstance(specs, list) or not specs:
        return [], "The proposed candidates list must not be empty."
    if len(specs) > ROSTER_CAP:
        return [], f"The active roster exceeds the {ROSTER_CAP}-candidate cap."
    names = [str(spec.get("name") or "").strip() for spec in specs if isinstance(spec, dict)]
    if len(names) != len(specs) or not all(names):
        return [], "Every proposed candidate needs a non-empty name."
    canonical_names = {_canonical_roster_name(name) for name in names}
    if len(canonical_names) != len(names):
        return [], "The proposed roster contains duplicate candidate names."
    extracted_names = [str(name).strip() for name in args.get("source_candidate_names") or [] if str(name).strip()]
    if {_canonical_roster_name(name) for name in extracted_names} != canonical_names:
        return [], (
            "source_candidate_names must match the proposed candidate "
            "roster extracted from the completeness evidence (middle initials and suffixes may differ)."
        )

    # Finalization must never silently drop an active candidate; removal has its own evidence contract.
    dropped = [
        str(candidate["name"]).strip()
        for candidate in active_candidates(race_json)
        if _canonical_roster_name(candidate["name"]) not in canonical_names
    ]
    if dropped:
        return [], (
            f"The proposed roster silently drops active candidate(s): {', '.join(dropped)}. "
            "Keep them in the proposed roster, or call remove_candidate "
            "first with evidence satisfying the withdrawal, wrong-contest, or roster-omission contract."
        )

    race_id = _race_id(race_json)
    existing_by_name = {
        str(candidate.get("name") or "").strip().casefold(): candidate
        for candidate in race_json.get("candidates", [])
        if isinstance(candidate, dict) and candidate.get("name")
    }
    candidates = []
    missing_evidence = []
    for name, spec in zip(names, specs):
        observed = _normalize_observed_roster_sources(
            spec.get("roster_sources"), race_id=race_id, research_trace=args.get("_research_trace")
        )
        sources = _qualifying_candidate_addition_sources(
            observed + completeness, candidate_name=name, race_id=race_id, require_corroboration=False
        )
        if not sources:
            missing_evidence.append(name)
            continue
        existing = existing_by_name.get(name.casefold()) or {}
        party = str(spec.get("party") or "Unknown")
        incumbent = bool(spec.get("incumbent", existing.get("incumbent", False)))
        candidates.append(
            {
                **blank_candidate(name, party, incumbent),
                **existing,
                "name": name,
                "party": party,
                "incumbent": incumbent,
                "roster_sources": sources,
                "withdrawn": False,
                "withdrawal_reason": None,
            }
        )
    if missing_evidence:
        return [], (
            "These proposed candidates lack observed current-cycle "
            f"exact-contest evidence: {', '.join(missing_evidence)}. Fetch or search sources that name them."
        )
    return candidates, None


def _stored_candidates(race_json: Dict[str, Any]) -> tuple[list[Dict[str, Any]], str | None]:
    """Check the stored roster when no candidates were submitted. Returns ``(candidates, problem)``."""
    candidates = active_candidates(race_json)
    if not candidates:
        return [], "Add at least one verified active candidate."
    missing_evidence = [
        str(candidate["name"]).strip()
        for candidate in candidates
        if not _qualifying_candidate_addition_sources(
            candidate.get("roster_sources"), candidate_name=str(candidate["name"]).strip(), race_id=_race_id(race_json)
        )
    ]
    if missing_evidence:
        return [], (
            "These active candidates lack durable current-cycle "
            f"exact-contest roster evidence: {', '.join(missing_evidence)}. Search/fetch authoritative "
            "sources, then call set_candidate_roster_sources or remove proven wrong-contest entries."
        )
    return candidates, None


def _roster_to_finalize(
    race_json: Dict[str, Any], args: Dict[str, Any], completeness: list[Dict[str, Any]]
) -> tuple[list[Dict[str, Any]], str | None]:
    """Return the roster that *completeness* covers as ``(candidates, problem)``, changing nothing."""
    if args.get("candidates") is not None:
        candidates, problem = _proposed_candidates(race_json, args, completeness)
    else:
        candidates, problem = _stored_candidates(race_json)
    if problem:
        return [], problem

    combined_evidence = " ".join(_roster_source_text(source) for source in completeness)
    uncovered = [
        str(candidate["name"]).strip()
        for candidate in candidates
        if not _text_names_candidate(str(candidate["name"]).strip(), combined_evidence)
    ]
    # A page that states the field size describes the field even if it does not repeat every name; membership is
    # enforced separately above.
    if uncovered and not any(_source_states_field_size(source) for source in completeness):
        return [], (
            "Completeness evidence does not name every active candidate: "
            f"{', '.join(uncovered)}. Quote the full authoritative list, not candidate-only excerpts."
        )
    return candidates, None


def make_roster_handlers(race_json: Dict[str, Any], log: Callable) -> Dict[str, Handler]:
    # Snapshot before this loop edits the roster: a refresh may reuse a retrieved document without fetching it again,
    # and only the stored object is trusted.
    stored_sources = _stored_content_sources(race_json)
    other_state_candidates = lru_cache(maxsize=None)(lambda race_id, state: _get_other_state_candidates(race_id, state))

    def observed_sources(args: Dict[str, Any], key: str) -> list[Dict[str, Any]]:
        return _normalize_observed_roster_sources(
            args.get(key), race_id=_race_id(race_json), research_trace=args.get("_research_trace")
        )

    def add_candidate(args: Dict[str, Any]) -> str:
        name = args["name"]
        if is_placeholder_name(name):
            log("warning", f"    add_candidate('{name}') BLOCKED: placeholder/test name rejected")
            return (
                f"Blocked: '{name}' looks like a placeholder name, not a real candidate. Only add confirmed real candidates."
            )
        if find_candidate(race_json, name):
            return f"Candidate '{name}' already exists — skipping."
        race_id = _race_id(race_json)
        state = race_json.get("state")
        if state and any(name.strip().lower() == other.lower() for other in other_state_candidates(race_id, state)):
            log("warning", f"    add_candidate('{name}') BLOCKED: candidate is already active in another race in {state}.")
            return (
                f"Blocked adding '{name}': This candidate is already registered as an active candidate in "
                f"another race in {state} for this election cycle. A candidate cannot run in multiple concurrent "
                "statewide or federal contests. Verify the office, district, and candidate name."
            )
        party = str(args.get("party") or "")
        nominee = _existing_nominee(race_json, party)
        if nominee:
            nominee_name, nominee_party = nominee
            log(
                "warning",
                f"    add_candidate('{name}') BLOCKED: {nominee_name} is already identified as the {nominee_party} nominee.",
            )
            return (
                f"Blocked adding '{name}': {nominee_name} is already the {nominee_party} nominee. "
                "Only replace a nominee after a verified withdrawal or disqualification."
            )

        supplied = observed_sources(args, "roster_sources")
        detail = ""
        roster_sources = _qualifying_candidate_addition_sources(supplied, candidate_name=name, race_id=race_id)
        if roster_sources:
            require_verdicts(args, Claim.MEMBERSHIP, name, roster_sources)
            roster_sources = [
                source for source in roster_sources if _adjudicator_supports(args, Claim.MEMBERSHIP, source.get("url"))
            ]
            if not roster_sources or lacks_tier3_corroboration(roster_sources):
                roster_sources = []
                detail = _roster_source_rejection_summary(supplied, candidate_name=name, race_id=race_id, args=args)
        elif isinstance(args.get("_research_trace"), dict) and not supplied:
            detail = "none of the cited URLs appeared in this run's actual search/fetch trace"
        else:
            detail = _roster_source_rejection_summary(supplied, candidate_name=name, race_id=race_id)
        if not roster_sources:
            log("warning", f"    add_candidate('{name}') BLOCKED: {detail}")
            return (
                f"Blocked adding '{name}': {detail}. "
                "Provide persisted, dated current-cycle evidence that explicitly names the candidate and exact race. "
                "Retrieved official/FEC content is Tier 1; retrieved campaign, exact-race Ballotpedia, or credible "
                "news content is Tier 2; blocked-page snippets are Tier 3 and require two independent sources unless "
                "the snippet is from an official/FEC source."
            )
        for source in roster_sources:
            _record_verdict_on_source(source, args, Claim.MEMBERSHIP)
        candidate = {**blank_candidate(name, party, args.get("incumbent", False)), "roster_sources": roster_sources}
        race_json.setdefault("candidates", []).append(candidate)
        log("info", f"    Added candidate: {name} ({args.get('party', '?')})")
        return f"Added candidate '{name}'."

    def remove_candidate(args: Dict[str, Any]) -> str:
        name = args["name"]
        reason = args.get("reason", "").strip()
        candidate = find_candidate(race_json, name)
        if not candidate:
            return f"Candidate '{name}' not found — no action taken."
        others = [other for other in active_candidates(race_json) if other["name"] != name]

        if args.get("wrong_contest") is True:
            return remove_disproved(
                args,
                Claim.WRONG_CONTEST,
                "wrong-contest",
                lambda source: _source_proves_different_contest(source, candidate_name=name),
                others,
                f"ERROR: wrong-contest removal blocked for '{name}'. Provide a current source that names the "
                "candidate and explicitly identifies the different office/district.",
            )
        if args.get("not_on_roster") is True:
            if candidate.get("incumbent") is True:
                return (
                    f"ERROR: roster-absence removal blocked for '{name}': they are recorded as the incumbent. "
                    "An incumbent missing from one listing is far more likely a bad snippet than a phantom "
                    "candidate. Use a withdrawal/retirement reason with a dated source instead."
                )
            other_names = [
                str(other["name"])
                for other in race_json.get("candidates", [])
                if isinstance(other, dict) and other.get("name") and other.get("name") != name
            ]
            return remove_disproved(
                args,
                Claim.OMISSION,
                "unlisted",
                lambda source: _source_omits_candidate_from_roster(
                    source, candidate_name=name, race_id=_race_id(race_json), other_roster_names=other_names
                ),
                others,
                f"ERROR: roster-absence removal blocked for '{name}'. Cite the best roster listing you have "
                "for this exact race and cycle — an official/certified candidate list, or the current "
                "Ballotpedia election page. Its evidence text must name at least two other candidates who "
                "are on this profile (proving the listing actually loaded and enumerates the field) and "
                f"must not mention '{name}'. A blocked, empty, or truncated page is not evidence of absence.",
            )

        if _METADATA_KEY_RE.match(name):
            delete_entries(name)
            log("info", f"    🗑️ Deleted malformed candidate entry '{name}'")
            return f"Deleted malformed entry '{name}' from candidates list."

        if not others:
            log(
                "warning",
                f"    remove_candidate('{name}') BLOCKED - removing this candidate would leave no active candidates.",
            )
            return (
                f"ERROR: remove_candidate blocked. Removing '{name}' would leave the race with no active candidates. "
                "Find and add the verified remaining candidate(s) first, or keep this candidate until exit evidence is certain."
            )
        if reason:
            require_verdicts(args, Claim.WITHDRAWAL, name, [{"evidence": reason}])
        if not _adjudicator_supports(args, Claim.WITHDRAWAL):
            detail = _adjudicator_reason(args, Claim.WITHDRAWAL)
            log("warning", f"    ⚠️ remove_candidate('{name}') BLOCKED — {detail} (reason given: {reason!r})")
            return (
                f"ERROR: remove_candidate blocked for '{name}'. {detail} "
                f"Use this tool only when the candidate has actually left the race: {removal_grounds_sentence()}. "
                "Say which, plainly, in the reason. If instead you found no evidence this person "
                "was ever a candidate here, call remove_candidate with not_on_roster=true and cite "
                "the roster listing for this race that enumerates the field without them. Do NOT "
                "use this tool to fix data quality issues."
            )
        candidate["withdrawn"] = True
        candidate["withdrawal_reason"] = reason or None
        log("info", f"    🚪 Marked withdrawn: {name} ({reason or 'no reason given'})")
        return (
            f"Marked candidate '{name}' as withdrawn ({reason or 'no reason given'}). "
            "Data preserved; candidate will be hidden from main race view."
        )

    def delete_entries(name: str) -> None:
        race_json["candidates"] = [
            candidate
            for candidate in race_json["candidates"]
            if not isinstance(candidate, dict) or candidate.get("name") != name
        ]

    def remove_disproved(
        args: Dict[str, Any],
        claim: str,
        label: str,
        is_proof: Callable[[Dict[str, Any]], bool],
        others: list[Dict[str, Any]],
        blocked: str,
    ) -> str:
        """Delete a candidate shown never to have been in this race."""
        name = args["name"]
        proof = [source for source in observed_sources(args, "sources") if is_proof(source)]
        if not proof:
            return blocked
        if not others:
            return f"ERROR: {label} removal blocked. Add the verified correct roster before removing '{name}'."
        require_verdicts(args, claim, name, proof)
        proof = [source for source in proof if _adjudicator_supports(args, claim, source.get("url"))]
        if not proof:
            return blocked
        delete_entries(name)
        log("info", f"    Removed {label} candidate: {name} ({args.get('reason', '').strip() or proof[0].get('url')})")
        return f"Removed {label} candidate '{name}' from the active roster."

    def rename_candidate(args: Dict[str, Any]) -> str:
        old_name, new_name = args["old_name"], args["new_name"]
        candidate = find_candidate(race_json, old_name)
        if not candidate:
            return f"Candidate '{old_name}' not found."
        # Tools find candidates by name, so two entries with one name would send edits to the wrong person.
        if any(
            other is not candidate and isinstance(other, dict) and other.get("name") == new_name
            for other in race_json["candidates"]
        ):
            return f"ERROR: another candidate is already named '{new_name}'; '{old_name}' was not renamed."
        candidate["name"] = new_name
        log("info", f"    Renamed: {old_name} -> {new_name}")
        return f"Renamed '{old_name}' to '{new_name}'."

    @with_candidate(race_json)
    def set_candidate_roster_sources(candidate: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        race_id = _race_id(race_json)
        supplied = observed_sources(args, "sources")
        # Already on the roster, so one valid source is enough; corroboration guards only additions.
        sources = _qualifying_candidate_addition_sources(
            supplied, candidate_name=name, race_id=race_id, require_corroboration=False
        )
        detail = ""
        if sources:
            require_verdicts(args, Claim.MEMBERSHIP, name, sources)
            sources = [source for source in sources if _adjudicator_supports(args, Claim.MEMBERSHIP, source.get("url"))]
            if not sources:
                detail = _roster_source_rejection_summary(supplied, candidate_name=name, race_id=race_id, args=args)
        elif isinstance(args.get("_research_trace"), dict) and not supplied:
            detail = "none of the cited URLs appeared in this run's actual search/fetch trace"
        else:
            detail = _roster_source_rejection_summary(supplied, candidate_name=name, race_id=race_id)
        if not sources:
            log("warning", f"    set_candidate_roster_sources('{name}') BLOCKED: {detail}")
            return f"ERROR: no usable roster source for '{name}': {detail}."
        for source in sources:
            _record_verdict_on_source(source, args, Claim.MEMBERSHIP)
        candidate["roster_sources"] = sources
        log("info", f"    Set {len(sources)} roster source(s) for {name}")
        return f"Set {len(sources)} roster source(s) for '{name}'."

    def set_race_identity(args: Dict[str, Any]) -> str:
        contest_stage = str(args.get("contest_stage") or "unknown").strip().lower()
        if contest_stage not in CONTEST_STAGES:
            return f"ERROR: contest_stage must be one of: {', '.join(sorted(CONTEST_STAGES))}."
        identity: Dict[str, Any] = {"contest_stage": contest_stage}
        for key in (
            "office",
            "state",
            "district",
            "election_date",
            "primary_status",
            "official_roster_source_url",
            "known_incumbent",
        ):
            value = args.get(key)
            # Models sometimes send the string "null" for a field that doesn't apply.
            if value in (None, "") or (isinstance(value, str) and value.strip().lower() in ("null", "none", "n/a")):
                continue
            identity[key] = value
        # Optional and non-blocking: some contests have no party primary (Louisiana), and a run may not find the date.
        primary_date = args.get("primary_date")
        if primary_date not in (None, ""):
            try:
                identity["primary_date"] = datetime.fromisoformat(str(primary_date).strip()).date().isoformat()
            except ValueError:
                log(
                    "warning",
                    f"    Ignoring unparseable primary_date {str(primary_date)!r}; expected YYYY-MM-DD",
                )
        if isinstance(args.get("known_ineligible_or_not_running"), list):
            identity["known_ineligible_or_not_running"] = [
                str(item) for item in args["known_ineligible_or_not_running"] if str(item).strip()
            ]
        race_json["contest_stage"] = contest_stage
        if identity.get("office") and not race_json.get("office"):
            race_json["office"] = identity["office"]
        if identity.get("state") and not race_json.get("state"):
            race_json["state"] = identity["state"]
        if identity.get("district") and not race_json.get("district"):
            race_json["district"] = identity["district"]
        if identity.get("election_date") and not race_json.get("election_date"):
            race_json["election_date"] = identity["election_date"]
        pipeline_state = race_json.setdefault("pipeline_state", {})
        pipeline_state["race_identity"] = identity
        log("info", f"    Locked race identity ({contest_stage})")
        return "Recorded race identity brief."

    def finalize_roster(args: Dict[str, Any]) -> str:
        race_id = _race_id(race_json)
        identity = (race_json.get("pipeline_state") or {}).get("race_identity")
        if not isinstance(identity, dict) or not identity.get("office") or not identity.get("contest_stage"):
            return f"{_FINALIZE_BLOCKED}Lock the exact office and contest stage with set_race_identity."

        # A missing stage inherits the stored one instead of blocking: repeated blocked edits escalate to a frontier
        # model.
        submitted_stage = args.get("contest_stage")
        if submitted_stage is not None:
            submitted_stage = str(submitted_stage).strip().lower()
            if submitted_stage not in CONTEST_STAGES:
                return f"{_FINALIZE_BLOCKED}contest_stage must be one of: {', '.join(sorted(CONTEST_STAGES))}."

        completeness = []
        rejections = []
        for source in _submitted_completeness_sources(args, race_id, stored_sources):
            rejection = _roster_completeness_source_rejection_reason(source, race_id=race_id, identity=identity)
            if rejection:
                rejections.append(rejection)
            else:
                completeness.append(source)
        if not completeness:
            return _completeness_error(args, rejections)
        _, problem = _roster_to_finalize(race_json, args, completeness)
        if problem:
            return _FINALIZE_BLOCKED + problem

        # The roster is the subject: the model, not a string match, equates "Andrew Harris" with "Andy Harris".
        names = ", ".join(str(name).strip() for name in args.get("source_candidate_names") or [] if str(name).strip())
        require_verdicts(args, Claim.COMPLETENESS, names, completeness)
        supported = []
        for source in completeness:
            if _adjudicator_supports(args, Claim.COMPLETENESS, source.get("url")):
                _record_verdict_on_source(source, args, Claim.COMPLETENESS)
                supported.append(source)
            else:
                rejections.append(_adjudicator_reason(args, Claim.COMPLETENESS, source.get("url")))
        if not supported:
            return _completeness_error(args, rejections)
        roster, problem = _roster_to_finalize(race_json, args, supported)
        if problem:
            return _FINALIZE_BLOCKED + problem

        if args.get("candidates") is not None:
            race_json["candidates"] = roster
        if submitted_stage:
            identity["contest_stage"] = submitted_stage
            race_json["contest_stage"] = submitted_stage
        else:
            log(
                "warning",
                "    finalize_roster declared no contest_stage; inheriting "
                f"{str(identity.get('contest_stage'))!r} from the locked identity",
            )

        summary = str(args.get("summary") or "").strip()
        race_json["pipeline_state"]["roster_research"] = {
            "finalized_at": datetime.now(timezone.utc).isoformat(),
            "contest_stage": str(identity["contest_stage"]),
            "summary": summary,
            "active_candidate_count": len(roster),
            "candidate_names": [str(candidate["name"]).strip() for candidate in roster],
            "completeness_sources": supported,
        }
        log("info", f"    Finalized roster with {len(roster)} active candidate(s): {summary}")
        return f"Roster finalized with {len(roster)} evidence-backed active candidate(s)."

    return {
        "add_candidate": add_candidate,
        "remove_candidate": remove_candidate,
        "rename_candidate": rename_candidate,
        "set_candidate_roster_sources": set_candidate_roster_sources,
        "set_race_identity": set_race_identity,
        "finalize_roster": finalize_roster,
    }
