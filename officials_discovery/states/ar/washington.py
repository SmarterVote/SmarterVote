"""Washington County and its cities and school districts, from their own websites.

The statewide directories already cover the county and its cities. These pages
add wards, districts, term ends and school boards, and are the better authority
where the two differ. Read by hand on 2026-12-22. The county, the City of
Springdale and the school districts refuse programs: their entries change only when
a person reads the page again and edits this file.
"""

from __future__ import annotations

from typing import Optional

from officials_discovery.adapters import transcribed
from officials_discovery.adapters.transcribed import Page, Seat
from officials_discovery.model import Context, Place, Roster
from shared.state_officials import StateOfficeKind as K

READ_ON = "2026-12-22"
COUNTY = "ar/washington-county"
#: Mail domains the school districts run; none is a .gov or k12 one.
MAIL_DOMAINS = ("fayar.net", "sdale.org", "pgtigers.org", "greenlandsd.com", "elkinsdistrict.org", "lincolncsd.com")


def _district(name: str, website: str, *counties: str) -> Place:
    slug = name.lower().replace(" ", "-")
    return Place(f"ar/{slug}", name, "school_district", county_ids=(COUNTY, *counties), website=website)


def _ward(name: str, ward: int, position: int, term_end: Optional[str] = None, **more: str) -> Seat:
    return Seat(name, K.CITY_COUNCIL, f"Ward {ward}, Position {position}", term_end=term_end, **more)  # type: ignore[arg-type]


def _member(name: str, seat: str, role: str = "Member", **more: object) -> Seat:
    return Seat(name, K.SCHOOL_BOARD, seat, f"School Board {role}", **more)  # type: ignore[arg-type]


def _justice(district: int, name: str, party: str) -> Seat:
    return Seat(name, K.COUNTY_LEGISLATOR, f"District {district}", party=party)


_FAYETTEVILLE = "https://www.fayetteville-ar.gov"
_R, _D = "Republican", "Democratic"

PAGES = (
    Page(
        "ar/fayetteville",
        "City of Fayetteville: City Council",
        f"{_FAYETTEVILLE}/247/City-Council",
        (
            _ward(
                "Bob Stafford",
                1,
                1,
                "2026-12-31",
                printed="Robert Stafford",
                email="bob.stafford@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/763/Ward-1-Position-1",
            ),
            _ward(
                "D'Andre Jones",
                1,
                2,
                "2028-12-31",
                email="dandre.jones@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/764/Ward-1-Position-2",
            ),
            _ward(
                "Sarah Moore",
                2,
                1,
                "2026-12-31",
                email="sarah.moore@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/765/Ward-2-Position-1",
            ),
            _ward(
                "Mike Wiederkehr",
                2,
                2,
                "2028-12-31",
                email="mike.wiederkehr@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/766/Ward-2-Position-2",
            ),
            _ward(
                "Scott Berna",
                3,
                1,
                "2026-12-31",
                email="scott.berna@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/768/Ward-3-Position-1",
            ),
            _ward(
                "Sarah Bunch",
                3,
                2,
                "2028-12-31",
                email="sarah.bunch@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/769/Ward-3-Position-2",
            ),
            _ward(
                "Teresa Turk",
                4,
                1,
                "2026-12-31",
                email="teresa.turk@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/772/Ward-4-Position-1",
            ),
            _ward(
                "Monique Jones",
                4,
                2,
                "2028-12-31",
                email="monique.jones@fayetteville-ar.gov",
                website=f"{_FAYETTEVILLE}/773/Ward-4-Position-2",
            ),
        ),
        ((K.CITY_COUNCIL, 8),),
        address="113 W. Mountain Street, Fayetteville, AR 72701",
    ),
    Page(
        "ar/fayetteville",
        "City of Fayetteville: Office of the Mayor",
        f"{_FAYETTEVILLE}/526/Mayor",
        (
            Seat(
                "Molly Rawn",
                K.MAYOR,
                email="mayorsoffice@fayetteville-ar.gov",
                phone="479-575-8330",
                website=f"{_FAYETTEVILLE}/526/Mayor",
            ),
        ),
        ((K.MAYOR, 1),),
        address="113 W. Mountain Street, Fayetteville, AR 72701",
    ),
    Page(
        "ar/fayetteville",
        "City of Fayetteville: City Clerk Treasurer",
        f"{_FAYETTEVILLE}/493/City-Clerk",
        (
            Seat(
                "Kara Paxton",
                K.CITY_CLERK,
                title="City Clerk and Treasurer",
                email="cityclerk@fayetteville-ar.gov",
                phone="479-575-8323",
                website=f"{_FAYETTEVILLE}/493/City-Clerk",
            ),
        ),
        ((K.CITY_CLERK, 1),),
        address="113 W. Mountain Street, Fayetteville, AR 72701",
    ),
    Page(
        "ar/fayetteville",
        "City of Fayetteville: City Attorney",
        f"{_FAYETTEVILLE}/492/City-Attorney",
        (
            Seat(
                "Kit Williams",
                K.CITY_ATTORNEY,
                email="city_attorney@fayetteville-ar.gov",
                phone="479-575-8313",
                website=f"{_FAYETTEVILLE}/492/City-Attorney",
            ),
        ),
        ((K.CITY_ATTORNEY, 1),),
        address="113 W. Mountain Street, Suite 302, Fayetteville, AR 72701",
    ),
    Page(
        "ar/fayetteville-school-district",
        "Fayetteville Public Schools: school board members",
        "https://district.fayar.net/o/fps/page/school-board-members",
        (
            _member("Nika Waitsman", "Zone 1", email="nika.waitsman@fayar.net"),
            _member("Tracey Pomeroy", "Zone 2", email="tracey.pomeroy@fayar.net"),
            _member("Justin Eichmann", "Zone 3", "Vice President", email="justin.eichmann@fayar.net"),
            _member("Justin Jones", "Zone 4", email="justin.jones@fayar.net"),
            _member("Tim Hudson", "Zone 5", "President", email="tim.hudson@fayar.net"),
            _member("Ivone Hudson", "At-Large, Position 1", email="ivone.hudson@fayar.net"),
            _member("Keaton Smith", "At-Large, Position 2", "Secretary/Treasurer", email="keaton.smith@fayar.net"),
        ),
        ((K.SCHOOL_BOARD, 7),),
        address="1000 West Bulldog Blvd., Fayetteville, AR 72701",
        new_place=_district("Fayetteville School District", "https://district.fayar.net"),
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/judicial-circuit-4",
        "Washington County: Prosecuting Attorney Charles Duell",
        "https://www.washingtoncountyar.gov/government/elected-officials/circuit-clerk-copy",
        # Appointed from August 4, 2026 until the winner of the March 2026 election takes over.
        (Seat("Charles Duell", K.PROSECUTOR, term_end="2026-12-31", phone="479-444-1570", elected=False),),
        ((K.PROSECUTOR, 1),),
        address="280 N. College Ave., Suite 301, Fayetteville, AR 72701",
        readable=False,
        read_on=READ_ON,
    ),
    # The county's website refuses programs, so this rests on its text as a search engine shows it.
    Page(
        COUNTY,
        "Washington County: elected officials",
        "https://www.washingtoncountyar.gov/government/elected-officials",
        (
            Seat("Patrick Deakins", K.COUNTY_EXECUTIVE, party=_R),
            Seat("Jay Cantrell", K.SHERIFF, phone="479-444-5700", party=_R),
            Seat("Becky Lewallen", K.COUNTY_CLERK, phone="479-444-1711", party=_R),
            Seat("Kyle Sylvester", K.COURT_CLERK, phone="479-444-1538", party=_R),
            Seat("Russell Hill", K.ASSESSOR, phone="479-444-1500", party=_R),
            Seat("Angela Wood", K.COLLECTOR, phone="479-444-1526", party=_R),
            Seat("Bobby Hill", K.COUNTY_TREASURER, phone="479-444-1717", party=_R),
            Seat("Roger Morris", K.CORONER, phone="479-444-1730", party=_D),
        ),
        tuple(
            (office, 1)
            for office in (
                K.COUNTY_EXECUTIVE,
                K.SHERIFF,
                K.COUNTY_CLERK,
                K.COURT_CLERK,
                K.ASSESSOR,
                K.COLLECTOR,
                K.COUNTY_TREASURER,
                K.CORONER,
            )
        ),
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        COUNTY,
        "Washington County Election Commission: offices and districts, 2025",
        "https://www.washingtoncountyar.gov/government/departments-a-e/election-commission/2023-elected-officials-and-district-maps",
        (
            _justice(1, "Bradley Bruns", _R),
            _justice(2, "David Wilson", _R),
            _justice(3, "Robert Massingill", _R),
            _justice(4, "Vladimir Lopez", _D),
            _justice(5, "Kyle Lyons", _R),
            _justice(6, "Lisa Ecke", _R),
            _justice(7, "Charles T. Dean Jr.", _R),
            _justice(8, "Shawndra Washington", _D),
            _justice(9, "Beth Coger", _D),
            _justice(10, "Robert E. Dennis", _R),
            _justice(11, "Suki Highers", _D),
            _justice(12, "Evelyn Rios Stafford", _D),
            _justice(13, "Willie Leming", _R),
            _justice(14, "Gary Ricker", _R),
            _justice(15, "Butch Pond", _R),
        ),
        ((K.COUNTY_LEGISLATOR, 15),),
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/springdale",
        "City of Springdale: City Council",
        "https://www.springdalear.gov/page/city-council",
        (
            _ward("Mike Lawson", 1, 1),
            _ward("Randall Harriman", 1, 2),
            _ward("Mike Overton", 2, 1),
            _ward("Rex Bailey", 2, 2),
            _ward("Brian Powell", 3, 1),
            _ward("Jeff Watson", 3, 2),
            _ward("Amelia Taldo", 4, 1),
            _ward("Mark Fougerousse", 4, 2),
        ),
        ((K.CITY_COUNCIL, 8),),
        address="201 Spring Street, Springdale, AR 72764",
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/springdale",
        "City of Springdale: City Attorney",
        "https://www.springdalear.gov/page/city-attorney",
        (Seat("Garrett Harlan", K.CITY_ATTORNEY, phone="479-750-8173"),),
        ((K.CITY_ATTORNEY, 1),),
        address="201 Spring Street, Springdale, AR 72764",
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/farmington",
        "City of Farmington: City Council",
        "https://www.cityoffarmington-ar.gov/city-council",
        (
            _ward("Sherry Mathews", 1, 1, "2028-12-31"),
            _ward("Hunter Carnahan", 1, 2, "2026-12-31"),
            _ward("Keith Lipford", 2, 1, "2028-12-31"),
            _ward("Bobby Morgan", 2, 2, "2026-12-31"),
            _ward("Brenda Cunningham", 3, 1, "2028-12-31"),
            _ward("Linda Bell", 3, 2, "2026-12-31"),
            _ward("Diane Bryant", 4, 1, "2028-12-31"),
            _ward("Kara Gardenhire", 4, 2, "2026-12-31"),
        ),
        ((K.CITY_COUNCIL, 8),),
        address="354 W. Main, Farmington, AR 72730",
    ),
    Page(
        "ar/greenland",
        "City of Greenland: City Council",
        "https://www.greenlandar.gov/citycouncil/",
        (
            _ward("Jaye Johnson", 1, 1),
            _ward("Bill Yoes", 1, 2),
            _ward("Travis Whisenhunt", 2, 1),
            _ward("Lisa Thornton", 2, 2),
            _ward("Chalon Ragsdale", 3, 1),
            _ward("Jermaine Petty", 3, 2),
            _ward("Carly Farinella", 4, 1),
            _ward("Rebecca Lawson", 4, 2),
        ),
        ((K.CITY_COUNCIL, 8),),
    ),
    Page(
        "ar/springdale-school-district",
        "Springdale School District: school board",
        "https://www.sdale.org/page/school-board",
        (
            _member("Nick Emerson", "Zone 1", email="schoolboard@sdale.org"),
            _member("Chad Smith", "Zone 2", email="schoolboard@sdale.org", elected=False),
            _member("Debbie Creek", "Zone 3", "President", email="schoolboard@sdale.org"),
            _member("Randy Hutchinson", "Zone 4", email="schoolboard@sdale.org"),
            _member("Eddie Ramos", "Zone 5", "Vice President", email="schoolboard@sdale.org"),
            _member("Clinton Bell", "At-Large, Position 1", "Secretary", email="schoolboard@sdale.org"),
        ),
        ((K.SCHOOL_BOARD, 7),),
        ((K.SCHOOL_BOARD, "The district lists At-Large, Position 2 as vacant."),),
        address="804 W. Johnson Ave., Springdale, AR 72764",
        new_place=_district("Springdale School District", "https://www.sdale.org", "ar/benton-county"),
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/prairie-grove-school-district",
        "Prairie Grove School District: school board",
        "https://www.pgtigers.org/page/school-board4",
        (
            _member("Ricky Carte", "At-Large, Position 1", term_end="2030-08-30", email="ricky.carte@pgtigers.org"),
            # The page prints Position 1 for two people; Carte was the candidate for it in 2025.
            _member(
                "Whitney Bryant", "At-Large", "Vice President", term_end="2032-03-16", email="whitney.bryant@pgtigers.org"
            ),
            _member("Wes Mahaffey", "At-Large, Position 3", email="wes.mahaffey@pgtigers.org"),
            _member("Bart Orr", "At-Large, Position 4", "Secretary", term_end="2030-05-15", email="bart.orr@pgtigers.org"),
            _member("Casie Ruland", "At-Large, Position 5", "President", email="casie.ruland@pgtigers.org"),
            _member("Easton Sherry", "At-Large, Position 6", term_end="2032-03-16", email="easton.sherry@pgtigers.org"),
            _member("Kim Pinkley", "At-Large, Position 7", term_end="2032-03-16", email="kim.pinkley@pgtigers.org"),
        ),
        ((K.SCHOOL_BOARD, 7),),
        address="102 E. Buchanan St., Prairie Grove, AR 72753",
        new_place=_district("Prairie Grove School District", "https://www.pgtigers.org"),
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/greenland-school-district",
        "Greenland School District: board of education",
        "https://www.greenlandsd.com/page/board-of-education",
        (
            _member("Roger Phillips", "Zone 1", elected=False, email="rphillips@greenlandsd.com"),
            _member("Debbie Groom", "Zone 2", "Secretary", email="dgroom@greenlandsd.com"),
            _member("Amber Cook", "Zone 3", "Disbursing Officer", email="acook@greenlandsd.com"),
            _member("Kayden Dennis", "Zone 4", email="gdennis@greenlandsd.com", printed="Kayden (Gus) Dennis"),
            _member("Hunter Vinson", "Zone 5", "Vice President", email="hvinson@greenlandsd.com"),
            _member("Mike Fanning", "At-Large", "President", email="mfanning@greenlandsd.com"),
            _member("James Scanlon", "At-Large", "Alternate Disbursing Officer", email="jscanlon@greenlandsd.com"),
        ),
        ((K.SCHOOL_BOARD, 7),),
        address="24 N. Main, Fayetteville, AR 72701",
        new_place=_district("Greenland School District", "https://www.greenlandsd.com"),
        readable=False,
        read_on=READ_ON,
    ),
    Page(
        "ar/elkins-school-district",
        "Elkins School District: board of directors",
        "https://www.elkinsdistrict.org/page/school-board",
        (
            _member("Gayla Stahman", "Zone 1", email="gstahman@elkinsdistrict.org"),
            _member("Michael Ferguson", "Zone 2", email="michael.ferguson@elkinsdistrict.org"),
            _member("Jeremy Bailey", "Zone 3", email="jbailey@elkinsdistrict.org"),
            _member("Jeff Barnett", "Zone 4", email="jbarnett@elkinsdistrict.org"),
            _member("Laren Vaught", "Zone 5", email="lvaught@elkinsdistrict.org"),
        ),
        ((K.SCHOOL_BOARD, 5),),
        new_place=_district("Elkins School District", "https://www.elkinsdistrict.org"),
        readable=False,
        read_on=READ_ON,
    ),
    # Zones 4 and 5 are left out: the page still gives those terms as ending in 2026, when both seats were up.
    Page(
        "ar/lincoln-consolidated-school-district",
        "Lincoln Consolidated School District: board members",
        "https://www.lincolncsd.com/page/board-members",
        (
            _member("Tera Thompson", "Zone 1", "President", email="tthompson@lincolncsd.com"),
            _member("Allie Parker", "Zone 2", email="aparker@lincolncsd.com"),
            _member("Shane Cuzick", "Zone 3", "Secretary", email="scuzick@lincolncsd.com"),
        ),
        ((K.SCHOOL_BOARD, 5),),
        address="107 E. School Street, Lincoln, AR 72744",
        new_place=_district("Lincoln Consolidated School District", "https://www.lincolncsd.com"),
        readable=False,
        read_on=READ_ON,
    ),
)

#: Districts whose present board no page we may read confirms.
UNLISTED = (
    (
        _district("Farmington School District", "https://www.farmcards.org"),
        "The district posts its board only in a portal that needs a browser. The state's 2025-26 list predates the "
        "March 2026 election, so it does not show who sits now.",
    ),
    (
        _district("West Fork School District", "https://westforkschools.org"),
        "The district's website refuses programs. The state's 2025-26 list predates the 2026 election, so it does not "
        "show who sits now.",
    ),
)


async def load(context: Context) -> Roster:
    roster = await transcribed.load(context, PAGES, MAIL_DOMAINS)
    for place, note in UNLISTED:
        roster.places.append(place)
        roster.remarks[place.id, K.SCHOOL_BOARD] = note
    roster.remarks["ar/springdale", K.CITY_COUNCIL] = (
        f"Read by hand on {READ_ON}. Rex Bailey was appointed in August 2026 to hold Ward 2, Position 2 until the winner of "
        "the special election takes the oath. The city still listed Bailey on that day."
    )
    roster.remarks[COUNTY, K.CONSTABLE] = (
        "Three constable districts. Tom G. Clowers, John M. Brooks and Kyle Woodruff were unopposed in 2024, "
        "but no official list shows who serves today."
    )
    roster.remarks[
        "ar/lincoln-consolidated-school-district", K.SCHOOL_BOARD
    ] = "Zones 4 and 5: the district's page gives both terms as ending in 2026 and has not been updated since."
    return roster
