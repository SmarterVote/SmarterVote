"""Mayors, councils, clerks, treasurers and city attorneys, from the Arkansas Municipal League.

The League's public member directory is one table with a row per person and post,
and a city hall address and telephone per town. Appointed staff are left out,
except the clerk, treasurer and city attorney, whose posts are elective by statute
in most towns; whether one person was elected is not published.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List, Mapping, NamedTuple, Sequence, Set, Tuple

from officials_discovery.fetch import parse_json
from officials_discovery.model import Context, Entry, Place, Roster, SourceProblem
from officials_discovery.privacy import office_address, office_phone
from officials_discovery.states.ar.courts import county_id
from officials_discovery.text import candidate_slug, clean_name, clean_url, is_vacant, source, text_of
from shared.state_officials import StateOfficeKind as K

PAGE = "https://www.armunileague.org/member-directory/"
TABLE = "https://www.armunileague.org/wp-admin/admin-ajax.php?action=get_wdtable&table_id=10"
#: Open Civic Data's list of divisions, to give only ids that exist.
OCD = "https://raw.githubusercontent.com/opencivicdata/ocd-division-ids/master/identifiers/country-us.csv"
COLUMNS = 17
OFFICES = (K.MAYOR, K.CITY_COUNCIL, K.CITY_CLERK, K.CITY_TREASURER, K.CITY_ATTORNEY)

#: Position in the directory -> office, title, and whether the treasurer's post is part of it.
POSITIONS: Mapping[str, Tuple[K, str, bool]] = {
    "Mayor": (K.MAYOR, "Mayor", False),
    "Council Member/Interim Mayor": (K.MAYOR, "Interim Mayor", False),
    "Council Member": (K.CITY_COUNCIL, "Council Member", False),
    "Council Member/Fire Chief": (K.CITY_COUNCIL, "Council Member", False),
    "City Director": (K.CITY_COUNCIL, "City Director", False),
    "City Clerk": (K.CITY_CLERK, "City Clerk", False),
    "Clerk/Treasurer": (K.CITY_CLERK, "City Clerk and Treasurer", True),
    "Recorder": (K.CITY_CLERK, "Recorder", False),
    "City Recorder": (K.CITY_CLERK, "Recorder", False),
    "Water Clerk/Recorder": (K.CITY_CLERK, "Recorder", False),
    "Recorder/Financial Director": (K.CITY_CLERK, "Recorder", False),
    "Recorder/Treasurer": (K.CITY_CLERK, "Recorder and Treasurer", True),
    "Acting Recorder/Treasurer": (K.CITY_CLERK, "Acting Recorder and Treasurer", True),
    "City Treasurer": (K.CITY_TREASURER, "City Treasurer", False),
    "City Attorney": (K.CITY_ATTORNEY, "City Attorney", False),
}

#: Entries that are no person. Harrington Miller is the law firm of the city attorney listed beside it.
NOT_PEOPLE = frozenset({("JOHNSON", "Harrington Miller")})


class Row(NamedTuple):
    city: str
    name: str
    position: str
    counties: str
    population: str
    street: str
    mail_city: str
    zip_code: str
    phone: str
    website: str


def parse_table(text: str) -> List[Row]:
    data = parse_json(text, "armunileague.org member directory")
    rows = data.get("data") if isinstance(data, dict) else None
    if not rows or len(rows[0]) != COLUMNS or len(rows) != int(data.get("recordsTotal") or 0):
        raise SourceProblem("armunileague.org: unexpected or incomplete table")
    found = []
    for raw in rows:
        website = re.search(r'href="([^"]+)"', raw[16] or "")
        cells = [text_of(cell or "") for cell in raw]
        picked = [cells[i] for i in (0, 1, 2, 3, 4, 9, 10, 12, 13)]
        found.append(Row(*picked, website[1] if website else ""))
    return found


def city_name(capitals: str, spellings: Mapping[str, str]) -> str:
    """Mixed case as the Census spells it (McGehee, DeWitt), else rebuilt from the directory's capitals."""
    if capitals.upper() in spellings:
        return spellings[capitals.upper()]
    name = "-".join(" ".join(word.capitalize() for word in part.split()) for part in capitals.split("-"))
    return re.sub(r"\bMc([a-z])", lambda m: "Mc" + m[1].upper(), name)


def parse_divisions(text: str) -> Dict[str, Tuple[str, str]]:
    """Town name in capitals -> (Census spelling, division id)."""
    rows = re.findall(r"^(ocd-division/country:us/state:ar/place:[^,/]+),([^,]+?) (?:city|town|CDP),", text, re.M)
    return {name.upper(): (name, division) for division, name in rows}


def place_ids(rows: Sequence[Row]) -> Dict[str, str]:
    return {row.city: "ar/" + candidate_slug(row.city) for row in rows}


def build(rows: Sequence[Row], divisions: Mapping[str, Tuple[str, str]], context: Context) -> Roster:
    roster = Roster()
    towns: Dict[str, List[Row]] = defaultdict(list)
    for row in rows:
        towns[row.city].append(row)
    ids = place_ids(rows)
    listed = source("Arkansas Municipal League: member directory", PAGE)
    spellings = {capitals: name for capitals, (name, _) in divisions.items()}
    for city, members in sorted(towns.items()):
        place, first = ids[city], members[0]
        roster.places.append(
            Place(
                place,
                city_name(city, spellings),
                "municipality",
                divisions[city][1] if city in divisions else None,
                tuple(county_id(re.sub(r" County$", "", county.strip())) for county in first.counties.split(",")),
                int(first.population.replace(",", "")) if re.fullmatch(r"[\d,]+", first.population) else None,
                clean_url(first.website),
            )
        )
        # The directory describes these as "City Hall address, phone, fax".
        zip_code = re.match(r"\d{5}", first.zip_code)
        street = (
            f"{first.street}, {city_name(first.mail_city, spellings)}, AR {zip_code[0]}" if zip_code and first.street else None
        )
        address = office_address(street, context.report, is_office=True)
        phone = office_phone(first.phone, context.report, is_office=True)

        seen: Set[Tuple[K, str]] = set()
        unnamed: Dict[K, int] = defaultdict(int)
        joint = False
        for row in members:
            if row.position not in POSITIONS or (city, row.name) in NOT_PEOPLE:
                continue
            office, title, with_treasurer = POSITIONS[row.position]
            joint = joint or with_treasurer
            if is_vacant(row.name):
                roster.vacant((place, office))
                continue
            if not row.name:
                unnamed[office] += 1
                continue
            person = clean_name(row.name)
            if (office, person) in seen:  # the table repeats a person once per council meeting date
                continue
            seen.add((office, person))
            roster.entries.append(
                Entry(place, office, person, title=title, phone=phone, address=address, link=listed, source=listed)
            )
        counts = {office: sum(1 for kind, _ in seen if kind == office) for office in OFFICES}
        for office in (K.MAYOR, K.CITY_CLERK):
            if counts[office] + roster.vacancies.get((place, office), 0) <= 1:
                roster.expected[place, office] = 1
            else:
                roster.remarks[place, office] = "The League lists more than one person for this post."
        if joint:
            roster.expected[place, K.CITY_TREASURER] = counts[K.CITY_TREASURER]
            roster.remarks[place, K.CITY_TREASURER] = "The clerk or recorder is also the treasurer here."
        for office in OFFICES:
            if unnamed[office]:
                roster.remarks[place, office] = f"The League lists {unnamed[office]} seat(s) here without a name."
            elif not counts[office]:
                roster.remarks.setdefault((place, office), "The League lists nobody for this post.")
        roster.remarks.setdefault((place, K.CITY_COUNCIL), "The League's list; no source says how many seats the council has.")
    return roster


async def read_table(context: Context) -> List[Row]:
    return await context.once("armunileague", lambda: _read_table(context))


async def _read_table(context: Context) -> List[Row]:
    page = await context.fetch.get(PAGE)
    token = re.search(r'id="wdtNonceFrontendServerSide_10"[^>]*value="(\w+)"', page)
    if not token:
        raise SourceProblem("armunileague.org: the member directory page has changed")
    form = {"draw": "1", "start": "0", "length": "-1", "wdtNonce": token[1]}
    return parse_table(await context.fetch.post(TABLE, form, "all"))


async def load(context: Context) -> Roster:
    rows = await read_table(context)
    try:
        text = await context.fetch.get(OCD)
    except SourceProblem as exc:
        context.report.notes.append(f"Open Civic Data ids left out: {exc}")
        text = ""
    return build(rows, parse_divisions(text), context)
