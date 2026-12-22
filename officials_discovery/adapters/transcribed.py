"""Rosters copied by hand from one official page each, and checked against that page on every run.

For a body whose website has a layout of its own, a table of names is easier to
keep right than a parser. A run never invents a change: when a page stops naming
someone, that person is dropped and the run says so, because they may have left
office. A page that cannot be read by a program keeps its entries, with the date
a person last read it.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Collection, Optional, Sequence, Tuple

from officials_discovery.model import Context, Entry, Place, Roster, SourceProblem
from officials_discovery.privacy import office_address, office_email
from officials_discovery.text import fold, source
from shared.state_officials import StateOfficeKind


@dataclass(frozen=True)
class Seat:
    name: str
    office: StateOfficeKind
    seat: Optional[str] = None
    title: str = ""
    term_end: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    party: Optional[str] = None
    elected: Optional[bool] = None
    #: The person's own page, when there is one.
    website: Optional[str] = None
    #: How the page spells the name, when that is not ``name``.
    printed: Optional[str] = None


@dataclass(frozen=True)
class Page:
    place: str
    title: str
    url: str
    seats: Tuple[Seat, ...]
    #: (office, seats) where the page or a statute says how many there are.
    expected: Tuple[Tuple[StateOfficeKind, int], ...] = ()
    vacant: Tuple[Tuple[StateOfficeKind, str], ...] = ()
    address: Optional[str] = None
    #: A new place to add, for bodies no other source lists.
    new_place: Optional[Place] = None
    #: False when the site refuses programs. The entries then rest on the reading of ``read_on``.
    readable: bool = True
    read_on: str = ""

    def __post_init__(self) -> None:
        if not self.readable and not self.read_on:
            raise ValueError(f"{self.title}: a page no program reads needs the date a person read it")


def _plain(text: str) -> str:
    text = html.unescape(re.sub(r"\\u003[cC]|\\u003[eE]", " ", text))
    return " ".join(re.findall(r"[a-z0-9]+", fold(re.sub(r"<[^<>]{0,500}>", " ", text)).lower()))


async def load(context: Context, pages: Sequence[Page], mail_domains: Collection[str] = ()) -> Roster:
    roster = Roster()
    for page in pages:
        text = None
        if page.readable:
            try:
                text = _plain(await context.fetch.get(page.url))
            except SourceProblem as exc:
                context.report.problems.append(f"{page.title}: kept as last read by hand, the page did not load ({exc})")
        listed = source(page.title, page.url)
        if page.new_place:
            roster.places.append(page.new_place)
        for office, seats in page.expected:
            roster.expected[page.place, office] = seats
            if not page.readable:
                roster.remarks[
                    page.place, office
                ] = f"Read by hand on {page.read_on}. The site refuses programs, so a later change needs another reading."
        for office, note in page.vacant:
            roster.vacant((page.place, office))
            roster.remarks[page.place, office] = " ".join(filter(None, (note, roster.remarks.get((page.place, office)))))
        for seat in page.seats:
            if text is not None and _plain(seat.printed or seat.name) not in text:
                context.report.problems.append(
                    f"{page.title}: no longer names {seat.name} ({seat.seat or seat.office.value}); left out. Update the entry."
                )
                roster.remarks[page.place, seat.office] = f"{page.title} no longer names every member listed before."
                continue
            roster.entries.append(
                Entry(
                    place=page.place,
                    office=seat.office,
                    name=seat.name,
                    title=seat.title,
                    aliases=(seat.printed,) if seat.printed else (),
                    seat=seat.seat,
                    party=seat.party,
                    elected=seat.elected,
                    term_end=seat.term_end if seat.term_end and seat.term_end >= context.today else None,
                    website=seat.website,
                    email=office_email(seat.email, context.report, mail_domains),
                    phone=seat.phone,
                    address=office_address(page.address, context.report, is_office=True),
                    link=source(page.title, seat.website) if seat.website else listed,
                    source=listed,
                )
            )
    return roster
