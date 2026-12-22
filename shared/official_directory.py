"""One view of every sitting official, and the choice of whom to research.

Federal officials and governors live in ``officials.json``; state and local
officials in ``states/<code>.json``. Both become an :class:`OfficialRecord`,
which carries all the pipeline needs, so a queued job works without the files.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

from shared.config import local_paths
from shared.official_research import OfficeKind, is_judge, office_kind, validate_official_slug
from shared.officials import NON_VOTING_CODES, Official, OfficialOffice, OfficialsFile, OfficialSource
from shared.race_titles import STATE_NAMES
from shared.state_officials import Jurisdiction, JurisdictionKind, OfficialsCoverage, StateOfficial, StateOfficialsFile

LEVELS = ("federal", "state", "county", "municipal", "school")

_TERRITORY_NAMES = {
    "as": "American Samoa",
    "gu": "Guam",
    "mp": "Northern Mariana Islands",
    "pr": "Puerto Rico",
    "vi": "U.S. Virgin Islands",
}


def state_name(code: Optional[str]) -> Optional[str]:
    if not code:
        return None
    return STATE_NAMES.get(code.lower()) or _TERRITORY_NAMES.get(code.lower()) or code


class OfficialRecord(BaseModel):
    """Who is being researched. Everything here comes from the sourced directory."""

    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str = Field(min_length=1)
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    aliases: List[str]
    office: str
    #: Same wording as the site: "Sheriff, Benton County, Arkansas".
    office_label: str
    title: str
    level: Literal["federal", "state", "county", "municipal", "school"]
    branch: Literal["executive", "legislative", "judicial"]
    state: Optional[str]
    district: Optional[int]
    seat: Optional[str]
    #: Place served, e.g. "Benton County"; None for federal and statewide offices.
    place: Optional[str]
    place_kind: Optional[JurisdictionKind]
    place_id: Optional[str]
    party: Optional[str]
    in_office_since: Optional[str]
    website: Optional[str]
    place_website: Optional[str]
    references: List[OfficialSource]

    _slug = field_validator("slug")(validate_official_slug)

    @field_validator("office")
    @classmethod
    def _office(cls, value: str) -> str:
        return office_kind(value).value

    @property
    def kind(self) -> OfficeKind:
        return office_kind(self.office)

    @property
    def is_judge(self) -> bool:
        return is_judge(self.office, self.branch)

    @property
    def state_name(self) -> Optional[str]:
        return state_name(self.state)


_FEDERAL_TITLES = {
    OfficialOffice.PRESIDENT: "President of the United States",
    OfficialOffice.VICE_PRESIDENT: "Vice President of the United States",
    OfficialOffice.US_SENATE: "U.S. Senator",
    OfficialOffice.US_HOUSE: "U.S. Representative",
    OfficialOffice.GOVERNOR: "Governor",
}


def _ordinal(value: int) -> str:
    if 11 <= value % 100 <= 13:
        return f"{value}th"
    return f"{value}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(value % 10, 'th') }"


def _federal_label(official: Official) -> tuple[str, str]:
    """(title, label), worded like officeTitle and officeLabel in web/src/lib/officials/labels.ts."""
    title = _FEDERAL_TITLES[official.office]
    place = state_name(official.state)
    if place is None:
        return title, title
    if official.office == OfficialOffice.GOVERNOR:
        return title, f"{title} of {'the ' if official.state in ('MP', 'VI') else ''}{place}"
    if official.office == OfficialOffice.US_HOUSE:
        if official.state in NON_VOTING_CODES:
            title = "Resident Commissioner" if official.state == "PR" else "Delegate to the U.S. House"
        else:
            place += "'s At-Large District" if official.district == 0 else f"'s {_ordinal(official.district or 0)} District"
    return title, f"{title}, {place}"


def _unique_references(*groups: Iterable[OfficialSource]) -> List[OfficialSource]:
    seen: Dict[str, OfficialSource] = {}
    for group in groups:
        for source in group:
            seen.setdefault(source.url, source)
    return list(seen.values())


def record_from_official(official: Official) -> OfficialRecord:
    title, label = _federal_label(official)
    legislative = official.office in (OfficialOffice.US_SENATE, OfficialOffice.US_HOUSE)
    return OfficialRecord(
        slug=official.slug,
        name=official.name,
        first_name=official.first_name,
        last_name=official.last_name,
        aliases=official.aliases,
        office=official.office.value,
        office_label=label,
        title=title,
        level="state" if official.office == OfficialOffice.GOVERNOR else "federal",
        branch="legislative" if legislative else "executive",
        state=official.state,
        district=official.district,
        seat=None,
        place=None,
        place_kind=None,
        place_id=None,
        party=official.party,
        in_office_since=official.in_office_since,
        website=official.website,
        place_website=None,
        references=_unique_references(official.links, official.sources),
    )


def record_from_state_official(official: StateOfficial, place: Jurisdiction, state: str) -> OfficialRecord:
    # Worded like stateOfficeLabel in web/src/lib/officials/offices.ts.
    statewide = place.kind in (JurisdictionKind.STATE, JurisdictionKind.LEGISLATIVE_DISTRICT)
    where = state_name(state) if statewide else f"{place.name}, {state_name(state)}"
    return OfficialRecord(
        slug=official.slug,
        name=official.name,
        first_name=official.first_name,
        last_name=official.last_name,
        aliases=official.aliases,
        office=official.office.value,
        office_label=", ".join(part for part in (official.title, official.seat, where) if part),
        title=official.title,
        level=official.level.value,
        branch=official.branch.value,
        state=state,
        district=None,
        seat=official.seat,
        place=None if place.kind == JurisdictionKind.STATE else place.name,
        place_kind=place.kind,
        place_id=place.id,
        party=official.party,
        in_office_since=official.in_office_since,
        website=official.website,
        place_website=place.website,
        references=_unique_references(official.links, official.sources),
    )


def default_data_dir() -> Path:
    configured = os.getenv("OFFICIALS_DATA_DIR")
    return Path(configured) if configured else local_paths.repo_root / "web" / "src" / "lib" / "officials"


@dataclass
class Selection:
    records: List[OfficialRecord]
    #: Plain sentences on what the data could not settle.
    notes: List[str] = field(default_factory=list)
    #: People whose district reaches the county but may not cover the place asked for. Never in ``records``.
    possible: List[OfficialRecord] = field(default_factory=list)


#: Order for spending a limited budget on one area: first those with the most
#: direct power there and the least coverage elsewhere, last the best-covered.
#: Record-keeping offices come late because little is published about them.
_PRIORITY_KINDS = (
    ("mayor", "county_executive", "sheriff"),
    ("city_council", "school_board"),
    ("prosecutor", "state_senate", "state_house"),
    ("trial_court", "limited_court"),
    ("governor", "us_house", "us_senate"),
    ("county_legislator", "attorney_general", "secretary_of_state", "lieutenant_governor"),
    ("city_attorney", "assessor", "collector", "county_clerk", "county_treasurer", "treasurer", "auditor"),
    ("supreme_court", "appeals_court"),
)


def priority_of(record: OfficialRecord) -> int:
    """Rank for spending; lower goes first."""
    return next((rank for rank, kinds in enumerate(_PRIORITY_KINDS) if record.office in kinds), len(_PRIORITY_KINDS))


def by_priority(records: Iterable[OfficialRecord]) -> List[OfficialRecord]:
    return sorted(records, key=lambda record: (priority_of(record), record.office, record.slug))


@dataclass
class OfficialsDirectory:
    records: Dict[str, OfficialRecord]
    places: Dict[str, Jurisdiction]
    coverage: List[OfficialsCoverage] = field(default_factory=list)

    @classmethod
    def from_files(
        cls, federal: Optional[Dict[str, Any]] = None, states: Sequence[Dict[str, Any]] = ()
    ) -> "OfficialsDirectory":
        records: List[OfficialRecord] = []
        places: Dict[str, Jurisdiction] = {}
        coverage: List[OfficialsCoverage] = []
        if federal is not None:
            records += [record_from_official(official) for official in OfficialsFile.model_validate(federal).officials]
        for raw in states:
            parsed = StateOfficialsFile.model_validate(raw)
            local = {place.id: place for place in parsed.jurisdictions}
            places.update(local)
            coverage += parsed.coverage
            records += [
                record_from_state_official(official, local[official.jurisdiction_id], parsed.state)
                for official in parsed.officials
            ]
        by_slug: Dict[str, OfficialRecord] = {}
        for record in records:
            if record.slug in by_slug:
                raise ValueError(f"Two officials share the slug {record.slug!r}")
            by_slug[record.slug] = record
        return cls(by_slug, places, coverage)

    @classmethod
    def load(cls, data_dir: Optional[Path] = None) -> "OfficialsDirectory":
        root = data_dir or default_data_dir()
        federal = root / "officials.json"
        states = sorted((root / "states").glob("*.json")) if (root / "states").is_dir() else []
        if not federal.exists() and not states:
            raise FileNotFoundError(f"No officials data in {root}")
        return cls.from_files(
            json.loads(federal.read_text(encoding="utf-8")) if federal.exists() else None,
            [json.loads(path.read_text(encoding="utf-8")) for path in states],
        )

    # -- selection ---------------------------------------------------------

    def find_place(self, value: str, kind: JurisdictionKind, state: Optional[str]) -> Jurisdiction:
        """A county or city by id, slug or name; ValueError when none or several match."""
        wanted = value.strip().casefold()
        forms = {wanted, wanted.replace(" ", "-")}
        if kind == JurisdictionKind.COUNTY:
            forms |= {f"{form}{joiner}county" for form in (wanted,) for joiner in (" ", "-")}
        found = [
            place
            for place in self.places.values()
            if place.kind == kind
            and (state is None or place.id.split("/")[0] == state.lower())
            and forms & {place.id, place.slug, place.name.casefold()}
        ]
        if len(found) != 1:
            problem = "not in the officials data" if not found else f"ambiguous: {', '.join(p.id for p in found)}"
            raise ValueError(f"{kind.value} {value!r} is {problem}")
        return found[0]

    def representing(
        self, place: Jurisdiction, *, us_house_district: Optional[int] = None, districts: Sequence[str] = ()
    ) -> Selection:
        """Everyone who represents *place*, as far as the data shows, and what it cannot show.

        The data lists the counties a district reaches, not whether it covers all
        of them. *districts* are ids the caller knows cover the place.
        """
        state = place.id.split("/")[0].upper()
        is_county = place.kind == JurisdictionKind.COUNTY
        counties = {place.id} if is_county else set(place.county_ids)
        notes: List[str] = []
        if not is_county and not counties:
            notes.append(f"The data does not say which county {place.name} is in, so no county officials are included.")
        if len(counties) > 1:
            notes.append(f"{place.name} lies in {len(counties)} counties; officials of all of them are included.")
        for district_id in districts:
            if district_id not in self.places:
                raise ValueError(f"district {district_id!r} is not in the officials data")

        chosen = {place.id} | counties | {state.lower()} | set(districts)
        records = [record for record in self.records.values() if record.place_id in chosen]
        possible: List[OfficialRecord] = []

        # Seats of the county or the state that only some of its voters elect.
        partial = [
            r
            for r in records
            if (r.place_id in counties and not is_county and r.seat and r.office in _COUNTY_DISTRICT_OFFICES)
            or (r.place_id == state.lower() and "District" in (r.seat or ""))
        ]
        for office in sorted({record.office for record in partial}):
            notes.append(f"{office}: elected by district; the data does not say which districts cover {place.name}.")
        possible += partial
        records = [record for record in records if record not in partial]

        # Other districts that reach the county or counties, by office.
        touching: Dict[str, Dict[str, Jurisdiction]] = {}
        unmapped: Dict[str, int] = {}
        for record in self.records.values():
            other = self.places.get(record.place_id or "")
            if other is None or not other.id.startswith(f"{state.lower()}/") or other.id in chosen:
                continue
            if other.kind in (JurisdictionKind.COUNTY, JurisdictionKind.MUNICIPALITY):
                # A county's towns count as part of it; a city has no claim on its neighbours.
                if is_county and counties & set(other.county_ids):
                    records.append(record)
                continue
            if not other.county_ids:
                unmapped[record.office] = unmapped.get(record.office, 0) + 1
            elif counties & set(other.county_ids):
                touching.setdefault(record.office, {})[other.id] = other
        confirmed = {record.office for record in self.records.values() if record.place_id in set(districts)}
        for office, found in sorted(touching.items()):
            members = [r for r in self.records.values() if r.office == office and r.place_id in found]
            names = ", ".join(sorted(district.name for district in found.values()))
            if is_county:
                records += members
                if len(found) > 1:
                    notes.append(
                        f"{office}: {len(found)} districts reach {place.name}; each may cover only part of it: {names}."
                    )
                continue
            if office in confirmed:
                continue
            named = [district for district in found.values() if _same_town(district, place)]
            if len(named) == 1:
                records += [record for record in members if record.place_id == named[0].id]
                if len(found) > 1:
                    notes.append(
                        f"{office}: {named[0].name} is included because it is named after {place.name}. "
                        "Parts of the city may lie in a neighbouring district."
                    )
            elif len(found) == 1:
                records += members
                notes.append(f"{office}: {names} is included as the only district reaching {place.name}'s county.")
            else:
                possible += members
                notes.append(
                    f"{office}: {len(found)} districts reach {place.name}'s county and the data does not say which "
                    f"cover {place.name}: {names}."
                )
        for office, count in sorted(unmapped.items()):
            notes.append(f"{office}: {count} official(s) hold districts with no county listed, so they are not included.")

        records += [
            r
            for r in self.records.values()
            if r.state == state and r.office in ("us_senate", "governor") and r.place_id is None
        ]
        house = [r for r in self.records.values() if r.office == "us_house" and r.state == state]
        if us_house_district is not None:
            house = [r for r in house if r.district == us_house_district]
            if not house:
                notes.append(f"us_house: no sitting member found for {state} district {us_house_district}.")
            records += house
        elif len(house) == 1 and house[0].district == 0:
            records += house
        elif house:
            possible += house
            notes.append(
                f"us_house: the data does not map counties to U.S. House districts, so none of {state}'s {len(house)} "
                "members is included. Add --us-house-district N."
            )
        else:
            notes.append(f"us_house: no sitting member found for {state}.")
        reaching = {
            other.id
            for other in self.places.values()
            if counties & set(other.county_ids)
            and (is_county or other.kind == JurisdictionKind.JUDICIAL_DISTRICT or _same_town(other, place))
        }
        notes += [
            f"{row.office.value}: {self.places[row.jurisdiction_id].name} has {row.found} of "
            f"{row.expected or 'an unknown number of'} seats in the data ({row.status.replace('_', ' ')}). {row.note or ''}".strip()
            for row in self.coverage
            if row.status != "complete" and row.jurisdiction_id in chosen | reaching
        ]
        return Selection(_sorted(records), notes, _sorted(possible))

    def select(
        self,
        *,
        slugs: Sequence[str] = (),
        state: Optional[str] = None,
        county: Optional[str] = None,
        municipality: Optional[str] = None,
        place_id: Optional[str] = None,
        level: Optional[str] = None,
        office: Optional[str] = None,
        us_house_district: Optional[int] = None,
        districts: Sequence[str] = (),
    ) -> Selection:
        """Officials matching every filter given. A county or city means everyone who represents it."""
        if not any((slugs, state, county, municipality, place_id, level, office)):
            raise ValueError("Select by slug, state, county, municipality, place, level or office")
        if county and municipality:
            raise ValueError("Give a county or a municipality, not both")
        if (us_house_district is not None or districts) and not (county or municipality):
            raise ValueError("districts only apply with a county or municipality")
        if level is not None and level not in LEVELS:
            raise ValueError(f"unknown level {level!r}; valid levels are {list(LEVELS)}")
        if office is not None:
            office = office_kind(office).value

        if county or municipality:
            kind = JurisdictionKind.COUNTY if county else JurisdictionKind.MUNICIPALITY
            place = self.find_place(str(county or municipality), kind, state)
            selection = self.representing(place, us_house_district=us_house_district, districts=districts)
        else:
            selection = Selection(_sorted(self.records.values()))
        if slugs:
            missing = [slug for slug in map(validate_official_slug, slugs) if slug not in self.records]
            if missing:
                raise ValueError(f"No sitting official has slug {', '.join(missing)}")
        if place_id is not None and place_id not in self.places:
            raise ValueError(f"place {place_id!r} is not in the officials data")

        def wanted(record: OfficialRecord) -> bool:
            return (
                (not slugs or record.slug in slugs)
                and (place_id is None or record.place_id == place_id)
                and (state is None or record.state == state.upper())
                and (level is None or record.level == level)
                and (office is None or record.office == office)
            )

        return Selection(
            [record for record in selection.records if wanted(record)],
            selection.notes,
            [record for record in selection.possible if wanted(record)],
        )


#: County offices whose holders are usually elected by district or township.
_COUNTY_DISTRICT_OFFICES = ("county_legislator", "constable")


def _same_town(district: Jurisdiction, place: Jurisdiction) -> bool:
    """Whether a school district is plainly the town's own, such as "Fayetteville School District"."""
    town = place.name.casefold()
    name = district.name.casefold()
    return (
        district.kind == JurisdictionKind.SCHOOL_DISTRICT
        and name.startswith(f"{town} ")
        and name[len(town) :].strip()
        in (
            "school district",
            "school district no. 1",
            "public schools",
            "schools",
            "public school district",
            "city schools",
        )
    )


def _sorted(records: Iterable[OfficialRecord]) -> List[OfficialRecord]:
    unique = {record.slug: record for record in records}
    return sorted(unique.values(), key=lambda r: (LEVELS.index(r.level), r.state or "", r.office, r.slug))
