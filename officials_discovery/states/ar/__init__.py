"""Arkansas: what there is to find, where it is published, and how conflicts were settled."""

from __future__ import annotations

from officials_discovery.model import Gap, Office, Source, State
from officials_discovery.states.ar import (
    assessors,
    cities,
    counties,
    courts,
    elections,
    executives,
    legislature,
    prosecutors,
    washington,
)
from officials_discovery.states.ar.resolutions import RESOLUTIONS
from officials_discovery.text import source
from shared.state_officials import GovernmentBranch as B
from shared.state_officials import GovernmentLevel as L
from shared.state_officials import StateOfficeKind as K

#: County, township and district officers' terms "shall begin on January 1 following their election".
_TERMS = source(
    "Ark. Code 21-1-102: start of officers' terms",
    "https://codes.findlaw.com/ar/title-21-public-officers-and-employees/ar-code-sect-21-1-102/",
)
#: Four years for county officers from each governor's election, two for quorum court members (Ark. Code
#: 14-14-1302). Both were elected in November 2026, so every such term, an appointee's too, ends together.
#: Prosecuting attorneys' four-year terms run with them. Change this after each of those elections.
TERM_END = "2027-01-01"
_EXECUTIVES = frozenset(office for _, office, _, _ in executives.OFFICES)
_LEGISLATURE = frozenset(legislature.SEATS)
_COUNTY = frozenset({*counties.ORDER, K.COUNTY_LEGISLATOR})
_CITY = frozenset(cities.OFFICES)


def _county(branch: B, title: str) -> Office:
    return Office(L.COUNTY, branch, title, law_term_end=TERM_END, law=_TERMS)


STATE = State(
    code="AR",
    name="Arkansas",
    offices={
        K.LIEUTENANT_GOVERNOR: Office(L.STATE, B.EXECUTIVE, "Lieutenant Governor"),
        K.ATTORNEY_GENERAL: Office(L.STATE, B.EXECUTIVE, "Attorney General"),
        K.SECRETARY_OF_STATE: Office(L.STATE, B.EXECUTIVE, "Secretary of State"),
        K.TREASURER: Office(L.STATE, B.EXECUTIVE, "Treasurer of State"),
        K.AUDITOR: Office(L.STATE, B.EXECUTIVE, "Auditor of State"),
        K.OTHER_STATE_EXECUTIVE: Office(L.STATE, B.EXECUTIVE, "Commissioner of State Lands"),
        K.STATE_SENATE: Office(L.STATE, B.LEGISLATIVE, "State Senator"),
        K.STATE_HOUSE: Office(L.STATE, B.LEGISLATIVE, "State Representative"),
        # Judges and prosecutors run in nonpartisan elections (Ark. Const. amend. 80; Ark. Code 7-10-102).
        K.SUPREME_COURT: Office(L.STATE, B.JUDICIAL, "Associate Justice", nonpartisan=True),
        K.APPEALS_COURT: Office(L.STATE, B.JUDICIAL, "Judge, Court of Appeals", nonpartisan=True),
        K.TRIAL_COURT: Office(L.STATE, B.JUDICIAL, "Circuit Judge", nonpartisan=True),
        K.LIMITED_COURT: Office(L.STATE, B.JUDICIAL, "District Judge", nonpartisan=True),
        K.PROSECUTOR: Office(L.STATE, B.EXECUTIVE, "Prosecuting Attorney", True, TERM_END, _TERMS),
        K.COUNTY_EXECUTIVE: _county(B.EXECUTIVE, "County Judge"),
        K.COUNTY_LEGISLATOR: _county(B.LEGISLATIVE, "Justice of the Peace"),
        K.SHERIFF: _county(B.EXECUTIVE, "Sheriff"),
        K.COUNTY_CLERK: _county(B.EXECUTIVE, "County Clerk"),
        K.COURT_CLERK: _county(B.JUDICIAL, "Circuit Clerk"),
        K.ASSESSOR: _county(B.EXECUTIVE, "Assessor"),
        K.COLLECTOR: _county(B.EXECUTIVE, "Collector"),
        K.COUNTY_TREASURER: _county(B.EXECUTIVE, "Treasurer"),
        K.CORONER: _county(B.EXECUTIVE, "Coroner"),
        K.SURVEYOR: _county(B.EXECUTIVE, "Surveyor"),
        # Municipal terms are two or four years and staggered: no single date holds for all.
        K.MAYOR: Office(L.MUNICIPAL, B.EXECUTIVE, "Mayor"),
        K.CITY_COUNCIL: Office(L.MUNICIPAL, B.LEGISLATIVE, "Council Member"),
        K.CITY_CLERK: Office(L.MUNICIPAL, B.EXECUTIVE, "City Clerk"),
        K.CITY_TREASURER: Office(L.MUNICIPAL, B.EXECUTIVE, "City Treasurer"),
        K.CITY_ATTORNEY: Office(L.MUNICIPAL, B.EXECUTIVE, "City Attorney"),
        # School directors run without party labels.
        K.SCHOOL_BOARD: Office(L.SCHOOL, B.LEGISLATIVE, "School Board Member", nonpartisan=True),
    },
    # For each place and office the first roster that names someone decides; later ones are checked against it.
    sources=(
        Source("executives", "Arkansas.gov elected officials", _EXECUTIVES, executives.load, official=True),
        Source("legislature", "House and Senate member lists", _LEGISLATURE, legislature.load, official=True),
        Source(
            "appellate",
            "Arkansas Judiciary, appellate courts",
            frozenset({K.SUPREME_COURT, K.APPEALS_COURT}),
            courts.load_appellate,
            official=True,
        ),
        Source(
            "circuit", "Arkansas Judiciary, circuit judges", frozenset({K.TRIAL_COURT}), courts.load_circuit, official=True
        ),
        Source(
            "district",
            "Arkansas Judiciary, district judges",
            frozenset({K.LIMITED_COURT}),
            courts.load_district,
            official=True,
        ),
        Source(
            "washington",
            "Washington County's own websites",
            _COUNTY | _CITY | {K.SCHOOL_BOARD, K.PROSECUTOR},
            washington.load,
            official=True,
        ),
        Source("prosecutors", "Arkansas Prosecuting Attorneys Association", frozenset({K.PROSECUTOR}), prosecutors.load),
        Source("counties", "Association of Arkansas Counties", _COUNTY, counties.load),
        Source("cities", "Arkansas Municipal League", _CITY, cities.load),
        Source("openstates", "Open States", _LEGISLATURE, legislature.load_openstates, role="check"),
        Source("assembly", "General Assembly list", _LEGISLATURE, legislature.load_assembly, role="check"),
        Source("ballotpedia", "Ballotpedia", _EXECUTIVES, executives.load_ballotpedia, role="check"),
        Source(
            "court-clerks",
            "Arkansas Judiciary, county offices",
            frozenset({K.COUNTY_EXECUTIVE, K.COUNTY_CLERK, K.COURT_CLERK}),
            courts.load_county_offices,
            role="check",
        ),
        Source(
            "assessors",
            "Arkansas Assessment Coordination Division",
            frozenset({K.ASSESSOR}),
            assessors.load,
            role="check",
        ),
        Source(
            "elections",
            "Secretary of State election results",
            _EXECUTIVES | _COUNTY | _CITY | {K.PROSECUTOR},
            elections.load,
            role="check",
            historical=True,
        ),
    ),
    resolutions=RESOLUTIONS,
    gaps=(
        Gap(
            "ar",
            K.CONSTABLE,
            "not_found",
            "Constables are elected by township. No free statewide list of those in office was found; "
            "the Secretary of State's results name only some contested races.",
        ),
        Gap(
            "ar",
            K.SCHOOL_BOARD,
            "not_found",
            "Only districts in Washington County are covered. The one free statewide list, the education department's "
            "My School Info, stops at the 2025-26 school year, before the spring 2026 elections.",
        ),
    ),
)
