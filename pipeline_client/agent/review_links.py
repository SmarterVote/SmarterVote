"""Check that cited URLs still load, and remove the ones confirmed gone."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional
from urllib.parse import urlparse

import httpx

from .run_budget import RunBudget
from .utils import make_logger
from .web_tools import _get_validated

_MAX_CONCURRENT_CHECKS = 10
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
# These answer automated requests with synthetic 400/404s while the post is live in a browser.
_ACCESS_RESTRICTED_HOSTS = frozenset(
    {"facebook.com", "www.facebook.com", "m.facebook.com", "instagram.com", "www.instagram.com"}
)
# A host that does not resolve is as dead as a 404.
_PERMANENT_DNS_FAILURE_MARKERS = (
    "name or service not known",
    "nodename nor servname provided",
    "getaddrinfo failed",
    "no address associated with hostname",
    "name does not resolve",
)
_CANDIDATE_SOURCE_LISTS = ("roster_sources", "summary_sources", "donor_sources", "voting_sources", "links")


class LinkFailure(NamedTuple):
    reason: str
    #: The URL is gone, not merely unreachable during this check.
    permanent: bool


def _is_access_restricted_response(url: str, status_code: int) -> bool:
    """True when a response cannot reliably establish that a link is dead."""
    if status_code in (401, 403, 429):
        return True
    return status_code in (400, 404, 410) and (urlparse(url).hostname or "").lower() in _ACCESS_RESTRICTED_HOSTS


def _is_permanent_link_failure(exc: Exception) -> bool:
    if isinstance(exc, ValueError):
        return True  # malformed or disallowed URL
    text = str(exc).casefold()
    # An invalid certificate stays unusable until the host fixes it; common on "www." variants of state election sites.
    return any(
        marker in text
        for marker in (*_PERMANENT_DNS_FAILURE_MARKERS, "certificate_verify_failed", "certificate verify failed")
    )


async def _verify_url(client: httpx.AsyncClient, url: str) -> Optional[LinkFailure]:
    """Fetch *url* through the SSRF-safe path; None when it is healthy."""
    try:
        status = (await _get_validated(client, url, headers={"User-Agent": _USER_AGENT})).status_code
    except (httpx.HTTPError, ValueError) as exc:
        return LinkFailure(f"Request failed: {exc}", _is_permanent_link_failure(exc))
    except Exception as exc:
        return LinkFailure(f"Error: {exc}", False)
    if status < 400 or _is_access_restricted_response(url, status):
        return None
    return LinkFailure(f"HTTP error {status}", status in {404, 410})


async def _check_urls(urls: List[str], run_budget: RunBudget | None) -> Dict[str, LinkFailure]:
    semaphore = asyncio.Semaphore(_MAX_CONCURRENT_CHECKS)
    timeout = run_budget.bounded_timeout(5.0, minimum_seconds=2.0, operation="review link check") if run_budget else 5.0
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:

        async def check(url: str) -> Optional[LinkFailure]:
            async with semaphore:
                return await _verify_url(client, url)

        results = await asyncio.gather(*(check(url) for url in urls))
    return {url: failure for url, failure in zip(urls, results) if failure}


def _cited_urls(race_json: Dict[str, Any]) -> Dict[str, List[str]]:
    """Each URL cited on a candidate, with the field paths that cite it.

    Checking a URL once matters: hammering one host drew mixed 200/404 bot-wall answers, and one 404 removed them all.
    """
    paths_by_url: Dict[str, List[str]] = {}

    def add(sources: Any, path: str) -> None:
        for index, source in enumerate(sources):
            url = str(source.get("url") or "").strip() if isinstance(source, dict) else ""
            if url:
                paths_by_url.setdefault(url, []).append(f"{path}[{index}].url")

    for index, candidate in enumerate(race_json.get("candidates", [])):
        prefix = f"candidates[{index}]"
        add(candidate.get("summary_sources", []), f"{prefix}.summary_sources")
        for issue, issue_data in candidate.get("issues", {}).items():
            if isinstance(issue_data, dict):
                add(issue_data.get("sources", []), f"{prefix}.issues.{issue}.sources")
        add(candidate.get("donor_sources", []), f"{prefix}.donor_sources")
        add(candidate.get("voting_sources", []), f"{prefix}.voting_sources")
    return paths_by_url


def _link_flag(path: str, url: str, failure: LinkFailure) -> Dict[str, Any]:
    """A confirmed dead link is a warning; one failed fetch proves less, so it is only information."""
    if failure.permanent:
        concern = f"Cited source URL ({url}) returned a dead link: {failure.reason}."
        suggestion = "Verify the URL, find a replacement source, and update the stance."
    else:
        concern = f"Cited source URL ({url}) was unreachable during this check: {failure.reason}."
        suggestion = "Re-check the URL; this may be a transient outage rather than a broken citation."
    return {
        "field": path,
        "concern": concern,
        "suggestion": suggestion,
        "severity": "warning" if failure.permanent else "info",
        "permanent_failure": failure.permanent,
        "url": url,
    }


def _link_review(paths_by_url: Dict[str, List[str]], failures: Dict[str, LinkFailure], log: Callable) -> Dict[str, Any]:
    flags = [_link_flag(path, url, failures[url]) for url, paths in paths_by_url.items() if url in failures for path in paths]
    confirmed = sum(flag["permanent_failure"] for flag in flags)
    unreachable = len(flags) - confirmed
    verdict = "flagged" if confirmed else "approved"
    log("info", f"  Link Validator: {verdict} ({confirmed} dead, {unreachable} unreachable)")
    return {
        "model": "automated-link-validator",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "score": None,
        "flags": flags,
        "summary": (
            f"Scanned {len(paths_by_url)} unique source links across {sum(map(len, paths_by_url.values()))} citation "
            f"occurrence(s). Found {confirmed} dead citation occurrence(s) "
            f"and {unreachable} that were unreachable without confirming they are gone."
        ),
    }


async def check_profile_links(
    race_json: Dict[str, Any],
    on_log: Optional[Callable] = None,
    run_budget: RunBudget | None = None,
    *,
    remove_dead: bool = False,
) -> Optional[Dict[str, Any]]:
    """Review every candidate citation's URL; None when there are none.

    With *remove_dead*, citations confirmed gone are deleted first and the review describes what is left.
    """
    log = make_logger(on_log)
    paths_by_url = _cited_urls(race_json)
    if not paths_by_url:
        return None
    occurrences = sum(map(len, paths_by_url.values()))
    log("info", f"  Verifying {len(paths_by_url)} unique source links ({occurrences} citation occurrences)...")
    failures = await _check_urls(list(paths_by_url), run_budget)
    dead = {url for url, failure in failures.items() if failure.permanent}
    if remove_dead and dead:
        removed = _remove_dead_candidate_sources(race_json, paths_by_url, dead)
        log("warning", f"Removed {removed} candidate source occurrence(s) confirmed dead by HTTP status.")
        paths_by_url = _cited_urls(race_json)
        if not paths_by_url:
            return None
    return _link_review(paths_by_url, failures, log)


def _without_urls(items: List[Any], urls: set[str]) -> List[Any]:
    return [item for item in items if not (isinstance(item, dict) and str(item.get("url") or "").strip() in urls)]


def _remove_dead_candidate_sources(race_json: Dict[str, Any], paths_by_url: Dict[str, List[str]], dead: set[str]) -> int:
    """Delete *dead* URLs from the candidates that cite them, leaving tombstones so they are not restored.

    The model never removed these by hand, and the unfixable flag then blocked publication indefinitely.
    """
    removed = 0
    for index, candidate in enumerate(race_json["candidates"]):
        urls = {url for url in dead if any(path.startswith(f"candidates[{index}].") for path in paths_by_url[url])}
        if not urls:
            continue
        issues = [issue for issue in (candidate.get("issues") or {}).values() if isinstance(issue, dict)]
        holders = [(candidate, key) for key in _CANDIDATE_SOURCE_LISTS] + [(issue, "sources") for issue in issues]
        for holder, key in holders:
            if isinstance(holder.get(key), list):
                kept = _without_urls(holder[key], urls)
                removed += len(holder[key]) - len(kept)
                holder[key] = kept
        for key in ("donor_source_url", "voting_source_url"):
            if str(candidate.get(key) or "").strip() in urls:
                candidate[key] = None
                removed += 1

        tombstones = race_json.setdefault("pipeline_state", {}).setdefault("removed_source_urls", [])
        name = str(candidate.get("name") or "").strip()
        for url in sorted(urls):
            tombstone = {"candidate_name": name, "url": url}
            if tombstone not in tombstones:
                tombstones.append(tombstone)
    return removed
