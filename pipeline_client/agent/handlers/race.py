"""Tools that edit or read the race as a whole."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict
from urllib.parse import urlparse

from ..ballotpedia import default_ballotpedia_race_url
from ..roster_contract import CONTEST_STAGES
from .common import Handler, active_candidates
from .sources import _normalize_observed_sources

_ALLOWED_RACE_FIELDS = {
    "description",
    "office",
    "election_date",
    "polling_note",
    "ballotpedia_url",
    "register_to_vote_url",
    "how_to_vote_url",
    "contest_stage",
}


def make_race_handlers(race_json: Dict[str, Any], log: Callable) -> Dict[str, Handler]:
    def update_race_field(args: Dict[str, Any]) -> str:
        field, value = args["field"], args["value"]
        if field not in _ALLOWED_RACE_FIELDS:
            return f"Field '{field}' not allowed. Allowed: {', '.join(sorted(_ALLOWED_RACE_FIELDS))}."
        if field == "contest_stage":
            value = str(value or "unknown").strip().lower()
            if value not in CONTEST_STAGES:
                return f"ERROR: contest_stage must be one of: {', '.join(sorted(CONTEST_STAGES))}."
        if field == "ballotpedia_url":
            default_url = default_ballotpedia_race_url(str(race_json.get("id") or ""))
            value_host = (urlparse(str(value)).hostname or "").lower()
            if (
                default_url
                and "_Congressional_District" in default_url
                and (value_host == "ballotpedia.org" or value_host.endswith(".ballotpedia.org"))
            ):
                value = default_url
        if field == "description":
            from ..review_quality import is_substantive_race_description

            if not is_substantive_race_description(value, race_json.get("title")):
                log("warning", "    Rejected low-information race description")
                return (
                    "ERROR: Race description must be a substantive 3-4 sentence overview covering the office, "
                    "candidates, political context, and key contrasts. Do not repeat the race title."
                )
        race_json[field] = value
        log("info", f"    race.{field} updated")
        return f"Updated race.{field}."

    def finalize_metadata(args: Dict[str, Any]) -> str:
        """Apply the complete metadata payload only after all entries validate."""
        candidates = active_candidates(race_json)
        proposed = args.get("candidates")
        if not isinstance(proposed, list) or not proposed:
            return "ERROR: metadata finalization requires every active candidate."
        active_names = {str(candidate["name"]).strip().casefold() for candidate in candidates}
        proposed_names = {str(item.get("name") or "").strip().casefold() for item in proposed if isinstance(item, dict)}
        if len(proposed_names) != len(proposed) or proposed_names != active_names:
            return "ERROR: metadata candidates must exactly match the complete active roster."

        description = str(args.get("description") or "").strip()
        description_sources = _normalize_observed_sources(
            args.get("description_sources"), args.get("_research_trace"), default_type="news"
        )
        if len(description) < 100 or not description_sources:
            return "ERROR: provide a substantive race description and at least one source observed during this research."

        validated: Dict[str, tuple[str, list[Dict[str, Any]]]] = {}
        for item in proposed:
            name = str(item.get("name") or "").strip()
            summary = str(item.get("summary") or "").strip()
            sources = _normalize_observed_sources(item.get("sources"), args.get("_research_trace"), default_type="website")
            if len(summary) < 80:
                return f"ERROR: summary for '{name}' is too thin; provide a factual 2-3 sentence biography."
            if not sources:
                return f"ERROR: summary for '{name}' needs a source URL observed during this research."
            validated[name.casefold()] = (summary, sources)

        # Atomic application: no mutation occurs until the entire submission passes.
        race_json["description"] = description
        for candidate in candidates:
            summary, sources = validated[str(candidate["name"]).strip().casefold()]
            candidate["summary"] = summary
            candidate["summary_sources"] = sources
        race_json.setdefault("pipeline_state", {})["metadata_research"] = {
            "finalized_at": datetime.now(timezone.utc).isoformat(),
            "active_candidate_count": len(candidates),
            "description_sources": description_sources,
            "candidate_sources": {item["name"]: validated[item["name"].strip().casefold()][1] for item in proposed},
        }
        log("info", f"    Finalized description and {len(candidates)} candidate summaries")
        return f"Metadata finalized for all {len(candidates)} active candidates."

    def read_profile(args: Dict[str, Any]) -> str:
        section = args.get("section", "full")
        if section == "full":
            return json.dumps(race_json, separators=(",", ":"), default=str)
        if section == "candidates":
            return json.dumps(race_json.get("candidates", []), separators=(",", ":"), default=str)
        if section == "candidate":
            candidate_name = str(args.get("candidate_name") or "").strip().lower()
            for candidate in race_json.get("candidates", []):
                if str(candidate.get("name") or "").strip().lower() == candidate_name:
                    return json.dumps(candidate, separators=(",", ":"), default=str)
            return f"Candidate '{args.get('candidate_name', '')}' not found."
        if section == "issues":
            compact = {}
            for c in race_json.get("candidates", []):
                issues = {}
                for k, v in c.get("issues", {}).items():
                    if isinstance(v, dict):
                        issues[k] = {
                            "stance": v.get("stance", "")[:80],
                            "confidence": v.get("confidence", "?"),
                        }
                compact[c.get("name", "?")] = issues
            return json.dumps(compact, separators=(",", ":"))
        if section == "polling":
            return json.dumps(race_json.get("polling", []), separators=(",", ":"), default=str)
        if section == "forecast":
            return json.dumps(race_json.get("forecast"), separators=(",", ":"), default=str)
        if section == "meta":
            return json.dumps(
                {
                    k: race_json.get(k)
                    for k in ("id", "title", "office", "jurisdiction", "election_date", "description")
                    if k in race_json
                },
                separators=(",", ":"),
                default=str,
            )
        return f"Unknown section '{section}'."

    return {
        "update_race_field": update_race_field,
        "finalize_metadata": finalize_metadata,
        "read_profile": read_profile,
    }
