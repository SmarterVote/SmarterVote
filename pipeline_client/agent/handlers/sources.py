"""Normalize the citations attached to stances, summaries and finance records."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict

from ..cost import record_unobserved_citation
from ..evidence import url_key
from ..source_types import normalize_source_type
from ..utils import iso_timestamp_or_now

logger = logging.getLogger("pipeline")


def _citation_key(url: Any) -> str:
    return str(url or "").strip().rstrip("/").casefold()


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>]+")


def _flag_unobserved_citations(
    args: Dict[str, Any],
    candidate: Dict[str, Any],
    candidate_name: str,
    issue: str,
    new_sources: list,
) -> None:
    """Warn (never block) when a stance cites a URL this research loop never observed.

    Such a URL was invented by the model or planted by page text; the run audit repeats the warning.
    """
    trace = args.get("_research_trace")
    if not isinstance(trace, dict) or not new_sources:
        return
    observed = {_citation_key(url) for url in (trace.get("researched_urls") or []) + (trace.get("fetched_urls") or [])}
    try:
        known = {_citation_key(url) for url in _URL_IN_TEXT_RE.findall(json.dumps(candidate, default=str))}
    except (TypeError, ValueError):
        known = set()
    unobserved = [
        str(source.get("url"))
        for source in new_sources
        if isinstance(source, dict) and source.get("url") and _citation_key(source.get("url")) not in observed | known
    ]
    if not unobserved:
        return
    logger.warning(
        "set_issue_stance(%r, %r) cites URL(s) not observed in this run: %s", candidate_name, issue, ", ".join(unobserved)
    )
    for url in unobserved:
        record_unobserved_citation(f"{candidate_name} / {issue}: {url}")


def _normalize_source(source: Any, *, default_type: str = "finance") -> Dict[str, Any] | None:
    """Normalize a lightweight tool-provided source into the shared Source shape."""
    if not isinstance(source, dict) or not source.get("url"):
        return None
    normalized = {
        "url": source["url"],
        "type": normalize_source_type(source.get("type"), url=str(source["url"]), default_type=default_type),
        "last_accessed": iso_timestamp_or_now(source.get("last_accessed")),
    }
    for key in ("title", "description", "published_at", "checksum", "is_fresh", "is_official_campaign"):
        if source.get(key) is not None:
            normalized[key] = source[key]
    return normalized


def _normalize_observed_sources(sources: Any, research_trace: Any, *, default_type: str = "website") -> list[Dict[str, Any]]:
    """Keep generic sources only when their URL was observed by this agent loop."""
    normalized = [
        source for source in (_normalize_source(item, default_type=default_type) for item in sources or []) if source
    ]
    if not isinstance(research_trace, dict):
        return normalized

    observed = {url_key(url) for key in ("researched_urls", "fetched_urls") for url in research_trace.get(key) or []}
    return [source for source in normalized if url_key(source.get("url")) in observed]
