"""The Arkansas General Assembly, from each chamber's own member list."""

from __future__ import annotations

import re
from typing import List, Set, Tuple

from officials_discovery.adapters import openstates
from officials_discovery.model import Context, Entry, Place, Roster, SeatKey, SourceProblem
from officials_discovery.states.ar import districts
from officials_discovery.states.ar.courts import county_id
from officials_discovery.text import clean_name, clean_url, source, text_of
from shared.state_officials import StateOfficeKind as K

HOUSE = "https://www.arkansashouse.org/representatives/"
SENATE = "https://senate.arkansas.gov/senators/"
#: The current session. The site's default view is the next General Assembly, with people not yet sworn in.
SESSION = "2025%2F2026F"
ASSEMBLY = f"https://www.arkleg.state.ar.us/Legislators/List?ddBienniumSession={SESSION}"
#: The House uses its own domain rather than a .gov one.
MAIL_DOMAINS = ("arkansashouse.org",)
#: As printed on arkansashouse.org/about/contact-us and in the footer of senate.arkansas.gov.
HOUSE_ADDRESS = "Arkansas State Capitol, 500 Woodlane Street, Suite 350, Little Rock, AR 72201"
SENATE_ADDRESS = "Arkansas State Capitol, 500 Woodlane Street, Suite 320, Little Rock, AR 72201"
SEATS = {K.STATE_HOUSE: 100, K.STATE_SENATE: 35}


def district_id(office: K, number: object) -> str:
    return f"ar/{'senate' if office == K.STATE_SENATE else 'house'}-district-{number}"


def places() -> List[Place]:
    found = []
    for office, name, code, counties in (
        (K.STATE_SENATE, "State Senate", "sldu", districts.SENATE),
        (K.STATE_HOUSE, "State House", "sldl", districts.HOUSE),
    ):
        for number, names in counties.items():
            found.append(
                Place(
                    district_id(office, number),
                    f"{name} District {number}",
                    "legislative_district",
                    f"ocd-division/country:us/state:ar/{code}:{number}",
                    tuple(county_id(county) for county in names.split(", ")),
                )
            )
    return found


def parse_house(page: str) -> List[Entry]:
    entries = []
    for card in page.split('class="rep-card"')[1:]:
        name = re.search(r'class="rep-card__name">(.*?)</div>', card, re.S)
        district = re.search(r"District\s+(\d+)", text_of(card))
        party = re.search(r"rep-card__party-([a-z])", card)
        photo = re.search(r'<img[^>]*\ssrc="([^"]+)"', card)
        if not name or not district:
            raise SourceProblem("House member list: unexpected layout")
        url = f"https://www.arkansashouse.org/district/{district[1]}/"
        entries.append(
            Entry(
                place=district_id(K.STATE_HOUSE, district[1]),
                office=K.STATE_HOUSE,
                name=clean_name(text_of(name[1])),
                seat=f"District {district[1]}",
                party={"r": "Republican", "d": "Democratic"}.get(party[1]) if party else None,
                image_url=clean_url(photo[1]) if photo else None,
                website=url,
                contact_url=url,
                address=HOUSE_ADDRESS,
                link=source("Arkansas House of Representatives", url),
                source=source("Arkansas House of Representatives: members", HOUSE),
            )
        )
    return entries


def parse_senate(page: str) -> List[Entry]:
    entries = []
    for block in page.split('class="current_img"')[1:]:
        name = re.search(r"<h4>(.*?)</h4>", block, re.S)
        district = re.search(r"District\s+(\d+)", text_of(block))
        profile = re.search(r'href="(https://senate\.arkansas\.gov/senators/[^"]+)"', block)
        photo = re.search(r'<img[^>]*\ssrc="([^"]+)"', block)
        if not name or not district:
            raise SourceProblem("Senate member list: unexpected layout")
        url = profile[1] if profile else None
        entries.append(
            Entry(
                place=district_id(K.STATE_SENATE, district[1]),
                office=K.STATE_SENATE,
                name=clean_name(text_of(name[1])),
                seat=f"District {district[1]}",
                image_url=clean_url(photo[1]) if photo else None,
                website=url,
                contact_url=url,
                address=SENATE_ADDRESS,
                link=source("Arkansas Senate", url) if url else None,
                source=source("Arkansas Senate: senators", SENATE),
            )
        )
    return entries


def parse_assembly(page: str) -> Tuple[List[Entry], Set[SeatKey]]:
    """Members serving, and seats whose last holder left without a successor.

    Someone who left mid-term stays on the list without a seniority number.
    People marked "-Elect" have not taken office and are skipped.
    """
    entries, left = [], set()
    for row in page.split('role="row"')[1:]:
        who = re.search(r'role="gridcell">\s*([\w-]+)\s*<a href="([^"]+)">([^<]+)</a>', row)
        district = re.search(r"District:</span>\s*(\d+)", row)
        if not who or not district or who[1] not in ("Representative", "Senator"):
            continue
        office = K.STATE_HOUSE if who[1] == "Representative" else K.STATE_SENATE
        place = district_id(office, district[1])
        if not re.search(r"Seniority:</span>\s*\d", row):
            left.add((place, office))
            continue
        entries.append(
            Entry(
                place=place,
                office=office,
                name=clean_name(text_of(who[3])),
                seat=f"District {district[1]}",
                source=source("Arkansas General Assembly: legislators, 2025-2026", ASSEMBLY),
            )
        )
    return entries, left - {(entry.place, entry.office) for entry in entries}


async def load(context: Context) -> Roster:
    entries = parse_house(await context.fetch.get(HOUSE)) + parse_senate(await context.fetch.get(SENATE))
    seats = [(district_id(office, n), office) for office, count in SEATS.items() for n in range(1, count + 1)]
    roster = Roster(entries, places(), expected={seat: 1 for seat in seats})
    listed = {(entry.place, entry.office) for entry in entries}
    _, left = parse_assembly(await context.fetch.get(ASSEMBLY))
    for seat in seats:
        if seat in listed:
            continue
        if seat in left:
            roster.vacant(seat)
            roster.remarks[seat] = "Vacant: the last member left and nobody has been seated since."
        else:
            roster.remarks[seat] = "The chamber's own list shows nobody for this district."
    return roster


async def load_assembly(context: Context) -> Roster:
    return Roster(parse_assembly(await context.fetch.get(ASSEMBLY))[0])


async def load_openstates(context: Context) -> Roster:
    roster = await openstates.load(context, "ar", MAIL_DOMAINS)
    roster.entries = [e.but(place=district_id(e.office, (e.seat or "").split()[-1])) for e in roster.entries]
    return roster
