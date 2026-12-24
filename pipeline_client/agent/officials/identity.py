"""Deterministic check that a page is about this person, in this office and place.

Local officials share names with neighbours, namesakes in other states and
former office holders. A page counts only when its text names the person, their
office close to the name, and their place. Anything unclear is rejected: a
missing source costs a sentence, a wrong one puts a stranger's record on the page.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from shared.name_variants import given_name_variants
from shared.official_directory import OfficialRecord, state_name
from shared.officials import OfficialOffice
from shared.race_titles import STATE_NAMES
from shared.state_officials import JurisdictionKind, StateOfficeKind

#: How far, in characters, the office may be from a mention of the name.
_OFFICE_WINDOW = 1_500
_SUFFIXES = {"jr": "jr", "junior": "jr", "sr": "sr", "senior": "sr", "ii": "ii", "iii": "iii", "iv": "iv"}

_F = OfficialOffice
_S = StateOfficeKind
#: Words that name each office in running text, besides the official's own title.
_OFFICE_TERMS: Dict[object, Tuple[str, ...]] = {
    _F.PRESIDENT: ("president",),
    _F.VICE_PRESIDENT: ("vice president",),
    _F.US_SENATE: ("senator", "sen", "u s senate", "united states senate"),
    _F.US_HOUSE: ("representative", "rep", "congressman", "congresswoman", "congress", "delegate", "u s house"),
    _F.GOVERNOR: ("governor", "gov"),
    _S.LIEUTENANT_GOVERNOR: ("lieutenant governor", "lt governor", "lt gov"),
    _S.ATTORNEY_GENERAL: ("attorney general",),
    _S.SECRETARY_OF_STATE: ("secretary of state",),
    _S.TREASURER: ("treasurer",),
    _S.AUDITOR: ("auditor",),
    _S.STATE_SENATE: ("state senator", "state senate", "senator", "sen"),
    _S.STATE_HOUSE: ("state representative", "house of representatives", "representative", "rep", "assembly", "delegate"),
    _S.SUPREME_COURT: ("supreme court",),
    _S.APPEALS_COURT: ("court of appeals", "appeals court", "appellate court"),
    _S.TRIAL_COURT: ("circuit judge", "circuit court", "district judge", "superior court", "judge"),
    _S.LIMITED_COURT: ("district judge", "district court", "municipal judge", "justice court", "judge"),
    _S.PROSECUTOR: ("prosecuting attorney", "prosecutor", "district attorney", "county attorney"),
    _S.COUNTY_EXECUTIVE: ("county judge", "county executive", "county mayor"),
    _S.COUNTY_LEGISLATOR: ("quorum court", "justice of the peace", "county commission", "commissioner", "supervisor"),
    _S.SHERIFF: ("sheriff",),
    _S.COUNTY_CLERK: ("county clerk", "clerk"),
    _S.COURT_CLERK: ("circuit clerk", "court clerk", "clerk"),
    _S.ASSESSOR: ("assessor",),
    _S.COLLECTOR: ("collector",),
    _S.COUNTY_TREASURER: ("treasurer",),
    _S.CORONER: ("coroner",),
    _S.SURVEYOR: ("surveyor",),
    _S.CONSTABLE: ("constable",),
    _S.MAYOR: ("mayor",),
    _S.CITY_COUNCIL: (
        "city council",
        "town council",
        "council member",
        "councilman",
        "councilwoman",
        "alderman",
        "alderwoman",
    ),
    _S.CITY_CLERK: ("city clerk", "town clerk", "recorder", "clerk"),
    _S.CITY_TREASURER: ("treasurer",),
    _S.CITY_ATTORNEY: ("city attorney",),
    _S.SCHOOL_BOARD: ("school board", "board of education", "school district board", "board member", "board president"),
}

#: Words that show two people are being named, not one with a middle name: "John and Mary Smith".
_NOT_MIDDLE_NAMES = frozenset("and or of the a an to for with by said told vs v versus s mr mrs ms dr".split())

#: Newspaper abbreviations; two-letter codes are matched in upper case only.
_STATE_ABBREVIATIONS = {
    "al": "ala", "az": "ariz", "ar": "ark", "ca": "calif", "co": "colo", "ct": "conn", "de": "del", "fl": "fla",
    "il": "ill", "ks": "kan", "ky": "ky", "ma": "mass", "md": "md", "mi": "mich", "mn": "minn", "ms": "miss",
    "mt": "mont", "ne": "neb", "nv": "nev", "ok": "okla", "or": "ore", "tn": "tenn", "tx": "tex", "wa": "wash", "wi": "wis",
}  # fmt: skip

#: Generic words that do not tell one place from another.
_PLACE_TAILS = (
    "school district", "public schools", "schools", "county", "parish", "borough", "city", "town", "village", "township",
)  # fmt: skip


@dataclass(frozen=True)
class IdentityVerdict:
    ok: bool
    reason: str


def fold(text: str) -> str:
    """Lower-case words separated by single spaces, without accents or punctuation."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    plain = re.sub(r"(?<=\w)['`](?=\w)", "", plain.replace("\u2019", "'"))
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _words(pattern: str) -> str:
    return rf"(?<![a-z0-9]){pattern}(?![a-z0-9])"


def _has(phrase: str, text: str) -> bool:
    return bool(phrase) and re.search(_words(re.escape(phrase)), text) is not None


@dataclass(frozen=True)
class _Name:
    given: str
    middles: Tuple[str, ...]
    surname: str
    suffix: Optional[str]


def _split_name(name: str, first: str, last: str) -> _Name:
    tokens = fold(re.sub(r"[\"“”(][^\"“”)]*[\"“”)]", " ", name)).split()
    suffix = None
    while tokens and tokens[-1] in _SUFFIXES:
        suffix = _SUFFIXES[tokens.pop()]
    surname = [token for token in fold(last).split() if token not in _SUFFIXES]
    given = fold(first).split() or tokens[:1]
    middles = tokens[1 : -len(surname)] if surname and tokens[-len(surname) :] == surname else []
    return _Name(given[0], tuple(m for m in middles if m not in given), " ".join(surname), suffix)


def _record_names(record: OfficialRecord) -> List[_Name]:
    names = [_split_name(record.name, record.first_name, record.last_name)]
    for alias in record.aliases:
        tokens = [token for token in fold(alias).split() if token not in _SUFFIXES]
        surname = names[0].surname.split()
        if len(tokens) > len(surname) and tokens[-len(surname) :] == surname:
            names.append(_split_name(alias, tokens[0], record.last_name))
    return names


def _middles_agree(known: Tuple[str, ...], seen: List[str]) -> bool:
    if not known or not seen:
        return True
    return any(a == b or (min(len(a), len(b)) == 1 and a[0] == b[0]) for a in known for b in seen)


def name_mentions(record: OfficialRecord, text: str) -> List[int]:
    """Positions in folded *text* where this person's full name appears.

    A different middle name or generational suffix is a different person.
    """
    names = _record_names(record)
    suffix = next((name.suffix for name in names if name.suffix), None)
    middles = tuple(middle for name in names for middle in name.middles)
    found = []
    for name in names:
        if not name.surname:
            continue
        given = "|".join(sorted(map(re.escape, given_name_variants(name.given)), key=len, reverse=True))
        # A nickname in quotes and a middle name may sit between; no more than two words.
        for match in re.finditer(_words(rf"(?:{given})((?: [a-z]+){{0,2}}?) {re.escape(name.surname)}"), text):
            between = match.group(1).split()
            if _NOT_MIDDLE_NAMES & set(between):
                continue
            after = text[match.end() : match.end() + 8].split()
            seen_suffix = _SUFFIXES.get(after[0]) if after else None
            if seen_suffix and suffix and seen_suffix != suffix:
                continue
            nickname = [word for word in between if word in given_name_variants(name.given)]
            if _middles_agree(middles, [word for word in between if word not in nickname]):
                found.append(match.start())
        for match in re.finditer(_words(rf"{re.escape(name.surname)} (?:{given})"), text):
            found.append(match.start())
    return sorted(set(found))


def _office_terms(record: OfficialRecord) -> List[str]:
    terms = [fold(term) for term in _OFFICE_TERMS.get(record.kind, ())]
    title = fold(record.title)
    if title:
        terms.append(title)
    return terms


def place_core(record: OfficialRecord) -> str:
    """The distinctive part of the place name: "bentonville" for "Bentonville School District"."""
    core = fold(record.place or "")
    if record.place_kind == JurisdictionKind.COUNTY:
        return core  # "Benton County" and "Benton" are different places
    for tail in _PLACE_TAILS:
        if core.endswith(f" {tail}"):
            return core[: -len(tail) - 1]
    return core


def _host(url: Optional[str]) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def _is_own_site(record: OfficialRecord, url: str) -> bool:
    """The page is on the official's own government site, or that of their place."""
    host = _host(url)
    own = {_host(record.website), _host(record.place_website)} - {""}
    return any(host == site or host.endswith(f".{site}") for site in own)


def _names_state(state: str, raw: str, text: str) -> bool:
    code = state.lower()
    name = fold(state_name(state) or state)
    if _has(name, re.sub(r"west virginia", " ", text) if code == "va" else text):
        return True
    abbreviation = _STATE_ABBREVIATIONS.get(code)
    return bool(
        re.search(rf"(?:,\s*|\bin\s+){state.upper()}\b", raw)
        or (abbreviation and re.search(rf"\b{abbreviation}\.", raw, re.I))
    )


def _place_is_elsewhere(record: OfficialRecord, text: str) -> bool:
    """The page puts a place of the same name in another state, and never in ours."""
    core = place_core(record)
    if not core or not record.state:
        return False
    followed = set()
    for code, name in STATE_NAMES.items():
        for form in (fold(name), code):
            if _has(f"{core} {form}", text) and form not in ("in", "or", "me", "hi", "ok", "de", "la", "co", "al", "id"):
                followed.add(code)
    return bool(followed) and record.state.lower() not in followed


def check_page(record: OfficialRecord, url: str, page: str) -> IdentityVerdict:
    """Whether *page*, fetched from *url*, is about this official."""
    if not page or len(page) < 80 or page.lstrip().startswith("["):
        return IdentityVerdict(False, "the page could not be read")
    text = fold(page)
    mentions = name_mentions(record, text)
    if not mentions:
        return IdentityVerdict(False, f"the page does not name {record.name}")
    terms = _office_terms(record)
    if terms and not any(
        _has(term, text[max(0, at - _OFFICE_WINDOW) : at + _OFFICE_WINDOW]) for at in mentions for term in terms
    ):
        return IdentityVerdict(False, f"the page does not connect {record.name} with the office of {record.title}")
    if record.state is None:
        return IdentityVerdict(True, "name and office match")
    own_site = _is_own_site(record, url)
    if _place_is_elsewhere(record, text):
        return IdentityVerdict(False, f"the page is about a {record.place} in another state")
    needs_place = record.place_kind not in (None, JurisdictionKind.STATE, JurisdictionKind.LEGISLATIVE_DISTRICT)
    # Courts are named by district number; their place is checked by state.
    if record.place_kind == JurisdictionKind.JUDICIAL_DISTRICT:
        needs_place = False
    if needs_place and not own_site and not _has(place_core(record), text):
        return IdentityVerdict(False, f"the page does not mention {record.place}")
    if not own_site and not _names_state(record.state, page, text):
        return IdentityVerdict(False, f"the page does not mention {record.state_name}")
    return IdentityVerdict(True, "name, office and place match")


def same_person_name(record: OfficialRecord, name: str) -> bool:
    """Whether *name* alone could be this official's: used to match a race candidate."""
    return bool(name_mentions(record, fold(name)))
