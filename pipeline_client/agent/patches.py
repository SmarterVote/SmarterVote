"""Merge helper for finance research results."""

from typing import Any, Dict

from pipeline_client.agent.evidence import merge_source_lists
from shared.run_health import is_substantive_text


def _apply_finance_patch(race_json: Dict[str, Any], patch: Dict[str, Any], log: Any) -> None:
    """Merge finance/voting research results into race_json candidates in-place."""
    # Models echo names with different capitalization.
    candidates_by_name = {
        str(c.get("name")).strip().casefold(): c
        for c in race_json.get("candidates", [])
        if isinstance(c, dict) and str(c.get("name") or "").strip()
    }
    updated = 0
    for cand_name, data in patch.items():
        key = str(cand_name or "").strip().casefold()
        if not isinstance(data, dict) or key not in candidates_by_name:
            continue
        candidate = candidates_by_name[key]

        # A dict, number or "DRAFT" placeholder must not pass as populated finance data.
        for field in ("donor_summary", "voting_summary"):
            if is_substantive_text(data.get(field)):
                candidate[field] = data[field].strip()
        for field in ("donor_source_url", "voting_source_url"):
            value = data.get(field)
            if isinstance(value, str) and value.strip():
                candidate[field] = value.strip()
        if isinstance(data.get("donor_sources"), list):
            candidate["donor_sources"] = merge_source_lists(data["donor_sources"], candidate.get("donor_sources"))
        if isinstance(data.get("voting_sources"), list):
            candidate["voting_sources"] = merge_source_lists(data["voting_sources"], candidate.get("voting_sources"))

        new_links = data.get("links", [])
        if isinstance(new_links, list) and new_links:
            existing_urls = {lnk.get("url") for lnk in candidate.get("links", []) if isinstance(lnk, dict)}
            for lnk in new_links:
                if isinstance(lnk, dict) and lnk.get("url") not in existing_urls:
                    candidate.setdefault("links", []).append(lnk)
                    existing_urls.add(lnk.get("url"))

        updated += 1
    if updated == 0 and patch:
        unknown = [str(name) for name in patch if str(name or "").strip().casefold() not in candidates_by_name]
        log(
            "warning",
            f"  Finance/voting patch updated 0 candidates from {len(patch)} entries"
            + (f" (names not on roster: {', '.join(unknown[:10])})" if unknown else ""),
        )
    else:
        log("info", f"  Finance/voting patch applied — {updated} candidates updated")
