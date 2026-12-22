"""Sitting elected officials: the data contract behind the public officials pages.

Mirrors ``web/src/lib/officials/types.ts``; change both together. The data file
(``web/src/lib/officials/officials.json``) is written by
``scripts/generate_officials.py`` and validated against these models, so a page
can rely on every rule enforced here.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from enum import Enum
from typing import Dict, List, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA "
    "RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
TERRITORY_CODES = frozenset({"AS", "GU", "MP", "PR", "VI"})
#: House seats that cannot vote on final passage: five delegates and Puerto Rico's resident commissioner.
NON_VOTING_CODES = TERRITORY_CODES | {"DC"}
ALL_CODES = STATE_CODES | NON_VOTING_CODES

SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


class OfficialOffice(str, Enum):
    PRESIDENT = "president"
    VICE_PRESIDENT = "vice_president"
    US_SENATE = "us_senate"
    US_HOUSE = "us_house"
    GOVERNOR = "governor"


#: Seats per office, vacancies included.
SEATS: Dict[OfficialOffice, int] = {
    OfficialOffice.PRESIDENT: 1,
    OfficialOffice.VICE_PRESIDENT: 1,
    OfficialOffice.US_SENATE: 100,
    OfficialOffice.US_HOUSE: 441,
    OfficialOffice.GOVERNOR: 55,
}


def _http_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or "." not in (parts.hostname or "") or any(c.isspace() for c in value):
        raise ValueError(f"not an http(s) URL: {value!r}")
    return value


def _iso_date(value: Optional[str]) -> Optional[str]:
    if value is not None and date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"not a YYYY-MM-DD date: {value!r}")
    return value


def check_seat(office: OfficialOffice, state: Optional[str], district: Optional[int]) -> None:
    """Raise ValueError unless state and district fit the office."""
    if office in (OfficialOffice.PRESIDENT, OfficialOffice.VICE_PRESIDENT):
        if state is not None:
            raise ValueError(f"{office.value} has no state")
    else:
        allowed = {
            OfficialOffice.US_SENATE: STATE_CODES,
            OfficialOffice.US_HOUSE: ALL_CODES,
            OfficialOffice.GOVERNOR: STATE_CODES | TERRITORY_CODES,
        }[office]
        if state not in allowed:
            raise ValueError(f"invalid state {state!r} for {office.value}")
    if office == OfficialOffice.US_HOUSE:
        if district is None or not 0 <= district <= 60:
            raise ValueError(f"us_house needs a district number, got {district!r}")
        if state in NON_VOTING_CODES and district != 0:
            raise ValueError(f"{state} is an at-large seat (district 0)")
    elif district is not None:
        raise ValueError(f"{office.value} has no district")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OfficialSource(_Strict):
    title: str = Field(min_length=1)
    url: str

    _url = field_validator("url")(_http_url)


class OfficialTerm(_Strict):
    office: OfficialOffice
    state: Optional[str]
    district: Optional[int]
    party: str = Field(min_length=1)
    start: str
    end: Optional[str]

    _dates = field_validator("start", "end")(_iso_date)

    @model_validator(mode="after")
    def _consistent(self) -> "OfficialTerm":
        check_seat(self.office, self.state, self.district)
        if self.end is not None and self.end < self.start:
            raise ValueError(f"term ends {self.end} before it starts {self.start}")
        return self


class Official(_Strict):
    slug: str = Field(pattern=SLUG_PATTERN)
    bioguide: Optional[str] = Field(pattern=r"^[A-Z]\d{6}$")
    name: str = Field(min_length=1)
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    aliases: List[str]
    party: str = Field(min_length=1)
    caucus: Optional[str]
    office: OfficialOffice
    state: Optional[str]
    district: Optional[int]
    non_voting: bool
    in_office_since: str
    term_start: str
    term_end: Optional[str]
    elected: Optional[bool]
    image_url: Optional[str]
    website: Optional[str]
    contact_url: Optional[str]
    phone: Optional[str]
    address: Optional[str]
    terms: List[OfficialTerm] = Field(min_length=1)
    links: List[OfficialSource]
    sources: List[OfficialSource] = Field(min_length=1)

    _urls = field_validator("image_url", "website", "contact_url")(_http_url)
    _dates = field_validator("in_office_since", "term_start", "term_end")(_iso_date)

    @model_validator(mode="after")
    def _consistent(self) -> "Official":
        check_seat(self.office, self.state, self.district)
        in_congress = self.office in (OfficialOffice.US_SENATE, OfficialOffice.US_HOUSE)
        if in_congress != (self.bioguide is not None):
            raise ValueError(f"{self.slug}: bioguide is for members of Congress, and required for them")
        if self.non_voting != (self.office == OfficialOffice.US_HOUSE and self.state in NON_VOTING_CODES):
            raise ValueError(f"{self.slug}: non_voting does not match the seat")
        if self.elected is False and self.office == OfficialOffice.US_HOUSE:
            raise ValueError(f"{self.slug}: House seats are only ever filled by election")
        if self.in_office_since > self.term_start:
            raise ValueError(f"{self.slug}: in_office_since is after term_start")
        if self.term_end is not None and self.term_end < self.term_start:
            raise ValueError(f"{self.slug}: term_end is before term_start")
        if self.name in self.aliases or len(set(self.aliases)) != len(self.aliases):
            raise ValueError(f"{self.slug}: aliases repeat a name")
        starts = [term.start for term in self.terms]
        if starts != sorted(starts):
            raise ValueError(f"{self.slug}: terms are not oldest first")
        current = self.terms[-1]
        if (current.office, current.state, current.district, current.start, current.end) != (
            self.office,
            self.state,
            self.district,
            self.term_start,
            self.term_end,
        ):
            raise ValueError(f"{self.slug}: the last term is not the current one")
        return self


class Vacancy(_Strict):
    office: OfficialOffice
    state: Optional[str]
    district: Optional[int]

    @model_validator(mode="after")
    def _consistent(self) -> "Vacancy":
        check_seat(self.office, self.state, self.district)
        return self


class OfficialsFile(_Strict):
    schema_version: Literal["officials.v1"]
    as_of: str
    vacancies: List[Vacancy]
    officials: List[Official]

    _dates = field_validator("as_of")(_iso_date)

    @model_validator(mode="after")
    def _consistent(self) -> "OfficialsFile":
        for field in ("slug", "bioguide"):
            counts = Counter(getattr(o, field) for o in self.officials if getattr(o, field) is not None)
            repeated = sorted(value for value, n in counts.items() if n > 1)
            if repeated:
                raise ValueError(f"duplicate {field}: {', '.join(repeated)}")
        for official in self.officials:
            if official.term_start > self.as_of:
                raise ValueError(f"{official.slug}: takes office {official.term_start}, after {self.as_of}")
            if official.term_end is not None and official.term_end < self.as_of:
                raise ValueError(f"{official.slug}: term ended {official.term_end}, before {self.as_of}")
        return self


def completeness_errors(data: OfficialsFile) -> List[str]:
    """Every seat must be filled by one person or listed as vacant."""
    errors: List[str] = []
    holders = Counter((o.office, o.state, o.district) for o in data.officials)
    vacant = Counter((v.office, v.state, v.district) for v in data.vacancies)
    seats = holders + vacant
    for office, expected in SEATS.items():
        found = sum(n for (seat_office, _, _), n in seats.items() if seat_office == office)
        if found != expected:
            errors.append(f"{office.value}: {found} seats accounted for, expected {expected}")
    for (office, state, district), n in sorted(seats.items(), key=str):
        limit = 2 if office == OfficialOffice.US_SENATE else 1
        if n > limit:
            errors.append(f"{office.value} {state} {district}: {n} entries for {limit} seat(s)")
    for office, codes in (
        (OfficialOffice.GOVERNOR, STATE_CODES | TERRITORY_CODES),
        (OfficialOffice.US_HOUSE, ALL_CODES),
        (OfficialOffice.US_SENATE, STATE_CODES),
    ):
        missing = codes - {state for (seat_office, state, _) in seats if seat_office == office}
        if missing:
            errors.append(f"{office.value}: nothing for {', '.join(sorted(missing))}")
    if len(data.vacancies) > 15:
        errors.append(f"{len(data.vacancies)} vacancies is implausible")
    return errors
