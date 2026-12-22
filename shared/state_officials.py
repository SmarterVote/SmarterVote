"""State and local officials: one data file per state.

Mirrors ``web/src/lib/officials/state-types.ts``; change both together. Federal
officials and governors stay under the stricter contract in ``shared.officials``.
Null means "not published by our sources", never "none".
"""

from __future__ import annotations

from collections import Counter
from enum import Enum
from typing import Dict, FrozenSet, List, Literal, Optional

from pydantic import Field, field_validator, model_validator

from shared.officials import ALL_CODES, SLUG_PATTERN, OfficialSource, _http_url, _iso_date, _Strict


class GovernmentLevel(str, Enum):
    STATE = "state"
    COUNTY = "county"
    MUNICIPAL = "municipal"
    SCHOOL = "school"


class GovernmentBranch(str, Enum):
    EXECUTIVE = "executive"
    LEGISLATIVE = "legislative"
    JUDICIAL = "judicial"


class StateOfficeKind(str, Enum):
    LIEUTENANT_GOVERNOR = "lieutenant_governor"
    ATTORNEY_GENERAL = "attorney_general"
    SECRETARY_OF_STATE = "secretary_of_state"
    TREASURER = "treasurer"
    AUDITOR = "auditor"
    OTHER_STATE_EXECUTIVE = "other_state_executive"
    STATE_SENATE = "state_senate"
    STATE_HOUSE = "state_house"
    SUPREME_COURT = "supreme_court"
    APPEALS_COURT = "appeals_court"
    TRIAL_COURT = "trial_court"
    LIMITED_COURT = "limited_court"
    PROSECUTOR = "prosecutor"
    COUNTY_EXECUTIVE = "county_executive"
    COUNTY_LEGISLATOR = "county_legislator"
    SHERIFF = "sheriff"
    COUNTY_CLERK = "county_clerk"
    COURT_CLERK = "court_clerk"
    ASSESSOR = "assessor"
    COLLECTOR = "collector"
    COUNTY_TREASURER = "county_treasurer"
    CORONER = "coroner"
    SURVEYOR = "surveyor"
    CONSTABLE = "constable"
    OTHER_COUNTY = "other_county"
    MAYOR = "mayor"
    CITY_COUNCIL = "city_council"
    CITY_CLERK = "city_clerk"
    CITY_TREASURER = "city_treasurer"
    CITY_ATTORNEY = "city_attorney"
    OTHER_MUNICIPAL = "other_municipal"
    SCHOOL_BOARD = "school_board"


class JurisdictionKind(str, Enum):
    STATE = "state"
    COUNTY = "county"
    MUNICIPALITY = "municipality"
    SCHOOL_DISTRICT = "school_district"
    LEGISLATIVE_DISTRICT = "legislative_district"
    JUDICIAL_DISTRICT = "judicial_district"


#: Kinds of place that can hold an office of each level.
LEVEL_KINDS: Dict[GovernmentLevel, FrozenSet[JurisdictionKind]] = {
    GovernmentLevel.STATE: frozenset(
        {JurisdictionKind.STATE, JurisdictionKind.LEGISLATIVE_DISTRICT, JurisdictionKind.JUDICIAL_DISTRICT}
    ),
    GovernmentLevel.COUNTY: frozenset({JurisdictionKind.COUNTY, JurisdictionKind.JUDICIAL_DISTRICT}),
    GovernmentLevel.MUNICIPAL: frozenset({JurisdictionKind.MUNICIPALITY}),
    GovernmentLevel.SCHOOL: frozenset({JurisdictionKind.SCHOOL_DISTRICT}),
}


class Jurisdiction(_Strict):
    id: str = Field(pattern=r"^[a-z]{2}(?:/[a-z0-9]+(?:-[a-z0-9]+)*)?$")
    slug: str = Field(pattern=SLUG_PATTERN)
    name: str = Field(min_length=1)
    kind: JurisdictionKind
    ocd_id: Optional[str] = Field(pattern=r"^ocd-division/country:us/.+$")
    county_ids: List[str]
    population: Optional[int] = Field(ge=0)
    website: Optional[str]

    _url = field_validator("website")(_http_url)

    @model_validator(mode="after")
    def _consistent(self) -> "Jurisdiction":
        if self.slug != self.id.split("/")[-1]:
            raise ValueError(f"{self.id}: slug must be the last part of the id")
        if ("/" not in self.id) != (self.kind == JurisdictionKind.STATE):
            raise ValueError(f"{self.id}: only the state itself has a bare id")
        return self


class StateOfficial(_Strict):
    slug: str = Field(pattern=SLUG_PATTERN)
    name: str = Field(min_length=1)
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    aliases: List[str]
    level: GovernmentLevel
    branch: GovernmentBranch
    office: StateOfficeKind
    title: str = Field(min_length=1)
    seat: Optional[str]
    jurisdiction_id: str
    party: Optional[str]
    nonpartisan: Optional[bool]
    in_office_since: Optional[str]
    term_start: Optional[str]
    term_end: Optional[str]
    term_end_basis: Optional[Literal["source", "law"]]
    elected: Optional[bool]
    image_url: Optional[str]
    website: Optional[str]
    contact_url: Optional[str]
    email: Optional[str] = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: Optional[str]
    address: Optional[str]
    confidence: Literal["confirmed", "single_source"]
    links: List[OfficialSource]
    sources: List[OfficialSource] = Field(min_length=1)

    _urls = field_validator("image_url", "website", "contact_url")(_http_url)
    _dates = field_validator("in_office_since", "term_start", "term_end")(_iso_date)

    @model_validator(mode="after")
    def _consistent(self) -> "StateOfficial":
        if (self.term_end is None) != (self.term_end_basis is None):
            raise ValueError(f"{self.slug}: term_end and term_end_basis go together")
        dates = [value for value in (self.in_office_since, self.term_start, self.term_end) if value]
        if dates != sorted(dates):
            raise ValueError(f"{self.slug}: dates are out of order")
        if self.name in self.aliases or len(set(self.aliases)) != len(self.aliases):
            raise ValueError(f"{self.slug}: aliases repeat a name")
        return self


class OfficialsCoverage(_Strict):
    jurisdiction_id: str
    office: StateOfficeKind
    expected: Optional[int] = Field(ge=0)
    found: int = Field(ge=0)
    vacant: int = Field(ge=0)
    status: Literal["complete", "partial", "not_found", "not_started"]
    note: Optional[str]

    @model_validator(mode="after")
    def _consistent(self) -> "OfficialsCoverage":
        accounted = self.found + self.vacant
        if self.status == "complete" and (self.expected is None or accounted != self.expected):
            raise ValueError(f"{self.jurisdiction_id} {self.office.value}: complete needs every expected seat")
        if self.status in ("not_found", "not_started") and self.found:
            raise ValueError(f"{self.jurisdiction_id} {self.office.value}: {self.status} but {self.found} found")
        return self


class StateOfficialsFile(_Strict):
    schema_version: Literal["state_officials.v1"]
    state: str
    as_of: str
    jurisdictions: List[Jurisdiction]
    officials: List[StateOfficial]
    coverage: List[OfficialsCoverage]

    _dates = field_validator("as_of")(_iso_date)

    @field_validator("state")
    @classmethod
    def _state(cls, value: str) -> str:
        if value not in ALL_CODES:
            raise ValueError(f"unknown state {value!r}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "StateOfficialsFile":
        places = {place.id: place for place in self.jurisdictions}
        for label, values in (
            ("jurisdiction", [place.id for place in self.jurisdictions]),
            ("slug", [official.slug for official in self.officials]),
            ("coverage", [(row.jurisdiction_id, row.office) for row in self.coverage]),
        ):
            repeated = [str(value) for value, n in Counter(values).items() if n > 1]
            if repeated:
                raise ValueError(f"duplicate {label}: {', '.join(repeated[:5])}")
        for place in self.jurisdictions:
            if place.id.split("/")[0] != self.state.lower():
                raise ValueError(f"{place.id} is not in {self.state}")
            for county in place.county_ids:
                if county not in places or places[county].kind != JurisdictionKind.COUNTY:
                    raise ValueError(f"{place.id}: unknown county {county}")
        found = Counter((official.jurisdiction_id, official.office) for official in self.officials)
        covered = {(row.jurisdiction_id, row.office): row.found for row in self.coverage}
        if dict(found) != {key: n for key, n in covered.items() if n}:
            wrong = [str(key) for key in set(found) | set(covered) if found.get(key, 0) != covered.get(key, 0)]
            raise ValueError(f"coverage does not count the officials listed: {', '.join(sorted(wrong)[:5])}")
        for official in self.officials:
            place = places.get(official.jurisdiction_id)
            if place is None or place.kind not in LEVEL_KINDS[official.level]:
                raise ValueError(f"{official.slug}: {official.jurisdiction_id} does not fit level {official.level.value}")
            if official.term_start and official.term_start > self.as_of:
                raise ValueError(f"{official.slug}: takes office after {self.as_of}")
            if official.term_end and official.term_end < self.as_of:
                raise ValueError(f"{official.slug}: term ended before {self.as_of}")
        return self
