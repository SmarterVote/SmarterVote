"""The 28 elected prosecuting attorneys, from their association."""

from __future__ import annotations

import re
from typing import List

from officials_discovery.model import Context, Entry, Roster, SourceProblem
from officials_discovery.privacy import office_address, office_phone
from officials_discovery.states.ar.courts import CIRCUITS, circuit_id, circuit_place
from officials_discovery.text import clean_name, lines_of, source
from shared.state_officials import StateOfficeKind as K

URL = "https://www.arkpa.org/find_your_prosecutor/map"
_HEADING = re.compile(r"(?:^|Counties )([A-Z][A-Za-z-]+(?: (?:North|South|East|West))?) Judicial [Dd]istrict$")
_PHONE = re.compile(r"\(\d{3}\)\s*\d{3}-\d{4}")


def parse(page: str, context: Context) -> List[Entry]:
    """Under each district's heading: the name, an address and a telephone, sometimes on one line."""
    lines = lines_of(page)
    starts = [(i, m[1]) for i, line in enumerate(lines) if (m := _HEADING.search(line)) and m[1] in CIRCUITS]
    entries = []
    for (start, circuit), end in zip(starts, [i for i, _ in starts[1:]] + [len(lines)]):
        name, *rest = lines[start + 1 : end]
        text = ", ".join(rest)
        phone = _PHONE.search(text)
        if phone is None:
            raise SourceProblem(f"arkpa.org: no telephone for {lines[start]}")
        entries.append(
            Entry(
                place=circuit_id(circuit),
                office=K.PROSECUTOR,
                name=clean_name(name),
                phone=office_phone(phone[0], context.report, is_office=True),
                # Some districts are served from the prosecutor's own law office.
                address=office_address(text[: phone.start()], context.report),
                source=source("Arkansas Prosecuting Attorneys Association: find your prosecutor", URL),
            )
        )
    return entries


async def load(context: Context) -> Roster:
    entries = parse(await context.fetch.get(URL), context)
    if len(entries) != len(CIRCUITS):
        raise SourceProblem(f"arkpa.org: {len(entries)} districts instead of {len(CIRCUITS)}")
    return Roster(
        entries,
        [circuit_place(name) for name in CIRCUITS],
        expected={(circuit_id(name), K.PROSECUTOR): 1 for name in CIRCUITS},
    )
