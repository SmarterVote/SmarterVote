"""State and local officials: parsers, merging, privacy and the committed file. Offline."""

import asyncio
import json
from collections import Counter

import pytest
from pydantic import ValidationError

from officials_discovery import __main__ as cli
from officials_discovery import build, privacy
from officials_discovery.adapters import openstates, tally, transcribed
from officials_discovery.fetch import Fetcher, Robots
from officials_discovery.model import (
    Context,
    Entry,
    Gap,
    Office,
    Place,
    Report,
    Resolution,
    Roster,
    Source,
    SourceProblem,
    State,
)
from officials_discovery.states.ar import (
    assessors,
    ballots,
    cities,
    counties,
    courts,
    elections,
    executives,
    legislature,
    prosecutors,
    washington,
)
from officials_discovery.text import clean_name, is_vacant, same_person, source, split_name
from shared.state_officials import GovernmentBranch, GovernmentLevel
from shared.state_officials import StateOfficeKind as K
from shared.state_officials import StateOfficialsFile

TODAY = "2026-12-22"
LISTED = source("County site", "https://example.gov/officials")
OTHER = source("Second list", "https://example.org/list")
COUNTY = "ar/pike-county"


class Pages:
    """Stands in for the Fetcher: a page's text, or a source that cannot be read."""

    def __init__(self, pages=None):
        self.pages = pages or {}

    async def get(self, url):
        if url not in self.pages:
            raise SourceProblem(f"GET {url}: HTTP 403")
        return self.pages[url]


def context(pages=None):
    return Context(Pages(pages), Report(), TODAY)


def entry(name="Ann Example", place=COUNTY, office=K.SHERIFF, listed=LISTED, **more):
    return Entry(place, office, name, source=listed, **more)


def roster(*entries, expected=None):
    return Roster(list(entries), [Place(COUNTY, "Pike County", "county")], expected=expected or {})


def make_state(*sources, resolutions=(), gaps=()):
    county = GovernmentLevel.COUNTY
    return State(
        code="AR",
        name="Arkansas",
        offices={
            K.SHERIFF: Office(county, GovernmentBranch.EXECUTIVE, "Sheriff", law_term_end="2027-01-01", law=OTHER),
            K.CORONER: Office(county, GovernmentBranch.EXECUTIVE, "Coroner"),
            K.COUNTY_LEGISLATOR: Office(county, GovernmentBranch.LEGISLATIVE, "Justice of the Peace"),
        },
        sources=sources,
        resolutions=resolutions,
        gaps=gaps,
    )


def feed(name, result, *offices, **more):
    async def load(_context):
        if isinstance(result, Exception):
            raise result
        return result

    return Source(name, name, frozenset(offices or (K.SHERIFF,)), load, **more)


def discover(state, old=None, taken=()):
    ctx = context()
    data, dead, shrunk = asyncio.run(build.discover(state, ctx, old, set(taken)))
    return data, dead, shrunk, ctx.report


# --- Names ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, name",
    [
        ("Hon. Taylor Samples", "Taylor Samples"),
        ("Judge MARY O'BRIEN-SMITH", "Mary O'Brien-Smith"),
        ("ROBERT H. MCKINNEY, JR.", "Robert H. McKinney Jr."),
        ("Daniel Montez, III", "Daniel Montez III"),
        ("MItchell Archer", "Mitchell Archer"),
        ("Ryan McDonald", "Ryan McDonald"),
    ],
)
def test_names_are_cleaned(raw, name):
    assert clean_name(raw) == name


def test_a_suffix_is_not_a_last_name():
    assert split_name("Charles T. Dean Jr.")[1].startswith("Dean")


@pytest.mark.parametrize(
    "left, right, same",
    [
        ("Bob Stafford", "Robert Stafford", True),
        ("Kristen N. Christmas", "Kristin Christmas", True),
        ("Rachelle Hipp Miller", "Rachelle Hipp", True),
        ("Lisa Brown", "George Brown", False),
        ("John Smith Jr.", "John Smith Sr.", False),
        ("Tracy Pruitt", "Tracy Rider", False),
    ],
)
def test_same_person(left, right, same):
    assert same_person(left, right) is same


def test_vacant_is_not_a_person():
    assert is_vacant("VACANT") and is_vacant("Vacancy") and not is_vacant("Ann Vance")


# --- Privacy -------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["ann@gmail.com", "ann@lawfirm.com", "not an address"])
def test_personal_mailboxes_are_dropped(value):
    report = Report()
    assert privacy.office_email(value, report) is None
    assert report.withheld == {"email": 1}


def test_office_mailboxes_are_kept():
    report = Report()
    assert privacy.office_email("Clerk@Fayetteville-AR.gov", report) == "clerk@fayetteville-ar.gov"
    assert privacy.office_email("board@fayar.net", report, ["fayar.net"]) == "board@fayar.net"
    assert privacy.office_email("board@notfayar.net", report, ["fayar.net"]) is None


def test_only_public_buildings_are_kept_as_addresses():
    report = Report()
    assert privacy.office_address("12 Oak Lane, Pike, AR 71900", report) is None
    assert privacy.office_address("P.O. Box 12, Pike County Courthouse", report) is None
    assert privacy.office_address("1 Main St., Pike County Courthouse", report) == "1 Main St., Pike County Courthouse"
    assert privacy.office_phone("501-555-0100", report, is_office=False) is None
    assert report.withheld == {"address": 2, "phone": 1}


# --- Fetching ------------------------------------------------------------------------------------


class Reply:
    def __init__(self, text, status_code=200):
        self.text, self.content, self.status_code, self.headers = text, text.encode(), status_code, {}


class Site:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    async def request(self, method, url, data=None):
        self.asked.append(url)
        return self.pages.get(url, Reply("", 404))


def test_robots_rules_are_followed():
    site = Site({"https://a.test/robots.txt": Reply("User-agent: *\nDisallow: /private")})
    with pytest.raises(SourceProblem, match="does not allow"):
        asyncio.run(Fetcher(site, min_interval=0).get("https://a.test/private/x"))
    assert site.asked == ["https://a.test/robots.txt"]


def test_a_named_crawl_delay_is_read():
    assert Robots("User-agent: *\nCrawl-delay: 20").crawl_delay == 20


def test_a_browser_challenge_is_a_refusal():
    site = Site({"https://a.test/x": Reply("<html><title>Client Challenge</title></html>")})
    with pytest.raises(SourceProblem, match="browser"):
        asyncio.run(Fetcher(site, min_interval=0).get("https://a.test/x"))


# --- Parsers -------------------------------------------------------------------------------------


def county_page(*paragraphs, people="21,000"):
    body = "".join(f"<p>{'<br>'.join(lines)}</p>" for lines in paragraphs)
    intro = f"<p>Pike County has a population of Pike County is {people}.</p>"
    return f"{intro}<div class='add-isotope'>{body}</div><sidebar></sidebar>"


def test_county_page():
    ctx = context()
    _, found = counties.parse(
        county_page(
            ["County Judge", "Ann Example", "Phone: 870-555-0101", "Address: 1 Courthouse Square, Pike, AR 71900"],
            ["Sheriff", "Bo Example", "Phone: 870-555-0102", "Address: 1 Courthouse Square, Pike, AR 71900"],
            ["Collector", "Bo Example", "Phone: 870-555-0102"],
            ["Coroner", "Cy Example", "Phone: 870-555-0199", "Address: 9 Farm Road, Pike, AR 71900"],
            ["Treasurer", "Vacant"],
            ["Justices of the Peace", "Di One, Ed Two, Jr. and Flo Three"],
        ),
        "Pike",
        ctx,
    )
    people = {(e.office, e.name): e for e in found.entries}
    sheriff = people[K.SHERIFF, "Bo Example"]
    assert sheriff.title == "Sheriff and Collector"
    assert found.expected[COUNTY, K.COLLECTOR] == 0 and "also serves" in found.remarks[COUNTY, K.COLLECTOR]
    assert found.vacancies == {(COUNTY, K.COUNTY_TREASURER): 1}
    assert [e.name for e in found.entries if e.office == K.COUNTY_LEGISLATOR] == ["Di One", "Ed Two Jr.", "Flo Three"]
    # A coroner often works from home: nothing shows that address or telephone to be an office's.
    coroner = people[K.CORONER, "Cy Example"]
    assert coroner.phone is None and coroner.address is None


@pytest.mark.parametrize("people, seats", [(19_999, 9), (20_000, 11), (50_000, 13), (199_999, 13), (200_000, 15)])
def test_quorum_court_size(people, seats):
    assert counties.quorum_court_size(people) == seats


def city_row(name, position, city="PIKE"):
    return cities.Row(city, name, position, "Pike County", "1,200", "1 Main St.", city, "71900", "870-555-0100", "")


def test_city_directory():
    rows = [
        city_row("ANN EXAMPLE", "Mayor"),
        city_row("BO EXAMPLE", "Recorder/Treasurer"),
        city_row("CY EXAMPLE", "Council Member"),
        city_row("CY EXAMPLE", "Council Member"),
        city_row("VACANT", "Council Member"),
        city_row("DI EXAMPLE", "Fire Chief"),
    ]
    found = cities.build(rows, {}, context())
    assert [(e.office, e.name) for e in found.entries] == [
        (K.MAYOR, "Ann Example"),
        (K.CITY_CLERK, "Bo Example"),
        (K.CITY_COUNCIL, "Cy Example"),
    ]
    assert found.vacancies == {("ar/pike", K.CITY_COUNCIL): 1}
    assert found.expected["ar/pike", K.CITY_TREASURER] == 0
    assert found.entries[0].address == "1 Main St., Pike, AR 71900"


def test_incomplete_city_table_is_refused():
    with pytest.raises(SourceProblem):
        cities.parse_table(json.dumps({"recordsTotal": "2", "data": [[""] * cities.COLUMNS]}))


def test_legislators_elect_and_former_members_are_not_seated():
    def row(role, name, district, seniority="4"):
        return (
            f'role="row"><td role="gridcell"> {role} <a href="/x">{name}</a></td>'
            f"<span>District:</span> {district} <span>Seniority:</span> {seniority}"
        )

    page = row("Representative", "Ann Example", 20) + row("Representative-Elect", "Bo New", 20) + row("Senator", "Cy", 18, "")
    entries, left = legislature.parse_assembly(page)
    assert [(e.name, e.place) for e in entries] == [("Ann Example", "ar/house-district-20")]
    assert left == {("ar/senate-district-18", K.STATE_SENATE)}


def test_open_states_never_gives_the_district_address():
    header = "name,current_party,current_district,current_chamber,email,image,district_address,district_voice,capitol_voice"
    row = "Ann Example,Republican,4,lower,ann@gmail.com,,12 Oak Lane,501-555-0100,"
    ctx = context()
    (person,) = openstates.parse(f"{header}\n{row}\n", "ar", ctx)
    assert (person.email, person.phone, person.address) == (None, None, None)
    assert ctx.report.withheld == {"address": 1, "phone": 1, "email": 1}


def court_page(caption, *rows):
    cells = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="view-content"><table><caption>{caption}</caption>{cells}</table></div>'


def test_circuit_judge_is_listed_once_for_all_counties():
    judge = ["Hon. Ann Example", "1 Main St.", "Pike", "71900", "870-555-0100", "", "Fourth Judicial Circuit", "Division 1"]
    page = court_page("Pike", judge)
    page += court_page("Clark", judge)
    entries, covered = courts.parse_circuit(page, context())
    assert [(e.name, e.place, e.seat) for e in entries] == [("Ann Example", "ar/judicial-circuit-4", "Division 1")]
    assert covered == {"Fourth": {"ar/pike-county", "ar/clark-county"}}


def test_district_judge_and_clerk_rows():
    judge = ["District Judge", "Hon. Ann Example", "Pike", "1 Main St.", "71900", "870-555-0100 ext. 1", "", "Division 2"]
    clerk = ["Chief Clerk", "Bo Example", "Pike", "1 Main St.", "71900", "870-555-0100", "", ""]
    (person,) = courts.parse_district([court_page("Pike", judge, clerk)], 3, context())
    assert (person.name, person.seat, person.phone) == ("Ann Example", "Division 2", "870-555-0100")


def test_prosecutor_page_layouts():
    page = (
        "<p>Show All Counties Fourth Judicial District</p><p>Ann Example</p><p>1 Courthouse Annex</p>"
        "<p>Pike, AR 71900 (870) 555-0100</p><p>Third Judicial district</p><p>Bo Example</p><p>9 Oak</p><p>(870) 555-0101</p>"
    )
    ann, bo = prosecutors.parse(page, context())
    assert (ann.name, ann.place, ann.phone) == ("Ann Example", "ar/judicial-circuit-4", "870-555-0100")
    assert "Courthouse Annex" in ann.address and bo.address is None


def test_executive_portal():
    page = "Elected Officials for the State of Arkansas"
    for heading, *_ in executives.OFFICES:
        page += f'<a href="https://x.arkansas.gov/">{heading}</a><a href="https://x.arkansas.gov/">Ann {heading[:3]}</a>'
        page += '<a href="tel:5015550100">501-555-0100</a>'
    entries = executives.parse_portal(page, context())
    assert len(entries) == 6 and entries[0].phone == "501-555-0100"


def test_assessor_list_must_be_whole():
    row = "<tr><td>Pike</td><td>Ann Example</td><td></td><td></td></tr>"
    with pytest.raises(SourceProblem, match="only 1"):
        assessors.parse(row)


def test_election_winner_needs_a_majority():
    ann, bo = tally.candidate("REP Sheriff Ann Example", "", 60), tally.candidate("DEM Bo Example", "", 40)
    assert (ann.name, ann.party) == ("Ann Example", "Republican")
    assert tally.winner((ann, bo)) is ann
    assert tally.winner((ann, bo, tally.candidate("Cy Example", "", 30))) is None


def test_2026_results_are_not_read():
    assert all(start is None or start <= "2025-01-01" for _, _, start in elections.ELECTIONS)
    assert not any("2026" in name for _, name, _ in elections.ELECTIONS)


def test_an_old_justice_result_does_not_name_a_term():
    contest = tally.Contest("Justice of the Peace District 3", {"PIKE": (tally.candidate("Ann Example", "", 9),)})
    listed = source("Arkansas Secretary of State: 2024 general election", "https://example.org/")
    (latest,) = elections.classify([contest], {}, listed, elections.LATEST)
    assert (latest.seat, latest.term_start, latest.elected) == ("District 3", "2025-01-01", True)
    assert elections.classify([contest], {}, listed, "2023-01-01") == []


# --- Rosters read by hand ------------------------------------------------------------------------


def page(**more):
    seats = (transcribed.Seat("Ann Example", K.SHERIFF), transcribed.Seat("Bo Example", K.CORONER))
    return transcribed.Page(COUNTY, "County site", "https://example.gov/officials", seats, **more)


def test_a_person_the_page_no_longer_names_is_left_out():
    ctx = context({"https://example.gov/officials": "<p>Sheriff <b>Ann</b> Example</p>"})
    found = asyncio.run(transcribed.load(ctx, [page()]))
    assert [e.name for e in found.entries] == ["Ann Example"]
    assert "no longer names Bo Example" in ctx.report.problems[0]


def test_an_unread_page_keeps_its_people_and_says_so():
    ctx = context()
    assert len(asyncio.run(transcribed.load(ctx, [page()])).entries) == 2
    assert "did not load" in ctx.report.problems[0]


def test_a_site_that_refuses_programs_is_not_asked():
    ctx = context()
    found = asyncio.run(transcribed.load(ctx, [page(readable=False, read_on=TODAY, expected=((K.SHERIFF, 1),))]))
    assert len(found.entries) == 2 and not ctx.report.problems
    assert TODAY in found.remarks[COUNTY, K.SHERIFF]
    with pytest.raises(ValueError, match="needs the date"):
        page(readable=False)


# --- Merging -------------------------------------------------------------------------------------

ONE = {(COUNTY, K.SHERIFF): 1}


def test_two_sources_confirm_and_fill():
    first = feed("first", roster(entry(), expected=ONE))
    second = feed("second", roster(entry("Ann B. Example", listed=OTHER, party="Republican")), role="check")
    data, *_ = discover(make_state(first, second))
    (person,) = data.officials
    assert (person.confidence, person.party, person.term_end, person.term_end_basis) == (
        "confirmed",
        "Republican",
        "2027-01-01",
        "law",
    )
    assert data.coverage[0].status == "complete"
    assert discover(make_state(first))[0].officials[0].confidence == "single_source"
    official = feed("first", roster(entry(), expected=ONE), official=True)
    assert discover(make_state(official))[0].officials[0].confidence == "confirmed"


def test_a_disagreement_keeps_the_first_source_and_is_reported():
    second = feed("second", roster(entry("Bo Other", listed=OTHER)), role="check")
    data, _, _, report = discover(make_state(feed("first", roster(entry(), expected=ONE)), second))
    assert [p.name for p in data.officials] == ["Ann Example"]
    assert "Bo Other" in report.disagreements[0]


def test_an_old_election_loser_is_no_disagreement():
    past = feed("past", roster(entry("Bo Other", listed=OTHER)), role="check", historical=True)
    assert not discover(make_state(feed("first", roster(entry(), expected=ONE)), past))[3].disagreements


def test_resolutions_replace_or_vacate():
    first = feed("first", roster(entry(), expected=ONE))
    changed = Resolution(COUNTY, K.SHERIFF, "Ann Example", "Bo New", OTHER, elected=False)
    (person,) = discover(make_state(first, resolutions=(changed,)))[0].officials
    assert (person.name, person.elected) == ("Bo New", False)
    first = feed("first", roster(entry(), expected=ONE))
    data = discover(make_state(first, resolutions=(Resolution(COUNTY, K.SHERIFF, "Ann Example", None, OTHER),)))[0]
    assert not data.officials and data.coverage[0].vacant == 1


def test_a_dead_source_keeps_the_committed_people():
    coroner = feed("coroner", roster(entry("Cy Example", office=K.CORONER)), K.CORONER)
    old = discover(make_state(feed("first", roster(entry(), expected=ONE)), coroner))[0].model_dump(mode="json")
    dead_first = feed("first", SourceProblem("HTTP 500"))
    data, dead, shrunk, report = discover(make_state(dead_first, coroner), old)
    assert {p.name for p in data.officials} == {"Ann Example", "Cy Example"}
    assert set(dead) == {"first"} and not shrunk and report.problems
    row = next(row for row in data.coverage if row.office == K.SHERIFF)
    assert row.status == "partial" and "Not refreshed" in row.note


def test_a_large_drop_is_reported():
    justices = [entry(f"Ann Example{letter}", office=K.COUNTY_LEGISLATOR) for letter in "abcdefghij"]
    full = feed("first", roster(*justices), K.COUNTY_LEGISLATOR)
    old = discover(make_state(full))[0].model_dump(mode="json")
    assert not discover(make_state(feed("first", roster(*justices[:9]), K.COUNTY_LEGISLATOR)), old)[2]
    assert discover(make_state(feed("first", roster(*justices[:8]), K.COUNTY_LEGISLATOR)), old)[2]


def test_a_large_drop_is_not_written(tmp_path, monkeypatch, capsys):
    justices = [entry(f"Ann Example{letter}", office=K.COUNTY_LEGISLATOR) for letter in "abcdefghij"]
    path = tmp_path / "ar.json"
    full = discover(make_state(feed("first", roster(*justices), K.COUNTY_LEGISLATOR)))[0]
    path.write_text(json.dumps(full.model_dump(mode="json")))
    before = path.read_text()
    monkeypatch.setattr(cli, "target", lambda code: path)
    monkeypatch.setattr(cli, "prettier_json", lambda data, target: json.dumps(data))
    fewer = make_state(feed("first", roster(*justices[:5]), K.COUNTY_LEGISLATOR))
    assert asyncio.run(cli.run(fewer, None, False)) == 1
    assert path.read_text() == before and "Not written" in capsys.readouterr().err
    assert asyncio.run(cli.run(fewer, None, True)) == 0
    assert path.read_text() != before


def test_slugs_do_not_depend_on_order_and_stay():
    both = [entry(), entry(office=K.CORONER)]
    names = []
    for people in (both, both[::-1]):
        data = discover(make_state(feed("first", roster(*people), K.SHERIFF, K.CORONER)))[0]
        names.append({p.office: p.slug for p in data.officials})
    assert (
        names[0]
        == names[1]
        == {
            K.SHERIFF: "ann-example-pike-county-sheriff-ar",
            K.CORONER: "ann-example-pike-county-coroner-ar",
        }
    )
    alone = discover(make_state(feed("first", roster(both[0]))))[0]
    assert alone.officials[0].slug == "ann-example-pike-county-ar"
    later = discover(make_state(feed("first", roster(*both), K.SHERIFF, K.CORONER)), alone.model_dump(mode="json"))[0]
    assert {p.office: p.slug for p in later.officials} == {
        K.SHERIFF: "ann-example-pike-county-ar",
        K.CORONER: "ann-example-pike-county-coroner-ar",
    }


def test_a_slug_of_a_federal_official_is_avoided():
    data = discover(make_state(feed("first", roster(entry()))), taken={"ann-example-pike-county-ar"})[0]
    assert data.officials[0].slug == "ann-example-pike-county-sheriff-ar"


def test_a_gap_gets_a_coverage_row():
    gap = Gap(COUNTY, K.CORONER, "not_found", "No list.")
    data = discover(make_state(feed("first", roster(entry())), gaps=(gap,)))[0]
    assert {row.office: row.status for row in data.coverage}[K.CORONER] == "not_found"


# --- The committed file --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def raw():
    return json.loads(cli.target("ar").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def ar(raw):
    return StateOfficialsFile.model_validate(raw)


def test_contract_refuses_someone_not_yet_in_office(raw):
    data = {**raw, "officials": [dict(p) for p in raw["officials"]]}
    data["officials"][0].update(term_start="2027-01-01", term_end=None, term_end_basis=None, in_office_since=None)
    with pytest.raises(ValidationError, match="takes office after"):
        StateOfficialsFile.model_validate(data)


def test_slugs_are_unique_across_both_files(ar):
    slugs = [person.slug for person in ar.officials]
    assert len(set(slugs)) == len(slugs)
    assert not set(slugs) & cli.federal_slugs()
    assert all(slug.endswith("-ar") for slug in slugs)


def test_whole_offices(ar):
    counts = Counter(person.office for person in ar.officials)
    rows = {office: [row for row in ar.coverage if row.office == office] for office in K}
    assert counts[K.STATE_HOUSE] + sum(row.vacant for row in rows[K.STATE_HOUSE]) == 100
    assert counts[K.STATE_SENATE] + sum(row.vacant for row in rows[K.STATE_SENATE]) == 35
    assert (counts[K.SUPREME_COURT], counts[K.APPEALS_COURT], counts[K.PROSECUTOR]) == (7, 12, 28)
    assert len([place for place in ar.jurisdictions if place.kind == "county"]) == 75
    for office in (K.COUNTY_EXECUTIVE, K.SHERIFF, K.COUNTY_CLERK, K.ASSESSOR):
        assert len(rows[office]) == 75


def test_committed_contacts_belong_to_offices(ar):
    bodies = {*legislature.MAIL_DOMAINS, *washington.MAIL_DOMAINS}
    for person in ar.officials:
        if person.email:
            assert privacy.office_email(person.email, Report(), bodies) == person.email, person.slug
        if person.address:
            assert not privacy.is_box(person.address), person.slug
        if person.office in (K.COUNTY_LEGISLATOR, K.SCHOOL_BOARD):
            assert person.phone is None, person.slug
        if person.office == K.COUNTY_LEGISLATOR:
            assert person.address is None and person.email is None, person.slug


def test_parties(ar):
    judicial = {K.SUPREME_COURT, K.APPEALS_COURT, K.TRIAL_COURT, K.LIMITED_COURT, K.PROSECUTOR, K.SCHOOL_BOARD}
    assert not [p.slug for p in ar.officials if p.party and (p.nonpartisan or p.office in judicial)]


def test_names_are_people(ar):
    assert not [p.name for p in ar.officials if is_vacant(p.name) or p.name.isupper() or clean_name(p.name) != p.name]


def test_fayetteville(ar):
    """Everyone the city, school district and county elect for Fayetteville."""
    held = Counter((p.jurisdiction_id, p.office) for p in ar.officials)
    assert held["ar/fayetteville", K.CITY_COUNCIL] == 8
    assert {p.seat for p in ar.officials if p.jurisdiction_id == "ar/fayetteville" and p.office == K.CITY_COUNCIL} == {
        f"Ward {ward}, Position {position}" for ward in range(1, 5) for position in (1, 2)
    }
    for office in (K.MAYOR, K.CITY_CLERK, K.CITY_ATTORNEY):
        assert held["ar/fayetteville", office] == 1
    assert held["ar/fayetteville-school-district", K.SCHOOL_BOARD] == 7
    assert held["ar/washington-county", K.COUNTY_LEGISLATOR] == 15
    covering = {p.id for p in ar.jurisdictions if "ar/washington-county" in p.county_ids}
    assert {"ar/judicial-circuit-4", "ar/district-court-3", "ar/senate-district-30", "ar/house-district-21"} <= covering


def test_ballot_years_keep_only_what_settles_a_cycle():
    def on_ballot(title):
        return tally.Contest(title, {"BENTON": (tally.Candidate("Pat Placeholder", None, 1),)})

    places = [
        {"id": "ar/benton-county", "name": "Benton County", "kind": "county", "county_ids": [], "population": 1},
        *(
            {
                "id": f"ar/{name.lower()}",
                "name": name,
                "kind": "municipality",
                "county_ids": ["ar/benton-county"],
                "population": size,
            }
            for name, size in (("Alpha", 60_000), ("Beta", 900), ("Gamma", 900), ("Delta", 900))
        ),
    ]
    contests = {
        2022: [on_ballot(f"CITY MAYOR {name}") for name in ("BETA", "GAMMA")] + [on_ballot("State Senate District 02")],
        2024: [on_ballot(f"CITY MAYOR {name}") for name in ("ALPHA", "GAMMA", "DELTA")]
        + [on_ballot("State Senate District 01")],
    }
    found = ballots.ballot_years(contests, places)
    # Gamma was on both ballots and Delta is small, so either 2024 contest may have filled a vacancy.
    assert found["mayor"] == {"ar/alpha": 2024, "ar/beta": 2022}
    assert found["state_senate_2024"] == [1]
