"""Ballotpedia lookups by HTML scraping; its MediaWiki API is disabled."""

import logging
import re
from html import unescape
from typing import Any, Dict, List, Optional
from urllib.parse import quote, quote_plus

import httpx

from pipeline_client.agent.web_tools import ssrf_request_hook, text_proxy_headers, text_proxy_url
from shared.us_states import STATE_NAMES

logger = logging.getLogger("pipeline")
# Validate every request (redirect hops included) against the SSRF guard.
_SSRF_HOOKS = {"request": [ssrf_request_hook]}

_BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_UNUSABLE_MARKERS = (
    "verify that you're not a robot",
    "verify you are not a robot",
    "enable javascript",
    "captcha",
    "access denied",
)

# Containers only a real page has. Normal pages embed a hidden reCAPTCHA, so the markers above are not enough alone.
_CONTENT_MARKERS = (
    "mw-parser-output",
    "votebox",
    'class="infobox',
)

# External links worth showing the agent; the rest are trackers and social sharing.
_USEFUL_LINK_PREFIXES = (
    "house.gov",
    "senate.gov",
    "governor.",
    "fec.gov",
    "votesmart.org",
    "opensecrets.org",
    "followthemoney.org",
    "congress.gov",
    "ballotpedia.org",
    "wikipedia.org",
    "twitter.com",
    "x.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "linkedin.com",
    # campaign sites — very hard to enumerate exhaustively, so keep everything
    # that survived the other filters and looks like a campaign URL
)


def _is_useful_link(url: str) -> bool:
    """Return True for external links that are likely useful to the research agent."""
    url_lower = url.lower()
    # Always keep government / research / finance / social links
    for prefix in _USEFUL_LINK_PREFIXES:
        if prefix in url_lower:
            return True
    # Keep anything that looks like an official campaign site (contains the
    # candidate's role keyword and ends in a real TLD)
    for keyword in ("forsenate", "forgovernor", "forhouse", "forcongress", "forassembly", "campaign"):
        if keyword in url_lower:
            return True
    return False


def state_name_for_race(race_id: Optional[str]) -> Optional[str]:
    """Full state name for a race id such as ``nh-senate-2026``, or None."""
    if not race_id:
        return None
    return STATE_NAMES.get(str(race_id).split("-", 1)[0].lower())


def state_name_in_text(text: Optional[str]) -> Optional[str]:
    """The state named in a jurisdiction such as "New Hampshire's 1st Congressional District".

    Longer names are tried first so "West Virginia" is not read as "Virginia".
    """
    lowered = (text or "").casefold()
    if not lowered:
        return None
    for name in sorted(STATE_NAMES.values(), key=len, reverse=True):
        if name.casefold() in lowered:
            return name
    return None


async def lookup_candidate_image(candidate_name: str, state: Optional[str] = None) -> Optional[str]:
    """Return a Ballotpedia thumbnail URL, or None. Pass *state* whenever known, to rule out namesakes."""
    result = await lookup_candidate_data(candidate_name, state=state)
    return result.get("image_url") if result else None


async def lookup_candidate_data(candidate_name: str, state: Optional[str] = None) -> Dict[str, Any]:
    """Scrape a Ballotpedia candidate page: the direct URL, then ``Special:Search``.

    With *state*, the disambiguated page (``/Tim_Harris_(New_Hampshire)``) is tried first, and a bare-name page that
    never mentions the state is returned as ``{"found": False, "possible_namesake": True, ...}``.

    A found page has page_url, extract, external_links and image_url; a miss or an error is ``{"found": False}``.
    """
    empty: Dict[str, Any] = {"found": False}
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True, event_hooks=_SSRF_HOOKS) as client:
            url_name = candidate_name.strip().replace(" ", "_")
            state_url = (state or "").strip().replace(" ", "_")
            resp = None
            disambiguated = False
            # Step 0: Ballotpedia's own disambiguation for namesakes.
            if state_url:
                state_resp = await client.get(
                    f"https://ballotpedia.org/{url_name}_({state_url})",
                    headers={"User-Agent": _BROWSER_UA},
                )
                if state_resp.status_code == 200 and "Special:Search" not in str(state_resp.url):
                    resp = state_resp
                    url_name = f"{url_name}_({state_url})"
                    disambiguated = True

            # Step 1: try the canonical URL derived from the name
            if resp is None:
                resp = await client.get(
                    f"https://ballotpedia.org/{url_name}",
                    headers={"User-Agent": _BROWSER_UA},
                )

            # Step 2: fall back to Special:Search (redirects when there is a unique match)
            if resp.status_code != 200:
                resp = await client.get(
                    "https://ballotpedia.org/Special:Search",
                    params={"search": candidate_name},
                    headers={"User-Agent": _BROWSER_UA},
                )

            if resp.status_code != 200:
                return await _image_only_result(client, candidate_name, f"https://ballotpedia.org/{url_name}")

            page_url = str(resp.url)

            # If we ended up on the search-results page the candidate wasn't found
            if "Special:Search" in page_url:
                return await _image_only_result(client, candidate_name, f"https://ballotpedia.org/{url_name}")

            html = resp.text
            if _is_unusable_ballotpedia_html(html):
                proxy_resp = await client.get(
                    text_proxy_url(page_url),
                    headers=text_proxy_headers(),
                )
                if proxy_resp.status_code == 200 and not _is_unusable_ballotpedia_html(proxy_resp.text):
                    html = proxy_resp.text
                else:
                    return await _image_only_result(client, candidate_name, page_url)

            if state and not disambiguated and state.casefold() not in unescape(html).casefold():
                return {
                    "found": False,
                    "possible_namesake": True,
                    "page_url": page_url,
                    "note": (
                        f"Ballotpedia's page for {candidate_name} never mentions {state}; it is probably a "
                        "different person with the same name. Do not use its photo or biography."
                    ),
                }

            # --- Image: first widget-img inside the infobox -----------------
            image_url: Optional[str] = None
            # The infobox renders as: <img src="https://s3.amazonaws.com/..." class="widget-img" />
            infobox_m = re.search(r'class="infobox person".*?<img\s[^>]*src="([^"]+)"[^>]*>', html, re.DOTALL)
            if infobox_m:
                image_url = infobox_m.group(1)
            if not image_url:
                image_m = re.search(
                    r"https://s3\.amazonaws\.com/ballotpedia-api4/files/thumbs/[^\s)\"'<]+",
                    html,
                    re.IGNORECASE,
                )
                if image_m:
                    image_url = image_m.group(0)
            if not image_url:
                image_url = await _lookup_candidate_thumbnail_by_convention(client, candidate_name)

            # --- Extract: first non-trivial <p> inside mw-parser-output -----
            extract: Optional[str] = None
            parser_idx = html.find("mw-parser-output")
            if parser_idx >= 0:
                for para_m in re.finditer(r"<p>(.*?)</p>", html[parser_idx : parser_idx + 30000], re.DOTALL):
                    text = re.sub(r"<[^>]+>", "", para_m.group(1))
                    # Unescape common HTML entities
                    text = text.replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&").strip()
                    if len(text) > 30:
                        extract = text[:1200]
                        break

            # --- External links filtered to research-useful domains ---------
            seen: set = set()
            deduped_links: List[str] = []
            for lnk in re.findall(r'href="(https?://[^"]+)"', html):
                if lnk not in seen and _is_useful_link(lnk):
                    seen.add(lnk)
                    deduped_links.append(lnk)

            return {
                "found": True,
                "page_url": page_url,
                "extract": extract,
                "external_links": deduped_links,
                "image_url": image_url,
            }

    except Exception as exc:
        logger.warning("Ballotpedia lookup failed for %r: %s", candidate_name, exc)
        return empty


def _is_unusable_ballotpedia_html(html: str) -> bool:
    lowered = (html or "").lower()
    if not lowered.strip():
        return True
    if any(marker in lowered for marker in _CONTENT_MARKERS):
        return False
    return any(marker in lowered for marker in _UNUSABLE_MARKERS)


async def _image_only_result(client: httpx.AsyncClient, candidate_name: str, page_url: str) -> Dict[str, Any]:
    """Result for a candidate whose page is unreadable: the conventional thumbnail, if there is one."""
    image_url = await _lookup_candidate_thumbnail_by_convention(client, candidate_name)
    if not image_url:
        return {"found": False}
    return {"found": True, "page_url": page_url, "extract": None, "external_links": [], "image_url": image_url}


async def _lookup_candidate_thumbnail_by_convention(client: httpx.AsyncClient, candidate_name: str) -> Optional[str]:
    """Try Ballotpedia's stable thumbnail path when page HTML is blocked."""
    base_name = quote(candidate_name.strip().replace(" ", "_"), safe="_()")
    if not base_name:
        return None
    for ext in (".jpg", ".jpeg", ".png"):
        url = f"https://s3.amazonaws.com/ballotpedia-api4/files/thumbs/200/300/{base_name}{ext}"
        try:
            resp = await client.head(url, headers={"User-Agent": _BROWSER_UA})
            if resp.status_code < 400:
                return url
            if resp.status_code in (405, 501):
                get_resp = await client.get(url, headers={"User-Agent": _BROWSER_UA, "Range": "bytes=0-0"})
                if get_resp.status_code in (200, 206):
                    return url
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Race / election page lookup
# ---------------------------------------------------------------------------


def _district_label_from_parts(district_parts: List[str]) -> str:
    """Ballotpedia's name for a district: "5th", or "at-large" when the race id has no district part."""
    district_num_str = district_parts[0] if district_parts else ""
    if not district_num_str:
        return "at-large"
    try:
        n = int(district_num_str)
    except ValueError:
        return district_num_str
    suffix_map = {1: "st", 2: "nd", 3: "rd"}
    ordinal = suffix_map.get(n % 10 if n % 100 not in (11, 12, 13) else 0, "th")
    return f"{n}{ordinal}"


def _state_possessive_url(state_url: str) -> str:
    return f"{state_url}'" if state_url.endswith("s") else f"{state_url}'s"


def _split_race_id(race_id: str) -> Optional[tuple[str, List[str], str, bool]]:
    """Split a race id into (state name, office parts, year, is special), or None if it is not one.

    An at-large House id has no district part (``ak-house-2026``), so three parts are enough.
    """
    parts = race_id.lower().split("-")
    state_name = STATE_NAMES.get(parts[0])
    year_at = next((i for i, part in enumerate(parts) if i and part.isdigit() and len(part) == 4), 0)
    if not state_name or year_at < 2:
        return None
    office_parts = [part for part in parts[1:year_at] if part != "special"]
    return state_name, office_parts, parts[year_at], "special" in parts


def _house_district(office_parts: List[str]) -> Optional[str]:
    """District label for a House race, or None for any other office."""
    if "house" not in office_parts:
        return None
    return _district_label_from_parts([part for part in office_parts if part != "house"])


def _race_id_to_ballotpedia_district_url(race_id: str) -> Optional[str]:
    split = _split_race_id(race_id)
    district = _house_district(split[1]) if split else None
    if not split or not district:
        return None
    return f"https://ballotpedia.org/{_state_possessive_url(split[0].replace(' ', '_'))}_{district}_Congressional_District"


def default_ballotpedia_race_url(race_id: str) -> Optional[str]:
    """Return the best deterministic race-level Ballotpedia URL for a race id."""
    return _race_id_to_ballotpedia_district_url(race_id) or _race_id_to_ballotpedia_url(race_id)


def _race_id_to_ballotpedia_url(race_id: str) -> Optional[str]:
    """Derive a Ballotpedia election page URL from a race_id, or None for an office it does not cover."""
    split = _split_race_id(race_id)
    if not split:
        return None
    state_name, office_parts, year, special = split
    office = "_".join(office_parts)
    state_url = state_name.replace(" ", "_")
    special_infix = "_special" if special else ""
    district = _house_district(office_parts)

    if office == "senate":
        title = f"United_States_Senate{special_infix}_election_in_{state_url},_{year}"
    elif office == "governor":
        title = f"{state_url}_gubernatorial{special_infix}_election,_{year}"
    elif district:
        title = f"{_state_possessive_url(state_url)}_{district}_Congressional_District_election,_{year}"
    elif "attorney" in office or "ag" == office:
        title = f"Attorney_General_election_in_{state_url},_{year}"
    elif "secretary" in office or "sos" == office:
        title = f"Secretary_of_State_election_in_{state_url},_{year}"
    elif "treasurer" in office:
        title = f"State_Treasurer_election_in_{state_url},_{year}"
    elif "lieutenant" in office:
        title = f"Lieutenant_Governor_election_in_{state_url},_{year}"
    else:
        return None

    return f"https://ballotpedia.org/{title}"


def _race_id_to_search_query(race_id: str) -> str:
    split = _split_race_id(race_id)
    if split:
        state_name, office_parts, year, special = split
        district = _house_district(office_parts)
        if district:
            return f"{state_name} {district} Congressional District election {year}"
        if "senate" in office_parts:
            return f"United States Senate{' special' if special else ''} election in {state_name} {year}"
        if "governor" in office_parts:
            return f"{state_name} gubernatorial election {year}"
    return f"{race_id} Ballotpedia"


# Wikipedia fallback: Ballotpedia blocks data-center IPs (Cloud Run), Wikipedia does not.

# Open-primary states list dozens of declared candidates.
_WIKI_MAX_CANDIDATES = 10

_WIKI_PARTY_KEYWORDS = (
    ("republican", "Republican"),
    ("democratic", "Democratic"),
    ("democrat", "Democratic"),
    ("libertarian", "Libertarian"),
    ("green", "Green"),
    ("independent", "Independent"),
    ("constitution", "Constitution"),
)

# Section labels (anywhere in a list item's heading trail) that mean the listed
# people are NOT active candidates and must be skipped.
_WIKI_EXCLUDE_SECTIONS = (
    "endorsement",
    "withdrawn",
    "declined",
    "disqualified",
    "potential",
    "removed",
    "defeated",
    "eliminated",
    "did not",
)


def _race_id_to_wikipedia_url(race_id: str) -> Optional[str]:
    """Derive a Wikipedia election-article URL from a race_id.

    A numbered House district gets none: Wikipedia covers all of a state's districts in one article, so
    parsing it would add other districts' candidates to this roster. At-large articles use the singular "election".
    """
    split = _split_race_id(race_id)
    if not split:
        return None
    state_name, office_parts, year, is_special = split
    state_url = state_name.replace(" ", "_")
    special = "_special" if is_special else ""

    if "governor" in office_parts:
        return f"https://en.wikipedia.org/wiki/{year}_{state_url}_gubernatorial{special}_election"
    if "senate" in office_parts:
        return f"https://en.wikipedia.org/wiki/{year}_United_States_Senate{special}_election_in_{state_url}"
    if "house" in office_parts:
        if [part for part in office_parts if part != "house"]:
            return None
        return f"https://en.wikipedia.org/wiki/{year}_United_States_House_of_Representatives{special}_election_in_{state_url}"
    return None


def _parse_wikipedia_candidate_list(html: str) -> List[Dict[str, Any]]:
    """Parse declared candidates: ``<li>`` items under a party section's "Candidates" heading."""
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    trail: List[str] = []

    for lvl, htext, litext in re.findall(r"<h([1-6])[^>]*>(.*?)</h\1>|<li[^>]*>(.*?)</li>", html, re.DOTALL):
        if htext:
            heading = unescape(re.sub(r"&#\d+;", "", re.sub(r"<[^>]+>", "", htext))).strip()
            # Keep only ancestor headings. Heading levels are 1-based, so a new
            # h2 should clear the prior h2/h3/h4 trail rather than retaining it.
            trail = trail[: max(int(lvl) - 2, 0)] + [heading]
            continue

        trail_lower = " > ".join(trail).lower()
        # Only list items inside a "Candidates" subsection of a party section.
        if "candidate" not in trail_lower:
            continue
        if any(marker in trail_lower for marker in _WIKI_EXCLUDE_SECTIONS):
            continue

        # Use the NEAREST (deepest) party heading in the trail, so a leaked
        # ancestor party section can't override the candidate's actual party.
        party = None
        for heading in reversed(trail):
            heading_lower = heading.lower()
            for keyword, label in _WIKI_PARTY_KEYWORDS:
                if keyword in heading_lower:
                    party = label
                    break
            if party:
                break
        if not party:
            continue

        text = unescape(re.sub(r"&#\d+;", "", re.sub(r"<[^>]+>", "", litext)))
        text = re.sub(r"\s+", " ", text).strip()
        # Candidate entries read "Name, descriptor" — take the name, drop footnote digits.
        name = re.sub(r"\d+$", "", text.split(",")[0]).strip()
        if len(name.split()) < 2 or not re.match(r"^[A-Za-z.'\- ]+$", name):
            continue

        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            {
                "name": name,
                "party": party,
                "incumbent": "incumbent" in text.lower(),
                "_nominee": "nominee" in trail_lower,
            }
        )

    # Over the cap, keep nominees and incumbents first, then declared order.
    candidates.sort(key=lambda c: (not c["_nominee"], not c["incumbent"]))
    capped = candidates[:_WIKI_MAX_CANDIDATES]
    for c in capped:
        c.pop("_nominee", None)
    return capped


def _parse_candidate_list_from_html(html: str) -> List[Dict[str, Any]]:
    """Parse a candidate list from a Ballotpedia election page.

    Returns a list of dicts with keys: name, party, incumbent (bool).
    """
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    # Cut at the earliest "election history" heading so past cycles never enter the roster. The id may be state-scoped
    # (id="Texas_U.S._Senate_election_history").
    cut = len(html)
    for pattern in (r'id="Past_elections"', r'id="[^"]*[Ee]lection_history"'):
        m = re.search(pattern, html)
        if m:
            cut = min(cut, m.start())
    current_html = html[:cut]

    # Ballotpedia pages include many unrelated/historical tables. Only parse the
    # current election's votebox sections headed "... election" or "... convention".
    sections = list(
        re.finditer(
            r"<h4>(?P<label>[^<]*(?:election|convention)[^<]*)</h4>(?P<body>.*?)(?=<h4>|<h3>|<h2>|$)",
            current_html,
            re.DOTALL | re.IGNORECASE,
        )
    )
    # A general-election table is the current field; mixing in primary tables would bring back every losing candidate.
    general_sections = [section for section in sections if "general" in unescape(section.group("label")).casefold()]
    if general_sections:
        # Pages are newest-first, so only the first general block is current; if it is empty, fail closed.
        sections = general_sections[:1]
    for section_m in sections:
        label = unescape(section_m.group("label"))
        body = section_m.group("body")

        is_primary = "primary" in label.lower()
        # Completed primary tables mark the advancing candidate with a winner class or checkmark.
        winner_pattern = r"class=['\"][^'\"]*winner[^'\"]*['\"]|&#10004;"
        is_completed = bool(re.search(winner_pattern, body, re.IGNORECASE))

        section_party = "Unknown"
        for p_kw, p_label in [
            ("republican", "Republican"),
            ("democratic", "Democratic"),
            ("democrat", "Democratic"),
            ("libertarian", "Libertarian"),
            ("green", "Green"),
            ("independent", "Independent"),
            ("constitution", "Constitution"),
        ]:
            if p_kw in label.lower() or p_kw in body[:500].lower():
                section_party = p_label
                break

        for row_m in re.finditer(r'<tr[^>]*class="[^"]*results_row[^"]*"[^>]*>.*?</tr>', body, re.DOTALL | re.IGNORECASE):
            row_html = row_m.group(0)

            # Skip candidates who lost the primary explicitly
            if is_primary and is_completed:
                is_winner = bool(re.search(winner_pattern, row_html, re.IGNORECASE))
                if not is_winner:
                    continue

            party_m = re.search(r"\((R|D|L|I|G|C)\)", row_html)
            if party_m:
                party_map = {
                    "R": "Republican",
                    "D": "Democratic",
                    "L": "Libertarian",
                    "I": "Independent",
                    "G": "Green",
                    "C": "Constitution",
                }
                party = party_map.get(party_m.group(1), section_party)
            else:
                party = section_party

            name_m = re.search(
                r'class="votebox-results-cell--text"[^>]*>.*?<a href="https://ballotpedia\.org/([^"#?]+)"[^>]*>(.*?)</a>',
                row_html,
                re.DOTALL | re.IGNORECASE,
            )
            if not name_m:
                name_m = re.search(
                    r'class="votebox-results-cell--text"[^>]*>.*?<a href="/([^"#?]+)"[^>]*>(.*?)</a>',
                    row_html,
                    re.DOTALL | re.IGNORECASE,
                )
            if not name_m:
                continue

            page_slug = unescape(name_m.group(1))
            if any(kw in page_slug.lower() for kw in ("election", "primary", "general", "party", "district")):
                continue
            raw_name = re.sub(r"<[^>]+>", "", name_m.group(2)).strip()
            raw_name = unescape(raw_name)
            slug_name = re.sub(r"_\([^)]*\)$", "", page_slug).replace("_", " ").strip()
            if slug_name and len(slug_name.split()) >= len(raw_name.split()):
                raw_name = slug_name
            if not raw_name or len(raw_name) < 3:
                continue

            incumbent = bool(re.search(r"incumbent", row_html, re.IGNORECASE))
            key = raw_name.lower()
            if key not in seen:
                seen.add(key)
                candidates.append({"name": raw_name, "party": party, "incumbent": incumbent})

    if candidates:
        return candidates

    # Do not scan other table rows: navigation and ratings links look like biography links. Empty triggers the
    # official-source fallback.
    return []


async def lookup_election_page(race_id: str) -> Dict[str, Any]:
    """Fetch a race's election page and return its candidate roster.

    Tries the election URL, the district page, Ballotpedia search, then Wikipedia. found=True means a usable page was
    read.
    """
    empty: Dict[str, Any] = {"found": False, "candidates": [], "page_url": None, "description": None}
    generated_url = _race_id_to_ballotpedia_url(race_id)
    district_url = _race_id_to_ballotpedia_district_url(race_id)
    search_query = quote_plus(_race_id_to_search_query(race_id))
    search_url = f"https://ballotpedia.org/wiki/index.php?search={search_query}&title=Special%3ASearch"
    urls = [url for url in (generated_url, district_url, search_url) if url]

    if not urls:
        logger.debug("Could not derive Ballotpedia URL for race_id %r", race_id)
        return empty

    try:
        import asyncio as _asyncio

        async with httpx.AsyncClient(timeout=12, follow_redirects=True, event_hooks=_SSRF_HOOKS) as client:

            async def fetch_usable(page_url: str) -> tuple[Optional[str], Optional[str], Optional[int]]:
                resp = await client.get(page_url, headers={"User-Agent": _BROWSER_UA})

                if resp.status_code == 202:
                    logger.debug("Ballotpedia election page %s returned 202 — retrying after 2s", page_url)
                    await _asyncio.sleep(2)
                    resp = await client.get(page_url, headers={"User-Agent": _BROWSER_UA})

                if resp.status_code == 200 and not _is_unusable_ballotpedia_html(resp.text):
                    fetched_url = str(resp.url)
                    if "Special:Search" not in fetched_url and "title=Special%3ASearch" not in fetched_url:
                        return fetched_url, resp.text, resp.status_code

                logger.debug(
                    "Ballotpedia election page %s returned unusable status/html (%s) — trying proxy",
                    page_url,
                    resp.status_code,
                )
                proxy_resp = await client.get(
                    text_proxy_url(page_url),
                    headers=text_proxy_headers(),
                    timeout=15,
                )
                if proxy_resp.status_code == 200 and not _is_unusable_ballotpedia_html(proxy_resp.text):
                    return page_url, proxy_resp.text, resp.status_code
                return None, None, resp.status_code

            last_status: Optional[int] = None
            last_url: Optional[str] = None
            bp_empty: Optional[Dict[str, Any]] = None
            for page_url in urls:
                fetched_url, html, status = await fetch_usable(page_url)
                last_url = page_url
                last_status = status
                if html is None or fetched_url is None:
                    continue

                candidates = _parse_candidate_list_from_html(html)
                desc = None
                m = re.search(r'<div[^>]+class="mw-parser-output"[^>]*>\s*<p>(.*?)</p>', html, re.DOTALL | re.IGNORECASE)
                if m:
                    desc = re.sub(r"<[^>]+>", " ", m.group(1))
                    desc = re.sub(r"\s+", " ", unescape(desc)).strip() or None

                logger.debug("Ballotpedia election page %s: found %d candidates", fetched_url, len(candidates))
                if candidates:
                    return {
                        "found": True,
                        "page_url": fetched_url,
                        "candidates": candidates,
                        "description": desc,
                        "http_status": status,
                    }
                # Page loaded but no roster parsed — remember it, then try Wikipedia.
                bp_empty = {
                    "found": True,
                    "page_url": fetched_url,
                    "candidates": [],
                    "description": desc,
                    "http_status": status,
                }
                break

            # Ballotpedia blocked or roster-less — fall back to the Wikipedia
            # election article, which is not IP-blocked from data-center IPs.
            wiki_url = _race_id_to_wikipedia_url(race_id)
            if wiki_url:
                try:
                    wiki_resp = await client.get(wiki_url, headers={"User-Agent": _BROWSER_UA})
                    if wiki_resp.status_code == 200:
                        wiki_candidates = _parse_wikipedia_candidate_list(wiki_resp.text)
                        if wiki_candidates:
                            logger.debug("Wikipedia election page %s: found %d candidates", wiki_url, len(wiki_candidates))
                            return {
                                "found": True,
                                "page_url": wiki_url,
                                "candidates": wiki_candidates,
                                "description": None,
                                "http_status": wiki_resp.status_code,
                                "source": "wikipedia",
                            }
                except Exception as exc:  # pragma: no cover - defensive
                    logger.debug("Wikipedia election lookup failed for %r: %s", race_id, exc)

            if bp_empty is not None:
                return bp_empty
            return {**empty, "page_url": last_url, "http_status": last_status}

    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("Ballotpedia election lookup failed for %r: %s", race_id, exc)
        return empty
