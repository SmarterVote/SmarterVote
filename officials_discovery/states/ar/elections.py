"""Certified Arkansas results: who won a seat, and the party printed on the ballot.

Results never put anyone in office here. They confirm a person a directory
lists today, and give that person's party. The winners of November 2026 are not
in office yet, so 2026 is not read at all.
"""

from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from officials_discovery.adapters import tally
from officials_discovery.model import Context, Entry, Roster
from officials_discovery.states.ar import cities
from officials_discovery.states.ar.counties import COUNTIES
from officials_discovery.states.ar.courts import CIRCUITS, circuit_id, county_id
from officials_discovery.text import source
from shared.state_officials import StateOfficeKind as K

CLIENT = "arkansas"
#: Newest first: election id, name, first day of the county terms it filled (None for a primary, which elects no one).
#: County officers and justices of the peace take office on January 1 (Ark. Code 21-1-102).
ELECTIONS = (
    ("1846", "2024 general election", "2025-01-01"),
    ("1845", "2024 primary election", None),
    ("1844", "2022 general election", "2023-01-01"),
    ("1843", "2022 primary election", None),
)
#: Justices of the peace serve two years, so only this election says who won the present term.
LATEST = "2025-01-01"
_STATEWIDE = {
    "Lieutenant Governor": K.LIEUTENANT_GOVERNOR,
    "Attorney General": K.ATTORNEY_GENERAL,
    "Secretary of State": K.SECRETARY_OF_STATE,
    "Auditor of State": K.AUDITOR,
    "State Treasurer": K.TREASURER,
    "Commissioner of State Lands": K.OTHER_STATE_EXECUTIVE,
}
_COUNTY_OFFICES = (
    (r"\bcounty judge\b", K.COUNTY_EXECUTIVE),
    (r"\bsheriff\b", K.SHERIFF),
    (r"\bcollector\b", K.COLLECTOR),
    (r"\bcircuit\b.*\bclerk\b", K.COURT_CLERK),
    (r"\bcounty\b.*\bclerk\b", K.COUNTY_CLERK),
    (r"\bassessor\b", K.ASSESSOR),
    (r"\btreasurer\b", K.COUNTY_TREASURER),
    (r"\bcoroner\b", K.CORONER),
    (r"\bsurveyor\b", K.SURVEYOR),
)
_CITY_OFFICES = (
    (r"\bmayor\b", K.MAYOR),
    (r"\bcouncil|\balder|\bward\b|\bcity director|\bboard of directors", K.CITY_COUNCIL),
    (r"\bclerk\b|\brecorder\b", K.CITY_CLERK),
    (r"\btreasurer\b", K.CITY_TREASURER),
    (r"\battorney\b", K.CITY_ATTORNEY),
)
_JUSTICE = re.compile(r"\bjustice of (?:the )?peace\b|\bJ\.?O?\.?P\.?(?=\W|\d|$)|\bquorum court\b", re.I)


def justice_seat(title: str) -> Optional[str]:
    numbers = {int(number) for number in re.findall(r"\d+", title)}
    return f"District {numbers.pop()}" if len(numbers) == 1 else None


def council_seat(title: str) -> Optional[str]:
    ward = re.search(r"\b(?:ward|wd|w)[\s.#-]*0*(\d{1,2})\b", title, re.I)
    position = re.search(r"\b(?:position|pos?|p)[\s.#-]*0*(\d{1,2})\b", title, re.I)
    parts = [f"Ward {ward[1]}"] if ward else []
    if position:
        parts.append(f"Position {position[1]}")
    return ", ".join(parts) or None


def _entries(
    people: Sequence[tally.Candidate],
    places: Sequence[Tuple[str, K]],
    listed: Dict[str, str],
    *,
    decides: bool,
    start: Optional[str] = None,
    seat: Optional[str] = None,
    partisan: bool = True,
) -> List[Entry]:
    """``decides``: whether this election filled the seat, rather than chose a nominee."""
    won = tally.winner(tuple(people)) if decides else None
    return [
        Entry(
            place=place,
            office=office,
            name=person.name,
            seat=seat,
            # An "independent" in a town's nonpartisan contest only means that nobody filed under a party.
            party=person.party if partisan or person.party in ("Republican", "Democratic") else None,
            elected=True if person is won else None,
            term_start=start if person is won else None,
            source=listed,
        )
        for person in people
        if len(person.name.split()) > 1
        for place, office in places
    ]


def classify(
    contests: Sequence[tally.Contest], towns: Mapping[str, Mapping[str, str]], listed: Dict[str, str], start: Optional[str]
) -> List[Entry]:
    """``towns``: county in capitals -> town in capitals -> place id."""
    found: List[Entry] = []
    general = start is not None
    counties = {county.upper().replace(".", ""): county_id(county) for county in COUNTIES}
    for contest in contests:
        title = re.sub(r"^(?:REP|DEM)\s+|\s+-\s+(?:REP|DEM)$", "", contest.title)
        if title in _STATEWIDE:
            found += _entries(_together(contest), [("ar", _STATEWIDE[title])], listed, decides=general)
            continue
        circuit = re.fullmatch(r"Prosecuting Attorney,? District 0*(\d+)(?:-(\w+))?", title)
        if circuit:
            wanted = "-".join(filter(None, (circuit[1], (circuit[2] or "").lower())))
            name = next((name for name, code in CIRCUITS.items() if code == wanted), None)
            if name:  # nonpartisan: the primary ballot is the election
                found += _entries(_together(contest), [(circuit_id(name), K.PROSECUTOR)], listed, decides=True)
            continue
        town = _town(title, contest, towns)
        if town:
            office = next((kind for pattern, kind in _CITY_OFFICES if re.search(pattern, title, re.I)), None)
            if office:
                seat = council_seat(title) if office == K.CITY_COUNCIL else None
                found += _entries(_together(contest), [(town, office)], listed, decides=general, seat=seat, partisan=False)
            continue
        for county, people in contest.counties.items():
            place = counties.get(county.replace(".", ""))
            if place is None:
                continue
            if _JUSTICE.search(title):
                if start in (LATEST, None):
                    found += _entries(
                        people,
                        [(place, K.COUNTY_LEGISLATOR)],
                        listed,
                        decides=general,
                        start=start,
                        seat=justice_seat(title) if "2024" in listed["title"] else None,
                    )
            elif not re.search(r"\b(?:city|town|council|mayor|recorder|deputy|district judge)\b", title, re.I):
                offices = [(place, kind) for pattern, kind in _COUNTY_OFFICES if re.search(pattern, title, re.I)]
                if offices:
                    found += _entries(people, offices, listed, decides=general, start=start)
    return found


def _together(contest: tally.Contest) -> List[tally.Candidate]:
    votes: Dict[Tuple[str, Optional[str], bool], int] = {}
    for people in contest.counties.values():
        for person in people:
            key = (person.name, person.party, person.cut)
            votes[key] = votes.get(key, 0) + person.votes
    return [tally.Candidate(name, party, total, cut) for (name, party, cut), total in votes.items()]


def _town(title: str, contest: tally.Contest, towns: Mapping[str, Mapping[str, str]]) -> Optional[str]:
    if re.search(r"\bcounty\b|\bconstable\b|\bmarshal\b", title, re.I):
        return None
    capitals = title.upper().replace(".", "")
    names = {name: place for county in contest.counties for name, place in towns.get(county, {}).items()}
    hits = [name for name in names if re.search(rf"(?<![A-Z]){re.escape(name.replace('.', ''))}(?![A-Z])", capitals)]
    longest = max(hits, key=len, default=None)
    return names[longest] if longest else None


async def load(context: Context) -> Roster:
    rows = await cities.read_table(context)
    ids = cities.place_ids(rows)
    towns: Dict[str, Dict[str, str]] = {}
    for row in rows:
        for county in row.counties.split(","):
            towns.setdefault(re.sub(r" County$", "", county.strip()).upper().replace(".", ""), {})[row.city] = ids[row.city]
    roster = Roster()
    for election, name, start in ELECTIONS:
        contests = tally.parse(await context.fetch.get(tally.FILE.format(client=CLIENT, election=election)))
        listed = source(f"Arkansas Secretary of State: {name}", tally.PAGE.format(client=CLIENT, election=election))
        roster.entries += classify(contests, towns, listed, start)
    return roster
