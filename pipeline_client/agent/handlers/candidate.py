"""Tools that edit one existing candidate: fields, summary, stances, finance and voting records, background."""

from __future__ import annotations

from difflib import get_close_matches
from typing import Any, Callable, Dict

from shared.text_quality import clean_pipeline_language, normalize_no_position_stance

from ..evidence import merge_source_lists
from ..images import _is_valid_image_url
from ..prompts import CANONICAL_ISSUES
from ..stance import is_missing_stance_text, is_no_position_stance
from .common import Handler, with_candidate
from .sources import _flag_unobserved_citations, _normalize_source

CAREER_YEAR_ERROR = "ERROR: career start_year/end_year must be integers or omitted."

EDUCATION_YEAR_ERROR = "ERROR: education year must be an integer or omitted."
_ALLOWED_CANDIDATE_FIELDS = {"party", "incumbent", "website", "image_url"}


def _optional_year(value: Any) -> int | None:
    """Normalize a tool-supplied year, treating 0 as unknown because models send it for "absent".

    Raises ``ValueError`` for values that are not year-like at all.
    """
    if value in (None, "", 0):
        return None
    try:
        year = int(value)
    except (TypeError, ValueError):
        raise ValueError("year must be an integer or omitted") from None
    return None if year == 0 else year


def _optional_text(value: Any) -> str | None:
    """Normalize an optional free-text tool field, treating "" as absent."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def make_candidate_handlers(race_json: Dict[str, Any], log: Callable) -> Dict[str, Handler]:
    _with_candidate = with_candidate(race_json)

    @_with_candidate
    def set_candidate_field(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        field, value = args["field"], args["value"]
        if field not in _ALLOWED_CANDIDATE_FIELDS:
            return f"Field '{field}' not allowed. Allowed: {', '.join(sorted(_ALLOWED_CANDIDATE_FIELDS))}."
        # A blank string is not a valid URL and fails RaceJSON validation. Clearing a field means null.
        if isinstance(value, str) and not value.strip():
            value = None
        if field == "image_url" and value is not None and not _is_valid_image_url(value):
            log("warning", f"    Rejected non-image URL for {name}: {value!r}")
            return f"ERROR: {value!r} is not a direct image URL. " "Use a URL for an image file or set image_url to null."
        c[field] = value
        log("info", f"    {name}.{field} = {value!r}")
        return f"Set {name}.{field} = {value!r}."

    @_with_candidate
    def set_candidate_summary(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        c["summary"] = args["summary"]
        if args.get("sources"):
            new_sources = [
                src for src in (_normalize_source(source, default_type="website") for source in args["sources"]) if src
            ]
            c["summary_sources"] = merge_source_lists(new_sources, c.get("summary_sources"))
        log("info", f"    Updated summary for {name}")
        return f"Updated summary for '{name}'."

    @_with_candidate
    def set_issue_stance(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        issue = args["issue"]
        if issue not in CANONICAL_ISSUES:
            close = get_close_matches(issue, CANONICAL_ISSUES, n=1, cutoff=0.4)
            hint = f" Did you mean: {close[0]!r}?" if close else f" Valid issues: {', '.join(CANONICAL_ISSUES)}."
            return f"ERROR: '{issue}' is not a canonical issue.{hint}"
        stance_text = str(args["stance"] or "")
        # "No specific public position was identified on ..." is the marker in
        # other words; store the exact marker so the frontend recognizes it.
        stance_text = normalize_no_position_stance(clean_pipeline_language(stance_text))
        if is_missing_stance_text(stance_text) and not is_no_position_stance(stance_text):
            log("warning", f"    set_issue_stance({name!r}, {issue!r}) BLOCKED: placeholder stance {stance_text!r}")
            return (
                f"ERROR: {stance_text!r} looks like a placeholder, not a real position. "
                "If no position was found after a good-faith search, use exactly "
                "'No public position found' with confidence 'low'."
            )
        existing_stance = c.get("issues", {}).get(issue)
        existing_sources = existing_stance.get("sources") if isinstance(existing_stance, dict) else []
        new_sources = [
            src for src in (_normalize_source(source, default_type="website") for source in args.get("sources") or []) if src
        ]
        _flag_unobserved_citations(args, c, name, issue, new_sources)
        merged_sources = merge_source_lists(new_sources, existing_sources)
        is_documented_absence = is_no_position_stance(stance_text)
        if not merged_sources and not is_documented_absence:
            return (
                f"ERROR: A substantive {issue} stance requires at least one supporting source. "
                "Provide sources, or record a documented absence with "
                "'No public position found'."
            )
        # Models append their search narrative to the marker; store it exactly so the catalog stays machine-readable.
        stored_stance = "No public position found" if is_documented_absence else stance_text
        stored_confidence = "low" if is_documented_absence else args["confidence"]
        stance_data: Dict[str, Any] = {
            "stance": stored_stance,
            "confidence": stored_confidence,
            "sources": merged_sources,
        }
        # Later passes rewrite stances but must not erase the audit that documents an absence.
        existing_audit = existing_stance.get("research_audit") if isinstance(existing_stance, dict) else None
        if isinstance(existing_audit, dict):
            stance_data["research_audit"] = dict(existing_audit)
        c.setdefault("issues", {})[issue] = stance_data
        log("info", f"    {name} / {issue} [{stored_confidence}]")
        return f"Set {name}'s {issue} stance (confidence: {stored_confidence})."

    @_with_candidate
    def add_career_entry(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        try:
            start_year = _optional_year(args.get("start_year"))
            end_year = _optional_year(args.get("end_year"))
        except ValueError:
            return CAREER_YEAR_ERROR
        entry = {
            "title": args["title"],
            "organization": args["organization"],
            "start_year": start_year,
            "end_year": end_year,
            "description": args.get("description", ""),
        }
        # Dedup: same org + overlapping years -> skip
        org_lower = args["organization"].lower()
        start = start_year
        for existing in c.get("career_history", []):
            same_org = (
                org_lower in existing.get("organization", "").lower() or existing.get("organization", "").lower() in org_lower
            )
            same_start = existing.get("start_year") == start
            if same_org and same_start:
                return f"Career entry for '{args['organization']}' ({start}) already exists for '{name}' — skipping duplicate."
        c.setdefault("career_history", []).append(entry)
        log("info", f"    Added career entry for {name}: {args['title']} at {args['organization']}")
        return f"Added career entry for '{name}': {args['title']} at {args['organization']}."

    @_with_candidate
    def add_education_entry(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        try:
            year = _optional_year(args.get("year"))
        except ValueError:
            return EDUCATION_YEAR_ERROR
        entry = {
            "institution": args["institution"],
            "degree": args["degree"],
            "field": _optional_text(args.get("field")),
            "year": year,
        }
        # Dedup: same institution + degree -> skip
        inst_lower = args["institution"].lower()
        deg_lower = args["degree"].lower()
        for existing in c.get("education", []):
            if inst_lower in existing.get("institution", "").lower() and deg_lower in existing.get("degree", "").lower():
                return f"Education entry for '{args['institution']}' ({args['degree']}) already exists for '{name}' — skipping duplicate."
        c.setdefault("education", []).append(entry)
        log("info", f"    Added education for {name}: {args['degree']} from {args['institution']}")
        return f"Added education for '{name}': {args['degree']} from {args['institution']}."

    @_with_candidate
    def set_social_media(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        platform = args["platform"].lower()
        c.setdefault("social_media", {})[platform] = args["url"]
        log("info", f"    {name}.social_media.{platform} = {args['url']}")
        return f"Set {name}'s {platform} to {args['url']}."

    @_with_candidate
    def remove_career_entry(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        org = args["organization"].lower()
        before = len(c.get("career_history", []))
        c["career_history"] = [e for e in c.get("career_history", []) if org not in e.get("organization", "").lower()]
        removed = before - len(c["career_history"])
        log("info", f"    🗑️ Removed {removed} career entry/entries matching '{args['organization']}' for {name}")
        return f"Removed {removed} career entry/entries matching '{args['organization']}' for '{name}'."

    def _history_handlers(
        list_key: str, label: str, match_key: str, fields: Dict[str, Callable[[Any], Any]], year_error: str
    ) -> tuple[Callable, Callable]:
        """Build the update and clear tools for career_history or education."""

        @_with_candidate
        def update(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
            match = args[match_key]
            matched = [entry for entry in c.get(list_key, []) if match.lower() in entry.get(match_key, "").lower()]
            if not matched:
                return f"No {label} entry matching '{match}' found for '{name}'."
            try:
                changes = {field: normalize(args[field]) for field, normalize in fields.items() if field in args}
            except ValueError:
                return year_error
            for entry in matched:
                entry.update(changes)
            log("info", f"    ✏️ Updated {label} entry '{match}' for {name}: {changes}")
            return f"Updated {len(matched)} {label} entry/entries for '{name}' matching '{match}'."

        @_with_candidate
        def clear(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
            c[list_key] = []
            log("info", f"    🗑️ Cleared {list_key} for {name}")
            return f"Cleared {list_key} for '{name}'. Use add_{label}_entry to add correct entries."

        return update, clear

    update_career_entry, clear_career_history = _history_handlers(
        "career_history",
        "career",
        "organization",
        {"title": lambda v: v, "start_year": _optional_year, "end_year": _optional_year, "description": lambda v: v},
        CAREER_YEAR_ERROR,
    )

    update_education_entry, clear_education = _history_handlers(
        "education",
        "education",
        "institution",
        {"degree": _optional_text, "field": _optional_text, "year": _optional_year},
        EDUCATION_YEAR_ERROR,
    )

    def _record_setter(kind: str) -> Callable[[Dict[str, Any]], str]:
        """Build the donor or voting summary setter."""

        @_with_candidate
        def set_summary(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
            c[f"{kind}_summary"] = args["summary"]
            if args.get("source_url"):
                c[f"{kind}_source_url"] = args["source_url"]
            if isinstance(args.get("sources"), list):
                new_sources = [src for src in (_normalize_source(s) for s in args["sources"]) if src]
                c[f"{kind}_sources"] = merge_source_lists(new_sources, c.get(f"{kind}_sources"))
            log("info", f"    Updated {kind} summary for {name}")
            return f"Updated {kind} summary for '{name}'."

        return set_summary

    set_donor_summary = _record_setter("donor")

    set_voting_summary = _record_setter("voting")

    @_with_candidate
    def add_candidate_link(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        url = args["url"]
        existing_urls = {lnk.get("url") for lnk in c.get("links", []) if isinstance(lnk, dict)}
        if url in existing_urls:
            return f"Link already exists for '{name}': {url}"
        c.setdefault("links", []).append(
            {
                "url": url,
                "title": args["title"],
                "type": args.get("type", "other"),
            }
        )
        log("info", f"    🔗 Added link for {name}: {url[:60]}")
        return f"Added {args.get('type', 'other')} link for '{name}'."

    @_with_candidate
    def remove_candidate_source_url(c: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
        url = str(args["url"]).strip()
        if not url:
            return "ERROR: url is required."

        # Check before changing any list: a substantive stance must keep at least one source.
        issues = c.get("issues")
        if isinstance(issues, dict):
            for issue_name, issue_data in issues.items():
                if not isinstance(issue_data, dict):
                    continue
                sources = issue_data.get("sources")
                if not isinstance(sources, list):
                    continue
                removes_url = any(isinstance(source, dict) and source.get("url") == url for source in sources)
                kept = [source for source in sources if not (isinstance(source, dict) and source.get("url") == url)]
                stance = str(issue_data.get("stance") or "").strip()
                if removes_url and not kept and stance and not is_missing_stance_text(stance):
                    log(
                        "warning",
                        f"    remove_candidate_source_url({name!r}) BLOCKED: {url[:80]} is the last source for "
                        f"substantive issue {issue_name!r}",
                    )
                    return (
                        f"ERROR: Cannot remove {url!r}; it is the last supporting source for "
                        f"{name}'s substantive {issue_name} stance. Add a replacement source first, "
                        "or rewrite the stance as 'No public position found'."
                    )

        removed = 0

        def _remove_from_source_list(key: str) -> None:
            nonlocal removed
            items = c.get(key)
            if not isinstance(items, list):
                return
            kept = [item for item in items if not (isinstance(item, dict) and item.get("url") == url)]
            removed += len(items) - len(kept)
            c[key] = kept

        for list_key in ("summary_sources", "donor_sources", "voting_sources", "links"):
            _remove_from_source_list(list_key)

        for scalar_key in ("donor_source_url", "voting_source_url"):
            if c.get(scalar_key) == url:
                c[scalar_key] = None
                removed += 1

        if isinstance(issues, dict):
            for issue_data in issues.values():
                if not isinstance(issue_data, dict):
                    continue
                sources = issue_data.get("sources")
                if not isinstance(sources, list):
                    continue
                kept = [source for source in sources if not (isinstance(source, dict) and source.get("url") == url)]
                removed += len(sources) - len(kept)
                issue_data["sources"] = kept

        pipeline_state = race_json.setdefault("pipeline_state", {})
        removals = pipeline_state.setdefault("removed_source_urls", [])
        tombstone = {"candidate_name": name, "url": url}
        if not any(
            isinstance(item, dict)
            and str(item.get("candidate_name") or "").strip().casefold() == name.strip().casefold()
            and str(item.get("url") or "").strip() == url
            for item in removals
        ):
            removals.append(tombstone)

        log("info", f"    Removed {removed} occurrence(s) of source URL for {name}: {url[:80]}")
        return f"Removed {removed} occurrence(s) of {url!r} from '{name}'."

    return {
        "set_candidate_field": set_candidate_field,
        "set_candidate_summary": set_candidate_summary,
        "set_issue_stance": set_issue_stance,
        "set_donor_summary": set_donor_summary,
        "set_voting_summary": set_voting_summary,
        "add_candidate_link": add_candidate_link,
        "remove_candidate_source_url": remove_candidate_source_url,
        "add_career_entry": add_career_entry,
        "remove_career_entry": remove_career_entry,
        "update_career_entry": update_career_entry,
        "add_education_entry": add_education_entry,
        "update_education_entry": update_education_entry,
        "set_social_media": set_social_media,
        "clear_career_history": clear_career_history,
        "clear_education": clear_education,
    }
