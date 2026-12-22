"""Open States: current legislators of every state (public domain, CC0)."""

from __future__ import annotations

import csv
import io
from typing import Collection, List

from officials_discovery.model import Context, Entry, Roster, SourceProblem
from officials_discovery.privacy import office_address, office_email, office_phone
from officials_discovery.text import clean_name, clean_url, party_label, source
from shared.state_officials import StateOfficeKind

URL = "https://data.openstates.org/people/current/{}.csv"
CHAMBERS = {"upper": StateOfficeKind.STATE_SENATE, "lower": StateOfficeKind.STATE_HOUSE}


def parse(text: str, state: str, context: Context, bodies: Collection[str] = ()) -> List[Entry]:
    """``bodies``: the legislature's own mail domains outside .gov."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "current_district" not in rows[0]:
        raise SourceProblem("Open States: unexpected file layout")
    listed = source("Open States: current legislators", URL.format(state))
    entries = []
    for row in rows:
        office = CHAMBERS.get(row["current_chamber"])
        if office is None:
            continue
        # The district office is a legislator's home or business; only the Capitol is an office.
        office_address(row["district_address"], context.report)
        office_phone(row["district_voice"], context.report, is_office=False)
        entries.append(
            Entry(
                place=state,
                office=office,
                name=clean_name(row["name"]),
                seat=f"District {row['current_district']}",
                party=party_label(row["current_party"]) if row["current_party"] else None,
                image_url=clean_url(row["image"]),
                email=office_email(row["email"], context.report, bodies),
                phone=office_phone(row["capitol_voice"], context.report, is_office=True),
                source=listed,
            )
        )
    return entries


async def load(context: Context, state: str, bodies: Collection[str] = ()) -> Roster:
    return Roster(parse(await context.fetch.get(URL.format(state)), state, context, bodies))
