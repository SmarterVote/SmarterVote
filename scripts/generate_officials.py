"""Generate the sitting-officials data file for the public site.

    python scripts/generate_officials.py           # read the sources, write the file
    python scripts/generate_officials.py --check   # offline: validate the committed file

Covers the President, Vice President, Congress (with delegates) and the
governors of the states and territories, as of the day it runs. "Sitting" means
in office today: people elected but not yet sworn in are never included.

Sources, and what each one decides:

* unitedstates/congress-legislators (public domain): names, terms, contact data.
* House Clerk member data and the Senate contact list: membership, party, phone
  and office. They are the official rosters, so they win on contact details.
* Wikipedia's lists of current representatives, senators and governors: an
  independent check on membership, party and start of service. It is often ahead
  of the Clerk on a resignation, which is why it is consulted at all.
* The National Governors Association and Ballotpedia: governors. A governor's
  name, party and start date each need two of the three sources to agree.

Where sources disagree and no rule settles it, the script stops without writing.
Somebody then looks into it and records the answer, with its source, in the
RESOLUTIONS section below. An entry applies only while the disagreement it settles
exists, and the run says when one is no longer needed.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import re
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from shared.officials import NON_VOTING_CODES, STATE_CODES, OfficialsFile, completeness_errors  # noqa: E402
from shared.party_labels import normalize_party  # noqa: E402

WEB = REPO_ROOT / "web"
TARGET = WEB / "src" / "lib" / "officials" / "officials.json"

USER_AGENT = "Mozilla/5.0 (compatible; officials-data/1.0)"
CONCURRENCY = 8

LEGISLATORS = "https://unitedstates.github.io/congress-legislators/legislators-current.json"
HISTORICAL = "https://unitedstates.github.io/congress-legislators/legislators-historical.json"
EXECUTIVE = "https://unitedstates.github.io/congress-legislators/executive.json"
CLERK = "https://clerk.house.gov/xml/lists/MemberData.xml"
SENATE = "https://www.senate.gov/general/contact_information/senators_cfm.xml"
APPOINTED = "https://www.senate.gov/senators/AppointedSenators.htm"
WIKI = "https://en.wikipedia.org/wiki/"
WIKI_HOUSE = WIKI + "List_of_current_members_of_the_United_States_House_of_Representatives"
WIKI_SENATE = WIKI + "List_of_current_United_States_senators"
WIKI_GOVERNORS = WIKI + "List_of_current_United_States_governors"
NGA = "https://www.nga.org/governors/"
BALLOTPEDIA_GOVERNORS = "https://ballotpedia.org/Governor_(state_executive_office)"
CONGRESS_IMAGE = "https://unitedstates.github.io/images/congress/450x550/{}.jpg"
CLERK_IMAGE = "https://clerk.house.gov/images/members/{}.jpg"
#: The official portrait, public domain. Keyed by surname so a successor never inherits it.
PRESIDENT_PHOTOS = {
    "Trump": "https://upload.wikimedia.org/wikipedia/commons/thumb/1/16/"
    "Official_Presidential_Portrait_of_President_Donald_J._Trump_%282025%29.jpg/"
    "330px-Official_Presidential_Portrait_of_President_Donald_J._Trump_%282025%29.jpg",
}

# --------------------------------------------------------------------------
# RESOLUTIONS: disagreements a person looked into. Every entry names its source.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Resolution:
    source_title: str
    source_url: str
    #: Corrected start of continuous service.
    since: Optional[str] = None
    #: Corrected start of the current term (governors).
    term_start: Optional[str] = None
    elected: Optional[bool] = None
    #: The governor meant; the entry is ignored once somebody else holds the office.
    surname: str = ""


#: Seats one roster still shows as filled. Key: Bioguide ID of the person who left.
DEPARTURES: Dict[str, Resolution] = {
    # Resigned on the House floor, effective immediately, on 2026-12-21. The Clerk's
    # files and the dataset had not caught up on 2026-12-22.
    "B000825": Resolution(
        "The Colorado Sun: Rep. Lauren Boebert resigns her seat in Congress immediately",
        "https://coloradosun.com/2026/12/21/lauren-boebert-resigns-from-congress-early/",
    ),
}

#: Congress: the dataset starts mid-Congress arrivals of the 1980s at the opening of
#: that Congress, and Lisa Murkowski at her oath rather than her appointment.
CONGRESS_DATES: Dict[str, Resolution] = {
    "P000197": Resolution("House History: Nancy Pelosi", "https://history.house.gov/People/Detail/19519", "1987-06-02"),
    "H000874": Resolution("House History: Steny Hoyer", "https://history.house.gov/People/Detail/15365", "1981-05-19"),
    "P000034": Resolution("House History: Frank Pallone", "https://history.house.gov/People/Detail/19321", "1988-11-08"),
    "M001153": Resolution("U.S. Senate: Appointed Senators", APPOINTED, "2002-12-20"),
    # Wikipedia's list says January 3, 2021; the seat was undecided until February 11.
    "T000478": Resolution("Wikipedia: Claudia Tenney", WIKI + "Claudia_Tenney", "2021-02-11"),
}

GOVERNORS: Dict[str, Resolution] = {
    # Lieutenant governors who succeeded mid-term and have not been elected governor.
    "SD": Resolution("Wikipedia: Larry Rhoden", WIKI + "Larry_Rhoden", elected=False, surname="Rhoden"),
    "MP": Resolution("Wikipedia: David M. Apatang", WIKI + "David_M._Apatang", elected=False, surname="Apatang"),
    # The NGA lists only the first term, or is a day off for the second.
    "MS": Resolution(
        "Fox News: Reeves sworn in for second term",
        "https://www.foxnews.com/politics/gov-reeves-sworn-second-term-underwhelming-election-win-deep-red-mississippi",
        term_start="2024-01-09",
        surname="Reeves",
    ),
    "TN": Resolution("Wikipedia: Bill Lee", WIKI + "Bill_Lee_(Tennessee_politician)", term_start="2023-01-21", surname="Lee"),
    "KY": Resolution(
        "Louisville Public Media: Beshear's second inaugural address",
        "https://lpm.org/news/2023-12-12/gov-andy-beshear-calls-for-kentucky-to-move-forward-together-in-second-inaugural-address",
        term_start="2023-12-12",
        surname="Beshear",
    ),
}

#: Official sites the sources omit or list at a dead address, opened and confirmed by
#: hand on 2026-12-22. Keyed by Bioguide ID, or by state for a governor.
WEBSITES = {
    "T000493": "https://tedford.house.gov",
    "IN": "https://www.in.gov/gov/",
    "NJ": "https://www.nj.gov/governor/",
    "OK": "https://oklahoma.gov/governor.html",
    "VA": "https://www.governor.virginia.gov/",
}
#: Contact pages, likewise.
CONTACTS = {
    "C000127": "https://www.cantwell.senate.gov/contact/",
    "D000622": "https://www.duckworth.senate.gov/connect/email-tammy/",
    "F000484": "https://fine.house.gov/contact/",
    "S001181": "https://www.shaheen.senate.gov/contact",
}

#: Two-word surnames that Wikipedia sorts under the second word.
SURNAME_WORDS = {"GU": 2}  # Leon Guerrero, as in the NGA biography

#: Sources often differ by a few days (oath, election day or constitutional date).
#: A wider gap in the start of service has to be explained in CONGRESS_DATES.
MAX_DATE_GAP = 21
#: Consecutive terms are never further apart than this.
CONTINUOUS_GAP = 14

STATE_NAMES = dict(
    pair.split("=")
    for pair in (
        "Alabama=AL|Alaska=AK|Arizona=AZ|Arkansas=AR|California=CA|Colorado=CO|Connecticut=CT|Delaware=DE|Florida=FL|"
        "Georgia=GA|Hawaii=HI|Idaho=ID|Illinois=IL|Indiana=IN|Iowa=IA|Kansas=KS|Kentucky=KY|Louisiana=LA|Maine=ME|"
        "Maryland=MD|Massachusetts=MA|Michigan=MI|Minnesota=MN|Mississippi=MS|Missouri=MO|Montana=MT|Nebraska=NE|"
        "Nevada=NV|New Hampshire=NH|New Jersey=NJ|New Mexico=NM|New York=NY|North Carolina=NC|North Dakota=ND|Ohio=OH|"
        "Oklahoma=OK|Oregon=OR|Pennsylvania=PA|Rhode Island=RI|South Carolina=SC|South Dakota=SD|Tennessee=TN|Texas=TX|"
        "Utah=UT|Vermont=VT|Virginia=VA|Washington=WA|West Virginia=WV|Wisconsin=WI|Wyoming=WY|American Samoa=AS|"
        "District of Columbia=DC|Guam=GU|Northern Mariana Islands=MP|Puerto Rico=PR|Virgin Islands=VI|"
        "U.S. Virgin Islands=VI|United States Virgin Islands=VI"
    ).split("|")
)


class SourceProblem(Exception):
    """The sources cannot be trusted or reconciled; nothing may be written."""


@dataclass
class Report:
    """What the run settled by rule. Printed, so a reviewer sees every one."""

    notes: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    used: set = field(default_factory=set)

    def note(self, text: str) -> None:
        self.notes.append(text)

    def problem(self, text: str) -> None:
        self.problems.append(text)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

_LETTER_FOLDS = str.maketrans(
    {
        "ø": "o",
        "Ø": "O",
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ł": "l",
        "Ł": "L",
        "ß": "ss",
        "þ": "th",
        "Þ": "TH",
        "ı": "i",
    }
)
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.translate(_LETTER_FOLDS))
    return "".join(ch for ch in decomposed if not unicodedata.category(ch).startswith("M"))


def candidate_slug(name: str) -> str:
    """Python twin of candidateSlug in web/src/lib/utils/format.ts."""
    slug = re.sub(r"[^a-z0-9]+", "-", fold(name).lower()).strip("-")
    if not slug:
        raise SourceProblem(f"no slug for {name!r}")
    return slug


def assign_slugs(people: Sequence[Dict[str, Any]]) -> None:
    """Set each slug; everyone in a collision gets "-<state>"."""
    groups = defaultdict(list)
    for person in people:
        groups[candidate_slug(person["name"])].append(person)
    for slug, members in groups.items():
        for person in members:
            person["slug"] = slug
            if len(members) > 1 and person["state"]:
                person["slug"] = f"{slug}-{person['state'].lower()}"
    repeated = [slug for slug, n in Counter(p["slug"] for p in people).items() if n > 1]
    if repeated:
        raise SourceProblem(f"slugs still collide after adding the state: {repeated}")


def words(name: str) -> List[str]:
    parts = re.split(r"[^a-z0-9]+", fold(name).lower())
    return [part for part in parts if part and part not in _SUFFIXES]


def same_surname(left: str, right: str) -> bool:
    return bool(words(left)) and bool(words(right)) and words(left)[-1] == words(right)[-1]


def has_surname(name: str, surname: str) -> bool:
    """True when every word of the surname is in the name ("Hernández" in "Pablo Hernández Rivera")."""
    return bool(words(surname)) and set(words(surname)) <= set(words(name))


def text_of(fragment: str) -> str:
    """Visible text of an HTML fragment, without footnotes."""
    fragment = re.sub(r"<(script|style|sup)\b.*?</\1>", "", fragment, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def table_rows(page: str) -> Iterable[List[str]]:
    """Every table row in a page, as raw HTML cells."""
    page = re.sub(r"\sdata-mw='[^']*'", "", page)
    for row in re.findall(r"<tr\b.*?</tr>", page, flags=re.S):
        yield re.findall(r"<t[hd]\b.*?</t[hd]>", row, flags=re.S)


def long_date(text: str) -> Optional[str]:
    match = re.match(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", text)
    if not match:
        return None
    return datetime.strptime(" ".join(match.groups()), "%B %d %Y").date().isoformat()


def days_between(first: str, second: str) -> int:
    return (date.fromisoformat(second) - date.fromisoformat(first)).days


def dash_phone(phone: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", phone or "")
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else None


def clean_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    url = re.sub(r"^h+ttp", "http", url.strip())  # the dataset has an "hhttps://"
    return url if urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname else None


def party_label(raw: str) -> str:
    """The site's label. State affiliates of the Democratic Party are shown as
    Democratic, as Congress and the NGA list them, so one delegation is one party."""
    label = normalize_party(raw)
    squeezed = re.sub(r"[^a-z]", "", label.lower())
    if squeezed.startswith("democratic") or squeezed in ("dfl", "democrat"):
        return "Democratic"
    return "Republican" if squeezed == "republican" else label


def source(title: str, url: str) -> Dict[str, str]:
    return {"title": title, "url": url}


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Listed:
    """One person as an independent roster lists them."""

    name: str
    party: str
    since: Optional[str]
    link: Optional[str] = None
    first: str = ""
    last: str = ""
    end_year: Optional[int] = None


def parse_clerk(xml: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[Tuple[str, int], str]]:
    """House members by Bioguide ID, and vacant seats with the Clerk's footnote."""
    members: Dict[str, Dict[str, Any]] = {}
    vacant: Dict[Tuple[str, int], str] = {}
    buildings = {"CHOB": "Cannon", "LHOB": "Longworth", "RHOB": "Rayburn"}
    for node in ET.fromstring(xml).findall("members/member"):
        info = node.find("member-info")
        state = info.find("state").get("postal-code")
        state = {"AQ": "AS"}.get(state, state)  # the Clerk codes American Samoa as AQ
        number = node.findtext("statedistrict")[2:]
        seat = (state, int(number))
        bioguide = (info.findtext("bioguideID") or "").strip()
        if not bioguide:
            vacant[seat] = (info.findtext("footnote") or "").strip()
            continue
        building = buildings.get(info.findtext("office-building") or "")
        office = f"{info.findtext('office-room')} {building} House Office Building" if building else None
        zip_code = "-".join(filter(None, (info.findtext("office-zip"), info.findtext("office-zip-suffix"))))
        members[bioguide] = {
            "seat": seat,
            "last": info.findtext("lastname").strip(),
            "party": info.findtext("party").strip(),
            "phone": dash_phone(info.findtext("phone")),
            "address": f"{office} Washington DC {zip_code}" if office else None,
        }
    return members, vacant


def parse_senate(xml: str) -> Dict[str, Dict[str, Any]]:
    members = {}
    for node in ET.fromstring(xml).findall("member"):

        def get(tag: str) -> str:
            return re.sub(r"\s+", " ", node.findtext(tag) or "").strip()

        members[get("bioguide_id")] = {
            "state": get("state"),
            "last": get("last_name"),
            "party": get("party"),
            "phone": dash_phone(get("phone")),
            "address": get("address") or None,
            "website": clean_url(get("website")),
            "contact": clean_url(get("email")),
        }
    return members


def _date_cell(cells: Sequence[str]) -> Optional[str]:
    """First cell that starts with a date. Birth dates start with "( 1970-..."."""
    return next((found for found in map(long_date, cells) if found), None)


def parse_wiki_house(page: str) -> Dict[Tuple[str, int], Optional[Listed]]:
    """Seat -> person, or None for a vacant seat."""
    seats: Dict[Tuple[str, int], Optional[Listed]] = {}
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        match = re.fullmatch(r"(.+?) (at-large|\d+)", cells[0]) if len(cells) > 1 else None
        if not match or match[1] not in STATE_NAMES:
            continue
        seat = (STATE_NAMES[match[1]], 0 if match[2] == "at-large" else int(match[2]))
        if cells[1].lower().startswith("vacant"):
            seats[seat] = None
        elif len(cells) >= 8:
            seats[seat] = Listed(cells[1], party_label(cells[3]), _date_cell(cells[4:]))
    return seats


def parse_wiki_senate(page: str) -> Dict[str, List[Listed]]:
    senators: Dict[str, List[Listed]] = defaultdict(list)
    state = None
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        if cells and cells[0] in STATE_NAMES:
            state = STATE_NAMES[cells[0]]
        name = next((i for i, cell in enumerate(raw) if 'class="fn"' in cell), None)
        since = _date_cell(cells)
        if state and name is not None and since and len(cells) > name + 6:
            senators[state].append(Listed(cells[name], party_label(cells[name + 2]), since))
    return dict(senators)


def parse_wiki_governors(page: str) -> Dict[str, Listed]:
    governors = {}
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        state = STATE_NAMES.get(re.sub(r"\s*\( ?list ?\)$", "", cells[0])) if cells else None
        if not state or state == "DC" or len(cells) < 9:
            continue
        start = next((i for i, cell in enumerate(cells) if long_date(cell)), None)
        link = re.search(r'href="(https://en\.wikipedia\.org/wiki/[^":]+)"', raw[2])
        sort = re.search(r'data-sort-value="([^",]+), ([^"]+)"', raw[2])
        end = re.match(r"\d{4}", cells[start + 1]) if start is not None and start + 1 < len(cells) else None
        # The sort key says how many trailing words are the surname, but may drop accents.
        bare = [w for w in cells[2].split() if w.rstrip(".").lower() not in _SUFFIXES]
        count = len(sort[1].split()) - (sort[1].split()[-1].rstrip(".").lower() in _SUFFIXES) if sort else 1
        count = SURNAME_WORDS.get(state, count)
        if start is None or not link or not end or not (sort or len(bare) == 2):
            raise SourceProblem(f"Wikipedia governors: cannot read the row for {state}: {cells}")
        governors[state] = Listed(
            cells[2],
            party_label(cells[4]),
            long_date(cells[start]),
            html.unescape(link[1]),
            " ".join(bare[:-count]),
            " ".join(bare[-count:]),
            int(end[0]),
        )
    return governors


def parse_ballotpedia_governors(page: str) -> Dict[str, Listed]:
    governors = {}
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        match = re.fullmatch(r"Governor of (?:the )?(.+)", cells[0]) if len(cells) == 4 else None
        if match and match[1] in STATE_NAMES:
            link = re.search(r'href="(https://ballotpedia\.org/[^"]+)"', raw[1])
            governors[STATE_NAMES[match[1]]] = Listed(
                cells[1], party_label(cells[2]), long_date(cells[3]), link and html.unescape(link[1])
            )
    return governors


def parse_nga_index(page: str) -> Dict[str, str]:
    """State code -> profile URL."""
    items = re.findall(
        r'<a\s+href="(https://www\.nga\.org/governors/[a-z-]+/)"(?:(?!<a\s).)*?<small class="state">(.*?)</small>', page, re.S
    )
    return {STATE_NAMES[html.unescape(name).strip()]: url for url, name in items}


def parse_nga_profile(page: str) -> Dict[str, Any]:
    def item(label: str) -> str:
        match = re.search(rf'class="label">{label}</label>(.*?)</li>', page, re.S)
        return match[1] if match else ""

    name = re.search(r'<h1 class="title[^>]*>(.*?)</h1>', page, re.S)
    terms = []
    for line in re.split(r"<br\s*/?>", item("Terms?")):
        if not text_of(line):
            continue
        start, _, end = text_of(line).partition(" - ")
        if not long_date(start) or not (end == "Current" or long_date(end)):
            raise SourceProblem(f"NGA: cannot read term {text_of(line)!r}")
        terms.append((long_date(start), long_date(end)))
    if not name or not terms or terms[-1][1] is not None:
        raise SourceProblem("NGA: a current-governor profile has no name or no current term")
    image = re.search(r'hero-post__img-container.*?<img\s+src="([^"]+)"', page, re.S)
    start, stop = page.find("Contact Information"), page.find("Search For Former Governors")
    contact = page[start:stop] if 0 <= start < stop else ""
    contact_text = text_of(contact)
    address = re.search(r"(?:Contact Information )+(?:Address )?(.+?) (?:Office )?Phone ", contact_text)
    phone = re.search(r"Phone ([\d./ -]{10,14})", contact_text)
    site = re.search(r'<a href="([^"]+)"[^>]*>\s*(?:Govern[eo]r.s Website|Website)\s*</a>', html.unescape(contact))
    return {
        "name": re.sub(r"^Gov\.\s*", "", text_of(name[1])),
        "party": party_label(text_of(item("Party"))),
        "terms": terms,
        "image": image and html.unescape(image[1]),
        "address": address and address[1].replace("\u200b", "").strip(" ,"),
        "phone": dash_phone(phone[1]) if phone else None,
        "website": clean_url(site[1]) if site else None,
    }


# --------------------------------------------------------------------------
# Building records
# --------------------------------------------------------------------------

_OFFICES = {"sen": "us_senate", "rep": "us_house", "prez": "president", "viceprez": "vice_president"}


def to_terms(person: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {
            "office": _OFFICES[term["type"]],
            "state": term.get("state"),
            "district": term.get("district"),
            "party": party_label(term.get("party") or "Unknown"),
            "start": term["start"],
            "end": term["end"],
        }
        for term in person["terms"]
    ]


def continuous_run(terms: Sequence[Dict[str, Any]]) -> int:
    """Index of the first term of unbroken service in the current office and state."""
    first = len(terms) - 1
    while first > 0:
        earlier, later = terms[first - 1], terms[first]
        same = (earlier["office"], earlier["state"]) == (later["office"], later["state"])
        if not same or days_between(earlier["end"], later["start"]) > CONTINUOUS_GAP:
            break
        first -= 1
    return first


def display_name(names: Dict[str, str], wikipedia: Optional[str]) -> str:
    """The name the person is known by: their Wikipedia title when it is clearly them."""
    official = names.get("official_full") or f"{names['first']} {names['last']}"
    title = re.sub(r"\s*\(.*\)$", "", wikipedia or "")
    return title if title and same_surname(title, official) else official


def name_aliases(name: str, names: Dict[str, str], extra: Iterable[str] = ()) -> List[str]:
    """Other forms the sources print. Nothing is made up beyond first or nickname + last."""
    last = names["last"]
    given = re.match(r"(.+?) \((.+)\)$", names["first"])  # "James (Jim)"
    firsts = list(given.groups()) if given else [names["first"]]
    if names.get("nickname"):
        firsts.append(names["nickname"])
    found = [names.get("official_full") or " ".join(filter(None, (names["first"], names.get("middle"), last)))]
    found += [f"{first} {last}" for first in firsts if not re.fullmatch(r"\w\.?", first)]
    found += extra
    return sorted({alias for alias in found if alias and alias != name})


def outbound_links(ids: Dict[str, Any], name: str) -> List[Dict[str, str]]:
    links = []
    if ids.get("bioguide"):
        links.append(source("Congress.gov", f"https://www.congress.gov/member/{candidate_slug(name)}/{ids['bioguide']}"))
        links.append(
            source("Biographical Directory of Congress", f"https://bioguide.congress.gov/search/bio/{ids['bioguide']}")
        )
    if ids.get("ballotpedia"):
        links.append(source("Ballotpedia", "https://ballotpedia.org/" + quote(ids["ballotpedia"].replace(" ", "_"))))
    if ids.get("wikipedia"):
        links.append(source("Wikipedia", WIKI + quote(ids["wikipedia"].replace(" ", "_"))))
    return links


def base_record(name: str, names: Dict[str, str], terms: List[Dict[str, Any]], **values: Any) -> Dict[str, Any]:
    current = terms[-1]
    record = {
        "slug": "",
        "bioguide": None,
        "name": name,
        "first_name": re.sub(r"\s*\(.*\)$", "", names["first"]),
        "last_name": names["last"],
        "aliases": [],
        "party": current["party"],
        "caucus": None,
        "office": current["office"],
        "state": current["state"],
        "district": current["district"],
        "non_voting": current["office"] == "us_house" and current["state"] in NON_VOTING_CODES,
        "in_office_since": terms[continuous_run(terms)]["start"],
        "term_start": current["start"],
        "term_end": current["end"],
        "elected": None,
        "image_url": None,
        "website": None,
        "contact_url": None,
        "phone": None,
        "address": None,
        "terms": terms,
        "links": [],
        "sources": [],
    }
    record.update(values)
    return record


def corrected(table: Dict[str, str], kind: str, key: str, listed: Optional[str], report: Report) -> Optional[str]:
    """The confirmed URL for key, if one is recorded and the sources still differ from it."""
    better = table.get(key)
    if better is None or better == listed:
        return listed
    report.used.add((kind, key))
    return better


def resolve_house_seats(
    dataset: Dict[Tuple[str, int], str],
    clerk: Dict[str, Dict[str, Any]],
    clerk_vacant: Dict[Tuple[str, int], str],
    wiki: Dict[Tuple[str, int], Optional[Listed]],
    departures: Dict[str, Resolution],
    report: Report,
) -> set:
    """Decide which House seats are vacant; anything unexplained is a problem."""
    vacant = set()
    clerk_seats = {member["seat"]: bioguide for bioguide, member in clerk.items()}
    for seat in sorted(set(dataset) | set(clerk_seats) | set(clerk_vacant) | set(wiki)):
        label = f"House {seat[0]}-{seat[1]}"
        in_dataset, in_clerk = dataset.get(seat), clerk_seats.get(seat)
        if seat not in wiki or (in_clerk is None and seat not in clerk_vacant):
            report.problem(f"{label}: missing from a roster (dataset {in_dataset}, Clerk {in_clerk})")
            continue
        wiki_vacant = wiki[seat] is None
        if in_clerk is None and wiki_vacant:
            vacant.add(seat)
            if in_dataset:
                report.note(f"{label}: dataset still lists {in_dataset}; Clerk and Wikipedia say vacant -> vacant")
        elif wiki_vacant and in_clerk in departures and in_dataset in (None, in_clerk):
            report.used.add(("departure", in_clerk))
            vacant.add(seat)
            report.note(f"{label}: Clerk still lists {in_clerk}; Wikipedia and the recorded source say vacant -> vacant")
        elif in_clerk is None or wiki_vacant or in_dataset != in_clerk:
            report.problem(
                f"{label}: who holds it? dataset {in_dataset}, Clerk {in_clerk}, Wikipedia {wiki[seat] and wiki[seat].name}"
            )
    return vacant


def build_congress(
    legislators: List[Dict[str, Any]],
    clerk: Tuple[Dict[str, Dict[str, Any]], Dict[Tuple[str, int], str]],
    senate: Dict[str, Dict[str, Any]],
    wiki_house: Dict[Tuple[str, int], Optional[Listed]],
    wiki_senate: Dict[str, List[Listed]],
    report: Report,
    departures: Optional[Dict[str, Resolution]] = None,
    dates: Optional[Dict[str, Resolution]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    departures = DEPARTURES if departures is None else departures
    dates = CONGRESS_DATES if dates is None else dates
    house = {(p["terms"][-1]["state"], p["terms"][-1]["district"]): p for p in legislators if p["terms"][-1]["type"] == "rep"}
    senators = {p["id"]["bioguide"]: p for p in legislators if p["terms"][-1]["type"] == "sen"}
    if len(house) + len(senators) != len(legislators):
        report.problem("the dataset lists two people for one House seat")
    vacant = resolve_house_seats(
        {seat: p["id"]["bioguide"] for seat, p in house.items()}, clerk[0], clerk[1], wiki_house, departures, report
    )
    if set(senators) != set(senate):
        report.problem(f"Senate rosters differ: {sorted(set(senators) ^ set(senate))}")
    vacancies = [{"office": "us_house", "state": state, "district": district} for state, district in sorted(vacant)]
    held = Counter(p["terms"][-1]["state"] for p in senators.values())
    for state in sorted(STATE_CODES):
        vacancies += [{"office": "us_senate", "state": state, "district": None}] * (2 - held[state])

    records = []
    for person in legislators:
        bioguide, names, raw = person["id"]["bioguide"], dict(person["name"]), person["terms"][-1]
        in_house = raw["type"] == "rep"
        if in_house and (raw["state"], raw["district"]) in vacant:
            continue
        roster = (clerk[0] if in_house else senate).get(bioguide)
        if roster is None:
            continue  # already a problem
        name = display_name(names, person["id"].get("wikipedia"))
        if not same_surname(names["last"], name) and same_surname(roster["last"], name):
            names["last"] = roster["last"]
        terms = to_terms(person)
        first = continuous_run(terms)
        since = terms[first]["start"]

        if roster["party"] != terms[-1]["party"][0]:
            report.problem(f"{name}: party is {terms[-1]['party']} in the dataset, {roster['party']} on the official roster")
        if in_house:
            listed = wiki_house.get((raw["state"], raw["district"]))
        else:
            matches = [x for x in wiki_senate.get(raw["state"], []) if has_surname(x.name, names["last"])]
            listed = matches[0] if len(matches) == 1 else None
        if listed is None or not has_surname(listed.name, names["last"]):
            report.problem(f"{name}: not on Wikipedia's current list (found {listed and listed.name})")
        else:
            if listed.party != terms[-1]["party"]:
                report.problem(f"{name}: party is {terms[-1]['party']} in the dataset, {listed.party} on Wikipedia")
            fix = dates.get(bioguide)
            if fix and fix.since:
                report.used.add(("date", bioguide))
                if fix.since not in (since, listed.since):
                    report.problem(f"{name}: recorded start {fix.since} matches neither {since} nor {listed.since}")
                if since != listed.since:
                    report.note(f"{name}: in office since {since} (dataset) / {listed.since} (Wikipedia) -> {fix.since}")
                terms[first]["start"] = fix.since
            elif listed.since is None or abs(days_between(listed.since, since)) > MAX_DATE_GAP:
                report.problem(f"{name}: in office since {since} in the dataset, {listed.since} on Wikipedia")
            elif listed.since != since and listed.since[5:] != "01-03":
                report.note(f"{name}: in office since {since} (dataset) / {listed.since} (Wikipedia) -> {since}")

        address = roster["address"]
        old_address = raw.get("address")
        if address and old_address and address.lower().split(" washington")[0] != old_address.lower().split(" washington")[0]:
            report.note(f"{name}: office {old_address!r} (dataset) / {address!r} (official roster) -> official roster")
        website = corrected(WEBSITES, "website", bioguide, roster.get("website") or clean_url(raw.get("url")), report)
        contact = roster.get("contact") or clean_url(raw.get("contact_form"))
        contact = corrected(CONTACTS, "contact page", bioguide, contact, report)
        if contact and website and contact.rstrip("/") == website.rstrip("/"):
            contact = None
        caucus = raw.get("caucus")
        sources = [source("unitedstates/congress-legislators dataset", LEGISLATORS)]
        if in_house:
            sources.append(source("Clerk of the U.S. House: member profile", f"https://clerk.house.gov/members/{bioguide}"))
        else:
            sources.append(source("U.S. Senate: senators' contact list", SENATE))
        if raw.get("how") == "appointment":
            sources.append(source("U.S. Senate: Appointed Senators", APPOINTED))
        if bioguide in dates:
            sources.append(source(dates[bioguide].source_title, dates[bioguide].source_url))
        records.append(
            base_record(
                name,
                names,
                terms,
                bioguide=bioguide,
                aliases=name_aliases(
                    name, names, [f"{names['first']} {person['name']['last']}", listed.name] if listed else []
                ),
                caucus=party_label(caucus) if caucus and party_label(caucus) != terms[-1]["party"] else None,
                elected=raw.get("how") != "appointment",
                image_url=CONGRESS_IMAGE.format(bioguide),
                website=website,
                contact_url=contact,
                phone=roster["phone"] or dash_phone(raw.get("phone")),
                address=address or old_address,
                links=outbound_links(person["id"], name),
                sources=sources,
            )
        )
    return records, vacancies


def build_executive(
    executive: List[Dict[str, Any]], legislators: List[Dict[str, Any]], today: str, report: Report
) -> List[Dict[str, Any]]:
    by_bioguide = {p["id"].get("bioguide"): p for p in legislators}
    records = []
    for kind, page in (("prez", "donald-j-trump"), ("viceprez", "jd-vance")):
        sitting = [
            p for p in executive if p["terms"][-1]["type"] == kind and p["terms"][-1]["start"] <= today < p["terms"][-1]["end"]
        ]
        if len(sitting) != 1:
            report.problem(f"{kind}: {len(sitting)} people in office today")
            continue
        person = sitting[0]
        ids, names = person["id"], person["name"]
        name = display_name(names, ids.get("wikipedia"))
        website = f"https://www.whitehouse.gov/administration/{page}/"
        sources = [
            source("unitedstates/congress-legislators dataset: executive", EXECUTIVE),
            source("The White House", website),
        ]
        if words(name)[-1] not in page:
            report.problem(f"{name}: the White House profile URLs in this script are for someone else")
        earlier = by_bioguide.get(ids.get("bioguide")) if ids.get("bioguide") else None
        terms = sorted(to_terms(person) + (to_terms(earlier) if earlier else []), key=lambda term: term["start"])
        if earlier:
            sources.append(source("unitedstates/congress-legislators dataset: former members", HISTORICAL))
        records.append(
            base_record(
                name,
                names,
                terms,
                aliases=name_aliases(name, names),
                elected={"election": True}.get(person["terms"][-1].get("how")),
                image_url=CONGRESS_IMAGE.format(ids["bioguide"]) if ids.get("bioguide") else None,
                website=website,
                contact_url="https://www.whitehouse.gov/contact/",
                address="The White House 1600 Pennsylvania Avenue NW Washington DC 20500",
                links=[link for link in outbound_links(ids, name) if ids.get("bioguide") or "ongress" not in link["title"]],
                sources=sources,
            )
        )
    return records


def majority(state: str, what: str, values: Dict[str, Any], report: Report) -> Any:
    """The value two of the three governor sources give."""
    value, votes = Counter(values.values()).most_common(1)[0]
    if value is None or votes < 2:
        report.problem(f"Governor {state}: no two sources agree on {what}: {values}")
    elif votes < len(values):
        report.note(f"Governor {state}: {what} {values} -> {value}")
    return value


def build_governors(
    wiki: Dict[str, Listed],
    ballotpedia: Dict[str, Listed],
    nga: Dict[str, Tuple[str, Dict[str, Any]]],
    legislators: List[Dict[str, Any]],
    report: Report,
    resolutions: Optional[Dict[str, Resolution]] = None,
) -> List[Dict[str, Any]]:
    resolutions = GOVERNORS if resolutions is None else resolutions
    if not set(wiki) == set(ballotpedia) == set(nga):
        raise SourceProblem(f"governor lists cover different places: {set(wiki) ^ set(nga)}, {set(wiki) ^ set(ballotpedia)}")
    congress = {p["id"]["wikipedia"]: p for p in legislators if p["id"].get("wikipedia")}
    records = []
    for state, listed in sorted(wiki.items()):
        other, (nga_url, profile) = ballotpedia[state], nga[state]
        surnames = {"Wikipedia": listed.name, "NGA": profile["name"], "Ballotpedia": other.name}
        majority(state, "who holds office", {k: words(v)[-1] for k, v in surnames.items()}, report)
        if not (same_surname(listed.name, profile["name"]) or same_surname(listed.name, other.name)):
            report.problem(f"Governor {state}: Wikipedia names somebody else: {surnames}")
        party = majority(
            state, "party", {"Wikipedia": listed.party, "NGA": profile["party"], "Ballotpedia": other.party}, report
        )
        starts = [start for start, _ in profile["terms"]]
        since = majority(
            state, "in office since", {"Wikipedia": listed.since, "NGA": starts[0], "Ballotpedia": other.since}, report
        )
        starts[0] = since
        fix = resolutions.get(state)
        if fix and not has_surname(listed.name, fix.surname):
            fix = None
        if fix:
            report.used.add(("governor", state))
            if fix.term_start:
                known = starts[1:] if len(starts) > 1 and abs(days_between(starts[-1], fix.term_start)) <= 21 else []
                report.note(f"Governor {state}: current term starts {known[-1] if known else None} (NGA) -> {fix.term_start}")
                starts = (starts[:-1] if known else starts) + [fix.term_start]
        terms = [
            {"office": "governor", "state": state, "district": None, "party": party, "start": start, "end": end}
            for start, end in zip(starts, starts[1:] + [None])
        ]
        # A full term proves an election; a shorter one means they stepped in part-way.
        length = listed.end_year - int(starts[-1][:4])
        full = 2 if state in ("NH", "VT") else 4
        year_end_term = length == full - 1 and starts[-1].endswith("-01-01")  # New York's terms end December 31
        elected: Optional[bool] = True if length == full or year_end_term else None
        if fix and fix.elected is not None:
            if elected:
                report.problem(f"Governor {state}: recorded as not elected, but now serving a full term")
            elected = fix.elected
        elif elected is None:
            report.problem(f"Governor {state}: term {starts[-1]} to {listed.end_year} is not a full term; how did it start?")

        title = unquote(listed.link.rsplit("/wiki/", 1)[1]).replace("_", " ")
        earlier = congress.get(title)
        history = to_terms(earlier) if earlier else []
        website = corrected(WEBSITES, "website", state, profile["website"], report)
        names = {"first": listed.first, "last": listed.last}
        sources = [
            source("National Governors Association", nga_url),
            source("Wikipedia: List of current United States governors", WIKI_GOVERNORS),
            source("Ballotpedia: Governor (state executive office)", BALLOTPEDIA_GOVERNORS),
        ]
        if history:
            sources.append(source("unitedstates/congress-legislators dataset: former members", HISTORICAL))
        if fix:
            sources.append(source(fix.source_title, fix.source_url))
        links = [source("National Governors Association", nga_url)]
        if other.link:
            links.append(source("Ballotpedia", other.link))
        links.append(source("Wikipedia", listed.link))
        records.append(
            base_record(
                listed.name,
                names,
                sorted(history + terms, key=lambda term: term["start"]),
                aliases=name_aliases(listed.name, names, [profile["name"], other.name]),
                elected=elected,
                image_url=profile["image"],
                website=website,
                phone=profile["phone"],
                address=profile["address"],
                links=links,
                sources=sources,
            )
        )
    return records


def note_unused_resolutions(report: Report) -> None:
    expected = {("departure", key) for key in DEPARTURES} | {("date", key) for key in CONGRESS_DATES}
    expected |= {("governor", key) for key in GOVERNORS} | {("website", key) for key in WEBSITES}
    expected |= {("contact page", key) for key in CONTACTS}
    for kind, key in sorted(expected - report.used):
        report.note(f"the recorded {kind} for {key} is no longer needed; remove it from the script")


_OFFICE_ORDER = ["president", "vice_president", "us_senate", "us_house", "governor"]


def assemble(records: List[Dict[str, Any]], vacancies: List[Dict[str, Any]], today: str) -> OfficialsFile:
    """Slug, sort and validate."""
    assign_slugs(records)

    def seat(item: Dict[str, Any]) -> Tuple[Any, ...]:
        return (_OFFICE_ORDER.index(item["office"]), item["state"] or "", item["district"] or 0, item.get("slug", ""))

    data = OfficialsFile.model_validate(
        {
            "schema_version": "officials.v1",
            "as_of": today,
            "vacancies": sorted(vacancies, key=seat),
            "officials": sorted(records, key=seat),
        }
    )
    errors = completeness_errors(data)
    if errors:
        raise SourceProblem("; ".join(errors))
    return data


# --------------------------------------------------------------------------
# Network and command line
# --------------------------------------------------------------------------


async def _request(client: Any, gate: asyncio.Semaphore, method: str, url: str, ok: Sequence[int] = (200,)) -> Any:
    import httpx

    problem: Any = None
    for attempt in range(5):
        async with gate:
            try:
                response = await client.request(method, url)
            except httpx.HTTPError as exc:
                problem = repr(exc)
            else:
                if response.status_code in ok:
                    return response
                problem = f"HTTP {response.status_code}"
                if response.status_code not in (429, 500, 502, 503, 504):
                    break
        await asyncio.sleep(2 ** (attempt + 1))
    raise SourceProblem(f"{method} {url}: {problem}")


def photo_candidates(record: Dict[str, Any]) -> List[str]:
    """Where to look for a headshot, best first."""
    if record["office"] == "president" and record["last_name"] in PRESIDENT_PHOTOS:
        return [PRESIDENT_PHOTOS[record["last_name"]]]
    if record["office"] == "governor":
        if not record["image_url"]:
            return []
        # NGA links full-size originals of up to 7.6 MB; WordPress keeps small copies.
        match = re.match(r"(.+?)(?:-scaled)?(\.\w+)$", record["image_url"])
        small = [f"{match[1]}-{size}{match[2]}" for size in ("300x300", "150x150")] if match else []
        return small + [record["image_url"]]
    if not record["bioguide"]:  # The Vice President: a former member's portrait, or nothing.
        return [record["image_url"]] if record["image_url"] else []
    return [template.format(record["bioguide"]) for template in (CONGRESS_IMAGE, CLERK_IMAGE)]


async def collect(today: str, report: Report) -> OfficialsFile:
    import httpx

    gate = asyncio.Semaphore(CONCURRENCY)
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=60) as client:

        async def get(url: str) -> Any:
            return await _request(client, gate, "GET", url)

        async def wikipedia() -> List[str]:
            return [(await get(url)).text for url in (WIKI_HOUSE, WIKI_SENATE, WIKI_GOVERNORS)]

        pages = await asyncio.gather(
            *(get(url) for url in (LEGISLATORS, HISTORICAL, EXECUTIVE, CLERK, SENATE, NGA, BALLOTPEDIA_GOVERNORS))
        )
        legislators, historical, executive = (page.json() for page in pages[:3])
        wiki_house, wiki_senate, wiki_governors = await wikipedia()
        profiles = parse_nga_index(pages[5].text)
        nga_pages = await asyncio.gather(*(get(url) for url in profiles.values()))
        nga = {state: (url, parse_nga_profile(page.text)) for (state, url), page in zip(profiles.items(), nga_pages)}

        records, vacancies = build_congress(
            legislators,
            parse_clerk(pages[3].content.decode("utf-8")),
            parse_senate(pages[4].content.decode("utf-8")),
            parse_wiki_house(wiki_house),
            parse_wiki_senate(wiki_senate),
            report,
        )
        records += build_executive(executive, legislators + historical, today, report)
        records += build_governors(
            parse_wiki_governors(wiki_governors),
            parse_ballotpedia_governors(pages[6].text),
            nga,
            legislators + historical,
            report,
        )
        note_unused_resolutions(report)
        if report.problems:
            raise SourceProblem("unresolved:\n  " + "\n  ".join(report.problems))

        async def check_image(record: Dict[str, Any]) -> None:
            candidates, record["image_url"] = photo_candidates(record), None
            for url in candidates:
                response = await _request(client, gate, "HEAD", url, ok=(200, 404))
                if response.status_code == 200 and response.headers.get("content-type", "").startswith("image/"):
                    record["image_url"] = url
                    break

        await asyncio.gather(*(check_image(record) for record in records))
    with_images = sum(1 for record in records if record["image_url"])
    if with_images < len(records) * 0.85:
        raise SourceProblem(f"only {with_images} of {len(records)} officials have a headshot")
    return assemble(records, vacancies, today)


def render(data: OfficialsFile) -> str:
    """Serialize as Prettier would, so the frontend's format check stays green."""
    prettier = WEB / "node_modules" / "prettier" / "bin" / "prettier.cjs"
    if not prettier.exists():
        raise SourceProblem("Prettier is not installed: run `npm ci` in web/ first")
    raw = json.dumps(data.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    result = subprocess.run(
        ["node", str(prettier), "--stdin-filepath", str(TARGET)],
        input=raw.encode("utf-8"),
        capture_output=True,
        cwd=WEB,
        check=False,
    )
    if result.returncode:
        raise SourceProblem(f"Prettier failed: {result.stderr.decode('utf-8', 'replace')}")
    return result.stdout.decode("utf-8")


def check_file(path: Path = TARGET) -> OfficialsFile:
    """Validate the committed file without touching the network."""
    data = OfficialsFile.model_validate_json(path.read_text(encoding="utf-8"))
    errors = completeness_errors(data)
    if errors:
        raise SourceProblem("; ".join(errors))
    return data


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="validate the committed file offline")
    args = parser.parse_args(argv)
    report = Report()
    try:
        if args.check:
            data = check_file()
            print(f"{TARGET.relative_to(REPO_ROOT)}: {len(data.officials)} officials as of {data.as_of}, valid")
            return 0
        # Offices change hands on US time; UTC-5 avoids dating a run "tomorrow".
        today = datetime.now(timezone(timedelta(hours=-5))).date().isoformat()
        data = asyncio.run(collect(today, report))
        rendered = render(data)
    except (SourceProblem, ValueError, OSError) as exc:
        for note in report.notes:
            print(f"note: {note}")
        print(f"ERROR, nothing written: {exc}", file=sys.stderr)
        return 1
    for note in report.notes:
        print(f"note: {note}")
    changed = not TARGET.exists() or TARGET.read_text(encoding="utf-8") != rendered
    if changed:
        TARGET.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"{TARGET.relative_to(REPO_ROOT)}: {len(data.officials)} officials, {'written' if changed else 'unchanged'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
