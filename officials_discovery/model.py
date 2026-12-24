"""What an adapter returns, and what a state module declares."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from shared.state_officials import GovernmentBranch, GovernmentLevel, StateOfficeKind


class SourceProblem(Exception):
    """A source cannot be read or trusted."""


@dataclass
class Report:
    """What a run settled by rule or left open. Printed, so a reviewer sees every line."""

    notes: List[str] = field(default_factory=list)
    disagreements: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    #: Contacts withheld by ``privacy``, by kind.
    withheld: Dict[str, int] = field(default_factory=dict)
    used: Set[Any] = field(default_factory=set)

    def withhold(self, kind: str) -> None:
        self.withheld[kind] = self.withheld.get(kind, 0) + 1


@dataclass(frozen=True)
class Place:
    """A jurisdiction, minus what follows from its id."""

    id: str
    name: str
    kind: str
    ocd_id: Optional[str] = None
    county_ids: Tuple[str, ...] = ()
    population: Optional[int] = None
    website: Optional[str] = None


@dataclass(frozen=True)
class Entry:
    """One person in one office, as one source lists them."""

    place: str
    office: StateOfficeKind
    name: str
    title: str = ""
    seat: Optional[str] = None
    party: Optional[str] = None
    elected: Optional[bool] = None
    term_start: Optional[str] = None
    term_end: Optional[str] = None
    in_office_since: Optional[str] = None
    image_url: Optional[str] = None
    website: Optional[str] = None
    contact_url: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    #: Other forms of the name the source prints.
    aliases: Tuple[str, ...] = ()
    #: The page about this person or place, when the source has one.
    link: Optional[Dict[str, str]] = None
    source: Dict[str, str] = field(default_factory=dict)

    def but(self, **changes: Any) -> "Entry":
        return replace(self, **changes)


SeatKey = Tuple[str, StateOfficeKind]


@dataclass
class Roster:
    """Everything one source said."""

    entries: List[Entry] = field(default_factory=list)
    places: List[Place] = field(default_factory=list)
    #: Seats the source itself calls vacant.
    vacancies: Dict[SeatKey, int] = field(default_factory=dict)
    #: Seats that exist, where the source or a statute says so. Zero: no such separate post there.
    expected: Dict[SeatKey, int] = field(default_factory=dict)
    #: Why a row is short, or how a combined post is shown.
    remarks: Dict[SeatKey, str] = field(default_factory=dict)

    def vacant(self, key: SeatKey) -> None:
        self.vacancies[key] = self.vacancies.get(key, 0) + 1


@dataclass(frozen=True)
class Source:
    """One adapter.

    A ``roster`` source decides who is in office. A ``check`` source only
    confirms people a roster already lists, and fills what the roster lacks.
    """

    id: str
    title: str
    offices: FrozenSet[StateOfficeKind]
    load: Callable[["Context"], Awaitable[Roster]]
    role: str = "roster"
    #: The office's own site, so one listing is enough for "confirmed".
    official: bool = False
    #: Names the source gives for a seat may be out of date (an old election): a different name is not a conflict.
    historical: bool = False


@dataclass(frozen=True)
class Office:
    level: GovernmentLevel
    branch: GovernmentBranch
    title: str
    nonpartisan: Optional[bool] = None
    #: End of the current term for every holder of the office, where a statute fixes one date for all of them.
    law_term_end: Optional[str] = None
    law: Optional[Dict[str, str]] = None


@dataclass(frozen=True, eq=False)
class Resolution:
    """A disagreement a person looked into. ``holder`` None means the seat is vacant."""

    place: str
    office: StateOfficeKind
    #: The name a source still gives, which this entry replaces or removes.
    outdated: str
    holder: Optional[str]
    source: Dict[str, str]
    elected: Optional[bool] = None


@dataclass(frozen=True)
class Gap:
    """An office no free source covers; it still gets a coverage row."""

    place: str
    office: StateOfficeKind
    status: str
    note: str


@dataclass(frozen=True)
class State:
    code: str
    name: str
    offices: Mapping[StateOfficeKind, Office]
    sources: Sequence[Source]
    resolutions: Sequence[Resolution] = ()
    gaps: Sequence[Gap] = ()


@dataclass
class Context:
    fetch: Any
    report: Report
    today: str
    _shared: Dict[str, "asyncio.Future[Any]"] = field(default_factory=dict)

    async def once(self, key: str, load: Callable[[], Awaitable[Any]]) -> Any:
        """Run ``load`` one time for all sources that need the same page."""
        if key not in self._shared:
            self._shared[key] = asyncio.ensure_future(load())
        return await self._shared[key]
