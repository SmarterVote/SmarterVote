"""Statewide executives below the governor, who is in officials.json."""

from __future__ import annotations

import re
from typing import List, Optional

from officials_discovery.model import Context, Entry, Roster, SourceProblem
from officials_discovery.privacy import office_phone
from officials_discovery.text import clean_name, long_date, party_label, source, table_rows, text_of
from shared.state_officials import StateOfficeKind as K

PORTAL = "https://portal.arkansas.gov/elected-officials/"
BALLOTPEDIA = "https://ballotpedia.org/Arkansas_state_executive_offices"

#: Heading on the state portal, office, title, Ballotpedia's name for the office.
OFFICES = (
    ("Lieutenant Governor", K.LIEUTENANT_GOVERNOR, "Lieutenant Governor", "Lieutenant Governor of Arkansas"),
    ("Secretary of State", K.SECRETARY_OF_STATE, "Secretary of State", "Arkansas Secretary of State"),
    ("Attorney General", K.ATTORNEY_GENERAL, "Attorney General", "Attorney General of Arkansas"),
    ("Treasurer", K.TREASURER, "Treasurer of State", "Arkansas Treasurer"),
    ("Auditor of State", K.AUDITOR, "Auditor of State", "Arkansas Auditor of State"),
    ("Land Commissioner", K.OTHER_STATE_EXECUTIVE, "Commissioner of State Lands", "Arkansas Commissioner of State Lands"),
)


def parse_portal(page: str, context: Context) -> List[Entry]:
    """Each official is a run of links: heading, name, telephone."""
    body = page[page.find("Elected Officials for the State of Arkansas") :]
    links = [(url, text_of(label)) for url, label in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S)]
    links = [(url, label) for url, label in links if label]
    entries = []
    for heading, office, title, _ in OFFICES:
        at = next((i for i, (_, label) in enumerate(links) if label == heading), None)
        if at is None or at + 1 >= len(links):
            raise SourceProblem(f"state portal: no entry for {heading}")
        url, name = links[at + 1]
        phone = next((label for link, label in links[at : at + 6] if link.startswith("tel:")), None)
        entries.append(
            Entry(
                place="ar",
                office=office,
                name=clean_name(name),
                title=title,
                website=url,
                phone=office_phone(phone, context.report, is_office=True),
                link=source(f"{title}: official site", url),
                source=source("Arkansas.gov: elected officials", PORTAL),
            )
        )
    return entries


def parse_ballotpedia(page: str) -> List[Entry]:
    entries = []
    by_name = {name: (office, title) for _, office, title, name in OFFICES}
    for raw in table_rows(page):
        cells = [text_of(cell) for cell in raw]
        if len(cells) != 4 or cells[0] not in by_name:
            continue
        office, title = by_name[cells[0]]
        link: Optional[str] = next(iter(re.findall(r'href="(https://ballotpedia\.org/[^"]+)"', raw[1])), None)
        entries.append(
            Entry(
                place="ar",
                office=office,
                name=clean_name(cells[1]),
                title=title,
                party=party_label(cells[2]),
                in_office_since=long_date(cells[3]),
                link=source("Ballotpedia", link) if link else None,
                source=source("Ballotpedia: Arkansas state executive offices", BALLOTPEDIA),
            )
        )
    if not entries:
        raise SourceProblem("Ballotpedia: unexpected layout")
    return entries


async def load(context: Context) -> Roster:
    entries = parse_portal(await context.fetch.get(PORTAL), context)
    return Roster(entries, expected={("ar", office): 1 for _, office, _, _ in OFFICES})


async def load_ballotpedia(context: Context) -> Roster:
    return Roster(parse_ballotpedia(await context.fetch.get(BALLOTPEDIA)))
