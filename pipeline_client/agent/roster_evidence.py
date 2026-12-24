"""Checks on the evidence behind roster edits: normalization, provenance, structure, and the adjudicator's verdicts.

``roster_contract`` defines the rules, this module applies them to one source at a time, and ``handlers.roster`` decides
what an edit needs. Structural checks are free; a verdict is paid for, so it comes last.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict
from urllib.parse import unquote, urlparse

from shared.name_variants import canonical_given_name, text_names_given_name

from .evidence import url_key
from .roster import NAME_SUFFIXES
from .roster_adjudicator import Claim, VerdictsNeeded
from .roster_contract import (
    COMPLETENESS_SOURCE_CLASSES,
    COMPLETENESS_TIERS,
    CYCLE_LOOKBACK_YEARS,
    QUALIFYING_SOURCE_CLASSES,
    ROSTER_LISTING_SOURCE_CLASSES,
    classify_source_class,
    lacks_tier3_corroboration,
    tier_rejection_reason,
)
from .utils import iso_timestamp_or_now


def _roster_source_text(source: Dict[str, Any]) -> str:
    return unquote(" ".join(str(source.get(key) or "") for key in ("title", "evidence", "url"))).casefold()


def _source_states_field_size(source: Dict[str, Any]) -> bool:
    """Return whether exact-contest evidence explicitly reports a candidate count."""
    text = _roster_source_text(source)
    return bool(
        re.search(r"\b\d{1,3}\s+(?:qualified\s+)?candidates?\b", text) or re.search(r"\bcandidates?\s*[:=-]\s*\d{1,3}\b", text)
    )


_ONES_ORDINALS = (
    "",
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
    "eleventh",
    "twelfth",
    "thirteenth",
    "fourteenth",
    "fifteenth",
    "sixteenth",
    "seventeenth",
    "eighteenth",
    "nineteenth",
)


_TENS_ORDINALS = {20: "twentieth", 30: "thirtieth", 40: "fortieth", 50: "fiftieth"}


_TENS_CARDINALS = {20: "twenty", 30: "thirty", 40: "forty", 50: "fifty"}


def _ordinal_word(number: int) -> str:
    """Spell a district number: Massachusetts titles its sections "Second District", not "2nd" or "District 2"."""
    if number < len(_ONES_ORDINALS):
        return _ONES_ORDINALS[number]
    tens, ones = divmod(number, 10)
    base = tens * 10
    if base not in _TENS_CARDINALS:
        return ""
    if ones == 0:
        return _TENS_ORDINALS[base]
    return f"{_TENS_CARDINALS[base]}-{_ONES_ORDINALS[ones]}"


def _source_supports_exact_contest(source: Dict[str, Any], *, race_id: str) -> bool:
    """Reject same-number state-legislative evidence for federal House races."""
    match = re.fullmatch(r"[a-z]{2}-house-(\d{1,2})-(?:19|20)\d{2}", race_id)
    if not match:
        return True
    district = str(int(match.group(1)))
    ordinal = _ordinal_word(int(match.group(1)))
    text = _roster_source_text(source)
    # "CD5" names the office and the district at once: headlines say "Arizona CD5" without "Congress".
    cd_shorthand = bool(re.search(rf"\bcd\s*[-#]?\s*0*{re.escape(district)}\b", text))
    federal_house = bool(
        cd_shorthand
        or re.search(r"\b(?:u\.?s\.?|united states)\s+(?:house|representative)", text)
        or re.search(r"\bcongress(?:ional)?\b", text)
    )
    exact_district = bool(
        cd_shorthand
        or re.search(rf"\b0*{re.escape(district)}(?:st|nd|rd|th)?\s+(?:congressional\s+)?district\b", text)
        or re.search(rf"\b(?:congressional\s+)?district\s*(?:no\.?\s*)?#?0*{re.escape(district)}\b", text)
        # Statewide certification documents commonly title the table
        # "Congressional Districts" and label each row only "District 2".
        or re.search(
            rf"\bcongressional\s+districts\b.{{0,240}}\bdistrict\s*(?:no\.?\s*)?#?0*{re.escape(district)}\b",
            text,
        )
        # Spelled-out ordinals, e.g. Massachusetts' "Second District".
        or bool(ordinal and re.search(rf"\b{re.escape(ordinal)}\s+(?:congressional\s+)?district\b", text))
    )
    return federal_house and exact_district


def _published_year(value: Any) -> int | None:
    """Return the publication year from any date shape a source prints: "2026", "2026-08", an ISO timestamp."""
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).year
    except ValueError:
        pass
    # "2026", "2026-08", "08/02/2026", "August 2, 2026" all carry the year plainly.
    match = re.search(r"(?:19|20)\d{2}", text)
    return int(match.group()) if match else None


def _source_is_current_cycle(source: Dict[str, Any], *, race_id: str, text: str) -> bool:
    """Check a source belongs to this race's cycle, by publish date or explicit year."""
    year_match = re.search(r"(?:19|20)\d{2}", race_id)
    if not year_match:
        return True
    valid_years = {int(year_match.group()) - 1, int(year_match.group())}
    published_year = _published_year(source.get("published_at"))
    if published_year is not None:
        return published_year in valid_years
    return any(str(year) in text for year in valid_years)


def _source_names_candidate(text: str, candidate_name: str) -> bool:
    """True when every word of the candidate's name appears in the source text.

    A cheap prefilter: two different people can satisfy it. The adjudicator confirms who the source is about.
    """
    name_words = re.findall(r"[a-z0-9]+", candidate_name.casefold())
    return bool(name_words) and all(word in text for word in name_words)


def _verdict_for(args: Dict[str, Any], claim: str, url: Any = "") -> Dict[str, Any] | None:
    """Look up the verdict the agent loop injected under ``_adjudications`` for one claim about one source.

    A missing verdict is not an approval: callers must treat absence as a block.
    """
    adjudications = args.get("_adjudications")
    if not isinstance(adjudications, dict):
        return None
    by_url = adjudications.get(claim)
    if not isinstance(by_url, dict):
        return None
    verdict = by_url.get(str(url or "").strip())
    return verdict if isinstance(verdict, dict) else None


def require_verdicts(args: Dict[str, Any], claim: str, subject: str, sources: list[Dict[str, Any]]) -> None:
    """Inside the agent loop, stop the call until the adjudicator has judged *claim* on *sources*.

    The loop then repeats the call with verdicts. Any other caller has none, so the edit is blocked.
    """
    if args.get("_can_adjudicate") is True and "_adjudications" not in args:
        raise VerdictsNeeded(claim, subject, sources)


def _adjudicator_supports(args: Dict[str, Any], claim: str, url: Any = "") -> bool:
    """True only on an explicit supporting verdict. Absence and failure both block."""
    verdict = _verdict_for(args, claim, url)
    return bool(verdict and verdict.get("supports") is True)


def _adjudicator_reason(args: Dict[str, Any], claim: str, url: Any = "") -> str:
    """The adjudicator's own words; a generic rejection sends the model hunting for more sources."""
    verdict = _verdict_for(args, claim, url)
    if not verdict:
        return "no adjudication was recorded for this source"
    return str(verdict.get("reason") or "no reason given")


def _record_verdict_on_source(source: Dict[str, Any], args: Dict[str, Any], claim: str) -> None:
    """Persist the verdict onto the stored source, so a draft carries why each source was accepted."""
    verdict = _verdict_for(args, claim, source.get("url"))
    if verdict:
        source["adjudication"] = dict(verdict)


def _canonical_roster_name(name: str) -> str:
    """Normalize harmless middle initials, suffixes, and nicknames for roster-set comparison."""
    # Official lists add nicknames the roster omits (`Michael "Dr. Mike" Katz`). Apostrophes stay: O'Donnell.
    without_nickname = re.sub(r"\"[^\"]*\"|“[^”]*”|\([^)]*\)", " ", str(name))
    tokens = [
        token
        for token in re.findall(r"[a-z0-9]+", without_nickname.casefold())
        if len(token) > 1 and token not in NAME_SUFFIXES
    ]
    # "Tim Long" on the state list and "Timothy Long" in the roster are one candidate.
    if len(tokens) > 1:
        tokens[0] = canonical_given_name(tokens[0])
    return " ".join(tokens)


def _text_names_candidate(candidate_name: str, text: str) -> bool:
    """Whether lower-case *text* carries every word of *candidate_name*.

    The given name may appear as a common variant ("Tim" for "Timothy"); every
    other word, the surname included, must appear as written.
    """
    words = re.findall(r"[a-z0-9]+", candidate_name.casefold())
    if not words:
        return False
    first, rest = words[0], words[1:]
    first_ok = first in text or (bool(rest) and text_names_given_name(first, text))
    return first_ok and all(word in text for word in rest)


def _source_proves_different_contest(source: Dict[str, Any], *, candidate_name: str) -> bool:
    """Check that a wrong-contest removal cites a real source naming the candidate.

    Structural only: whether the page describes a *different* office is the adjudicator's judgment.
    """
    if source.get("type") not in QUALIFYING_SOURCE_CLASSES:
        return False
    parsed_url = urlparse(str(source.get("url") or ""))
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return False
    text = _roster_source_text(source)
    return _source_names_candidate(text, candidate_name)


def _source_omits_candidate_from_roster(
    source: Dict[str, Any],
    *,
    candidate_name: str,
    race_id: str,
    other_roster_names: list[str],
) -> bool:
    """Return true when a roster listing for THIS race enumerates the field and omits the candidate.

    The listing must name at least two other candidates on the profile, which rules out a blocked, empty or truncated
    page.
    """
    if source.get("type") not in ROSTER_LISTING_SOURCE_CLASSES:
        return False
    parsed_url = urlparse(str(source.get("url") or ""))
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return False
    if source.get("race_id") != race_id or not source.get("evidence"):
        return False
    if not _source_supports_exact_contest(source, race_id=race_id):
        return False

    text = _roster_source_text(source)
    if not _source_is_current_cycle(source, race_id=race_id, text=text):
        return False

    # A source that names the target is evidence of membership unless it explicitly says the target is omitted.
    if _source_names_candidate(text, candidate_name) and not re.search(
        r"\b(?:without|omit(?:s|ted)?|absent|not\s+(?:listed|included|named)|"
        r"does\s+not\s+(?:list|include|name)|withdr(?:ew|awn)|disqualified)\b",
        text,
    ):
        return False

    corroborating = 0
    for other in other_roster_names:
        other_words = [word for word in re.findall(r"[a-z0-9]+", other.casefold()) if len(word) > 2]
        if other_words and all(word in text for word in other_words):
            corroborating += 1
    return corroborating >= 2


def _normalize_roster_source(source: Any, *, race_id: str = "") -> Dict[str, Any] | None:
    """Normalize source evidence used only for candidate roster membership."""
    if not isinstance(source, dict):
        return None
    url = str(source.get("url") or "").strip() or None
    title = str(source.get("title") or "").strip() or None
    evidence = (
        str(
            source.get("evidence")
            or source.get("evidence_text")
            or source.get("text")
            or source.get("context")
            or source.get("snippet")
            or ""
        ).strip()
        or None
    )
    host = urlparse(url or "").netloc.casefold()
    source_type = classify_source_class(source.get("type"), title=title, url=url, host=host)
    if not any((url, title, evidence)):
        return None
    normalized: Dict[str, Any] = {
        "url": url,
        "type": source_type,
        "title": title,
        "evidence": evidence,
        "last_accessed": iso_timestamp_or_now(source.get("last_accessed"), source.get("retrieved")),
    }
    for key in ("published_at", "race_id", "evidence_tier", "retrieval_status"):
        if source.get(key) is not None:
            normalized[key] = source[key]
    if source.get("date") is not None and "published_at" not in normalized:
        normalized["published_at"] = source["date"]
    normalized.setdefault("race_id", race_id)
    if evidence and "evidence_tier" not in normalized:
        normalized["evidence_tier"] = 3
        normalized["retrieval_status"] = "snippet"
    return {key: value for key, value in normalized.items() if value is not None}


def _apply_roster_research_provenance(
    source: Dict[str, Any],
    research_trace: Any,
    *,
    require_fetch: bool = False,
    infer_fetched_news: bool = False,
) -> Dict[str, Any] | None:
    """Grade evidence from URLs the current agent loop actually observed.

    Model-provided ``retrieved`` and tier fields are claims, not provenance. Production loops always inject the trace;
    direct callers without one keep the source as given.
    """
    if not isinstance(research_trace, dict):
        return source

    url = url_key(source.get("url"))
    researched = {url_key(item) for item in research_trace.get("researched_urls") or []}
    fetched = {url_key(item) for item in research_trace.get("fetched_urls") or []}
    if url in fetched:
        # Models omit the type label on news they fetched. Fetched pages only; this never grants official/FEC tier.
        if infer_fetched_news and source.get("type") == "other":
            source["type"] = "news"
        source["retrieval_status"] = "content"
        source["evidence_tier"] = 1 if source.get("type") in {"official", "fec"} else 2
        return source
    if require_fetch or url not in researched:
        return None
    source["retrieval_status"] = "snippet"
    source["evidence_tier"] = 3
    return source


def _normalize_observed_roster_sources(
    sources: Any,
    *,
    race_id: str,
    research_trace: Any,
    require_fetch: bool = False,
    infer_fetched_news: bool = False,
) -> list[Dict[str, Any]]:
    normalized = [source for source in (_normalize_roster_source(item, race_id=race_id) for item in sources or []) if source]
    return [
        observed
        for source in normalized
        if (
            observed := _apply_roster_research_provenance(
                source,
                research_trace,
                require_fetch=require_fetch,
                infer_fetched_news=infer_fetched_news,
            )
        )
    ]


def _roster_source_rejection_reason(source: Dict[str, Any], *, candidate_name: str, race_id: str) -> str | None:
    """Return why one persisted source fails the roster-evidence contract, or None if it passes.

    Callers show the reason to the model verbatim, so name the one field that is wrong.
    """
    if source.get("type") not in QUALIFYING_SOURCE_CLASSES:
        return (
            f"source type {str(source.get('type'))!r} cannot carry roster evidence; "
            f"use one of: {', '.join(sorted(QUALIFYING_SOURCE_CLASSES))}"
        )
    parsed_url = urlparse(str(source.get("url") or ""))
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return "source needs an absolute http(s) url"
    if source.get("race_id") != race_id:
        return f"source race_id {str(source.get('race_id'))!r} does not match this race ({race_id!r})"
    if not source.get("title"):
        return "source needs a title"
    if not source.get("evidence"):
        return "source needs an 'evidence' (or 'text') quote naming the candidate and contest"
    evidence_text = f"{source.get('title', '')} {source.get('evidence', '')}".lower()
    if not _text_names_candidate(candidate_name, evidence_text):
        return f"evidence text does not contain the full candidate name {candidate_name!r}"
    year_match = re.search(r"(?:19|20)\d{2}", race_id)
    published_year = _published_year(source.get("published_at"))
    if year_match:
        race_year = int(year_match.group())
        valid_years = {race_year - offset for offset in range(CYCLE_LOOKBACK_YEARS + 1)}
        years_label = "/".join(str(year) for year in sorted(valid_years))
        if published_year is not None:
            if published_year not in valid_years:
                return f"published_at year {published_year} is outside the current cycle ({years_label})"
        elif not any(str(year) in evidence_text for year in valid_years):
            return f"evidence has no current-cycle date; include a {years_label} published_at or cite the year in the text"
    return tier_rejection_reason(source)


def _qualifying_candidate_addition_sources(
    sources: Any,
    *,
    candidate_name: str,
    race_id: str,
    require_corroboration: bool = True,
) -> list[Dict[str, Any]]:
    """Return structurally qualifying sources, enforcing corroboration for non-authoritative snippets.

    ``require_corroboration`` guards *adding* a candidate; evidence for one already on the roster needs no second
    domain.
    """
    normalized = [src for src in (_normalize_roster_source(source, race_id=race_id) for source in sources or []) if src]
    qualifying = [
        source
        for source in normalized
        if _roster_source_rejection_reason(source, candidate_name=candidate_name, race_id=race_id) is None
    ]
    if require_corroboration and lacks_tier3_corroboration(qualifying):
        return []
    return qualifying


def _roster_source_rejection_summary(
    sources: Any,
    *,
    candidate_name: str,
    race_id: str,
    args: Dict[str, Any] | None = None,
) -> str:
    """Summarize why each source of a blocked roster edit was rejected, by the adjudicator too when *args* is given."""
    normalized = [src for src in (_normalize_roster_source(source, race_id=race_id) for source in sources or []) if src]
    if not normalized:
        return "no usable source objects were supplied"
    reasons = []
    for index, source in enumerate(normalized, start=1):
        reason = _roster_source_rejection_reason(source, candidate_name=candidate_name, race_id=race_id)
        if reason is None and args is not None and not _adjudicator_supports(args, Claim.MEMBERSHIP, source.get("url")):
            reason = _adjudicator_reason(args, Claim.MEMBERSHIP, source.get("url"))
        if reason:
            reasons.append(f"source {index} ({source.get('url') or 'no url'}): {reason}")
    if not reasons:
        return (
            "each source is individually valid, but all of them are tier-3 snippets from a single domain; "
            "cite a second independent domain or retrieve official/FEC page content"
        )
    return "; ".join(reasons)


def _roster_completeness_source_rejection_reason(
    source: Dict[str, Any],
    *,
    race_id: str,
    identity: Dict[str, Any],
) -> str | None:
    """Return why a source cannot describe the roster as a whole, or None. Structure only.

    Whether the page presents the whole field, and whether that field matches the roster, is the adjudicator's call:
    official lists use no fixed phrase, and "Andrew Harris" is "Andy Harris".
    """
    if source.get("type") not in COMPLETENESS_SOURCE_CLASSES:
        return "completeness evidence must be an official roster/ballot, Ballotpedia race page, or retrieved news report"
    parsed_url = urlparse(str(source.get("url") or ""))
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return "source needs an absolute http(s) url"
    if source.get("race_id") != race_id:
        return f"source race_id {str(source.get('race_id'))!r} does not match this race ({race_id!r})"
    if not source.get("title") or not source.get("evidence"):
        return "source needs a title and evidence quoting the complete candidate list"
    if not _source_supports_exact_contest(source, race_id=race_id):
        return "evidence does not name this exact contest and district"
    if source.get("retrieval_status") != "content" or source.get("evidence_tier") not in COMPLETENESS_TIERS:
        return "completeness evidence must come from retrieved page content, not a search snippet"
    text = _roster_source_text(source)

    primary_status = str(identity.get("primary_status") or "")
    if "special" in primary_status.casefold():
        if "special" not in text:
            return "race identity is a special election, but the source does not identify the special contest"
        # Before the primary, primary_status holds the special-primary date; afterwards election_date is the one to
        # match.
        parsed_date = None
        contest_stage = str(identity.get("contest_stage") or "").casefold()
        date_text = primary_status if contest_stage == "pre_primary" else str(identity.get("election_date") or "")
        iso_match = re.search(r"\b((?:19|20)\d{2}-\d{2}-\d{2})\b", date_text)
        named_match = re.search(
            r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+"
            r"(\d{1,2})(?:st|nd|rd|th)?[,]?\s+((?:19|20)\d{2})\b",
            date_text,
            re.IGNORECASE,
        )
        try:
            if iso_match:
                parsed_date = datetime.fromisoformat(iso_match.group(1)).date()
            elif named_match:
                parsed_date = datetime.strptime(" ".join(named_match.groups()), "%B %d %Y").date()
            else:
                parsed_date = datetime.fromisoformat(str(identity.get("election_date") or "")).date()
        except ValueError:
            parsed_date = None
        if parsed_date:
            month = parsed_date.strftime("%B").casefold()
            numeric_dates = {
                parsed_date.isoformat(),
                f"{parsed_date.month}/{parsed_date.day}/{parsed_date.year}",
                f"{parsed_date.month:02d}/{parsed_date.day:02d}/{parsed_date.year}",
            }
            has_date = any(value in text for value in numeric_dates) or bool(
                re.search(rf"\b{month}\s+{parsed_date.day}(?:st|nd|rd|th)?[,]?\s+{parsed_date.year}\b", text)
            )
            if not has_date:
                return f"source does not identify the special-election date {parsed_date.isoformat()}"
    return None
