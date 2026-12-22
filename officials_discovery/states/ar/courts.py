"""Arkansas judges, from the Administrative Office of the Courts."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Set, Tuple

from officials_discovery.model import Context, Entry, Place, Roster, SourceProblem
from officials_discovery.privacy import office_address, office_phone
from officials_discovery.text import clean_name, clean_url, is_vacant, source, table_rows, text_of
from shared.state_officials import StateOfficeKind as K

SITE = "https://arcourts.gov"
SUPREME = SITE + "/courts/supreme-court/justices"
APPEALS = SITE + "/courts/court-of-appeals/judges"
CIRCUIT = SITE + "/directories/circuit-judges"
DISTRICT = SITE + "/directories/district-courts"
CLERKS = SITE + "/directories/circuit-clerks"
COUNTY = SITE + "/directories/county-judge-clerk"

DISTRICT_COURTS = 41
#: "As of January 1, 2025, forty one (41) District Court Judicial Districts ... served by seventy (70)
#: full-time district court judges", arcourts.gov/courts/district-courts.

_ORDINALS = (
    "First Second Third Fourth Fifth Sixth Seventh Eighth Ninth Tenth Eleventh Twelfth Thirteenth Fourteenth Fifteenth "
    "Sixteenth Seventeenth Eighteenth Nineteenth Twentieth Twenty-First Twenty-Second Twenty-Third"
).split()
#: The 28 circuits; prosecuting attorneys are elected from the same areas.
CIRCUITS = {
    name: re.sub(r"\s", "-", f"{_ORDINALS.index(name.split()[0]) + 1}{name[len(name.split()[0]):]}").lower()
    for ordinal in _ORDINALS
    for name in (
        [f"{ordinal} North", f"{ordinal} South"]
        if ordinal == "Eighth"
        else [f"{ordinal} East", f"{ordinal} West"]
        if ordinal in ("Ninth", "Eleventh", "Eighteenth", "Nineteenth")
        else [ordinal]
    )
}


def county_id(name: str) -> str:
    return "ar/" + re.sub(r"[^a-z]+", "-", name.lower().replace(".", "")).strip("-") + "-county"


def circuit_id(name: str) -> str:
    """ "Eleventh East" -> "ar/judicial-circuit-11-east"."""
    if name not in CIRCUITS:
        raise SourceProblem(f"unknown judicial circuit {name!r}")
    return f"ar/judicial-circuit-{CIRCUITS[name]}"


def circuit_place(name: str, counties: Sequence[str] = ()) -> Place:
    return Place(circuit_id(name), f"{name} Judicial Circuit", "judicial_district", county_ids=tuple(sorted(counties)))


def ordinal(number: int) -> str:
    suffix = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def tables(page: str) -> List[Tuple[str, List[List[str]]]]:
    """(caption, rows of text) of every table in the directory's results."""
    body = page[page.find('class="view-content"') :] if 'class="view-content"' in page else ""
    found = []
    for table in re.findall(r"<table\b.*?</table>", body, re.S):
        caption = re.search(r"<caption>(.*?)</caption>", table, re.S)
        rows = [[text_of(cell) for cell in row] for row in table_rows(table) if "<td" in "".join(row)]
        found.append((text_of(caption[1]) if caption else "", rows))
    return found


def _street(street: str, city: str, zip_code: str) -> str:
    return f"{street}, {city}, AR {zip_code}".strip() if street and city else ""


def parse_supreme(page: str) -> List[Entry]:
    entries = []
    listed = source("Arkansas Judiciary: Supreme Court justices", SUPREME)
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        match = re.fullmatch(r"((?:Chief|Associate) Justice) (.+), (Position \d)", cells[1]) if len(cells) >= 3 else None
        if not match:
            continue
        photo = re.search(r'<img[^>]*\ssrc="([^"]+)"', raw[0])
        link = re.search(r'href="([^"]+)"', raw[1])
        url = SITE + link[1] if link and link[1].startswith("/") else None
        entries.append(
            Entry(
                place="ar",
                office=K.SUPREME_COURT,
                name=clean_name(match[2]),
                title=match[1],
                seat=match[3],
                image_url=clean_url(SITE + photo[1] if photo[1].startswith("/") else photo[1]) if photo else None,
                website=url,
                link=source("Arkansas Judiciary", url) if url else None,
                source=listed,
            )
        )
    return entries


def parse_appeals(page: str) -> List[Entry]:
    entries = []
    listed = source("Arkansas Judiciary: Court of Appeals judges", APPEALS)
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        if len(cells) < 4 or not re.fullmatch(r"District \d", cells[2]):
            continue
        photo = re.search(r'<img[^>]*\ssrc="([^"]+)"', raw[0])
        link = re.search(r'href="([^"]+)"', raw[1])
        url = SITE + link[1] if link and link[1].startswith("/") else None
        entries.append(
            Entry(
                place="ar",
                office=K.APPEALS_COURT,
                name=clean_name(cells[1]),
                title="Chief Judge, Court of Appeals" if "Chief Judge" in cells[1] else "Judge, Court of Appeals",
                seat=", ".join(filter(None, cells[2:4])),
                image_url=clean_url(SITE + photo[1] if photo[1].startswith("/") else photo[1]) if photo else None,
                website=url,
                link=source("Arkansas Judiciary", url) if url else None,
                source=listed,
            )
        )
    return entries


def parse_circuit(page: str, context: Context) -> Tuple[List[Entry], Dict[str, Set[str]]]:
    """Judges once each (the page repeats them under every county), and each circuit's counties."""
    seen: Dict[Tuple[str, str], Entry] = {}
    counties: Dict[str, Set[str]] = defaultdict(set)
    listed = source("Arkansas Judiciary: circuit judges directory", CIRCUIT)
    for caption, rows in tables(page):
        for name, street, city, zip_code, phone, _, circuit, division in rows:
            circuit = circuit.replace(" Judicial Circuit", "")
            counties[circuit].add(county_id(caption))
            if (circuit, division) in seen or is_vacant(name):
                continue
            seen[circuit, division] = Entry(
                place=circuit_id(circuit),
                office=K.TRIAL_COURT,
                name=clean_name(name),
                seat=division or None,
                # A circuit judge may not practise law: the address is chambers.
                phone=office_phone(phone, context.report, is_office=True),
                address=office_address(_street(street, city, zip_code), context.report, is_office=True),
                source=listed,
            )
    return list(seen.values()), counties


def parse_district(pages: Sequence[str], number: int, context: Context) -> List[Entry]:
    """One judicial district's judges. The directory repeats a judge for each town the court sits in."""
    found: Dict[str, Tuple[str, str, str]] = {}
    for page in pages:
        for _, rows in tables(page):
            for position, name, city, street, zip_code, phone, _, division in rows:
                if position != "District Judge" or is_vacant(name) or not name:
                    continue
                name = clean_name(name)
                have = found.get(name)
                if have is None or (division and not have[0]):
                    found[name] = (division, phone, _street(street, city, zip_code))
    listed = source("Arkansas Judiciary: district courts directory", f"{DISTRICT}?field_judicial_district_value={number}")
    return [
        Entry(
            place=f"ar/district-court-{number}",
            office=K.LIMITED_COURT,
            name=name,
            seat=division or None,
            phone=office_phone(phone, context.report, is_office=True),
            address=office_address(street, context.report, is_office=True),
            source=listed,
        )
        for name, (division, phone, street) in sorted(found.items(), key=lambda item: (item[1][0], item[0]))
    ]


def parse_clerks(page: str) -> List[Entry]:
    """Circuit clerks. A caption is a county, or "Arkansas Northern" for one of its two seats."""
    listed = source("Arkansas Judiciary: circuit clerks directory", CLERKS)
    entries = []
    for caption, rows in tables(page):
        county = re.sub(r" (?:Northern|Southern)$", "", caption)
        for name, *_ in rows:
            if name and not is_vacant(name):
                entries.append(Entry(county_id(county), K.COURT_CLERK, clean_name(name), source=listed))
    return entries


def parse_county(page: str) -> List[Entry]:
    listed = source("Arkansas Judiciary: county judges and county clerks directory", COUNTY)
    kinds = {"Judge": K.COUNTY_EXECUTIVE, "Clerk": K.COUNTY_CLERK}
    entries = []
    for _, rows in tables(page):
        for position, name, _, _, _, _, county in rows:
            if position in kinds and name and not is_vacant(name):
                entries.append(Entry(county_id(county), kinds[position], clean_name(name), source=listed))
    return entries


def court_counties(page: str) -> Set[str]:
    """Counties named above the tables, as "Monroe County District Court"."""
    body = page[page.find('class="view-content"') :] if 'class="view-content"' in page else ""
    return {county_id(name) for name in re.findall(r">\s*([A-Z][A-Za-z. ]+?) County District Court\s*<", body)}


def last_page(page: str) -> int:
    return max((int(number) for number in re.findall(r"[?&;]page=(\d+)", page)), default=0)


async def load_appellate(context: Context) -> Roster:
    justices = parse_supreme(await context.fetch.get(SUPREME))
    judges = parse_appeals(await context.fetch.get(APPEALS))
    if not justices or not judges:
        raise SourceProblem("arcourts.gov: unexpected layout of the appellate courts' pages")
    return Roster(justices + judges, expected={("ar", K.SUPREME_COURT): 7, ("ar", K.APPEALS_COURT): 12})


async def load_circuit(context: Context) -> Roster:
    entries, counties = parse_circuit(await context.fetch.get(CIRCUIT), context)
    if len(counties) != len(CIRCUITS):
        raise SourceProblem(f"arcourts.gov: {len(counties)} judicial circuits instead of {len(CIRCUITS)}")
    roster = Roster(entries, [circuit_place(name, sorted(ids)) for name, ids in sorted(counties.items())])
    for name in counties:
        key = (circuit_id(name), K.TRIAL_COURT)
        # Divisions are numbered from 1, so the highest number is the number of judgeships.
        numbers = [int(re.sub(r"\D", "", entry.seat or "") or 0) for entry in entries if entry.place == key[0]]
        roster.expected[key] = max(numbers, default=1)
    return roster


async def load_district(context: Context) -> Roster:
    roster = Roster()
    for number in range(1, DISTRICT_COURTS + 1):
        url = f"{DISTRICT}?field_judicial_district_value={number}"
        pages = [await context.fetch.get(url)]
        for index in range(1, last_page(pages[0]) + 1):
            pages.append(await context.fetch.get(f"{url}&page={index}"))
        entries = parse_district(pages, number, context)
        roster.entries += entries
        place = f"ar/district-court-{number}"
        covered = tuple(sorted(set().union(*(court_counties(page) for page in pages))))
        roster.places.append(
            Place(place, f"{ordinal(number)} District Court District", "judicial_district", county_ids=covered)
        )
        key = (place, K.LIMITED_COURT)
        divisions = [int(re.sub(r"\D", "", entry.seat)) for entry in entries if re.search(r"\d", entry.seat or "")]
        if divisions and all(entry.seat for entry in entries):
            roster.expected[key] = max(divisions)
            missing = sorted(set(range(1, max(divisions) + 1)) - set(divisions))
            if missing:
                roster.remarks[key] = f"The directory names no judge for division {', '.join(map(str, missing))}."
        elif not entries:
            roster.remarks[key] = "The directory names no judge for this district."
        else:
            roster.remarks[key] = "The directory names these judges; no source says how many seats the district has."
    if not roster.entries:
        raise SourceProblem("arcourts.gov: the district courts directory is empty")
    return roster


async def load_county_offices(context: Context) -> Roster:
    entries = parse_clerks(await context.fetch.get(CLERKS)) + parse_county(await context.fetch.get(COUNTY))
    if not entries:
        raise SourceProblem("arcourts.gov: the clerks' directories are empty")
    return Roster(entries)
