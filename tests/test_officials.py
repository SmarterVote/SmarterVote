"""Sitting officials: contract, source parsing and merging, and the committed file. Offline."""

import copy
import json
import re

import pytest
from pydantic import ValidationError

from scripts import generate_officials as gen
from shared.officials import Official, OfficialOffice, OfficialsFile, completeness_errors

RESOLUTION = gen.Resolution("A newspaper", "https://example.org/story")


def term(kind="rep", state="OH", district=3, start="2025-01-03", end="2027-01-03", party="Democrat", **extra):
    value = {"type": kind, "state": state, "start": start, "end": end, "party": party, **extra}
    if kind == "rep":
        value["district"] = district
    return value


def person(bioguide="A000001", first="Ann", last="Example", terms=None, **names):
    title = names.pop("wikipedia", f"{first} {last}")
    return {
        "id": {"bioguide": bioguide, "wikipedia": title},
        "name": {"first": first, "last": last, "official_full": f"{first} {last}", **names},
        "terms": terms or [term()],
    }


def clerk_member(last="Example", seat=("OH", 3), party="D"):
    return {"seat": seat, "last": last, "party": party, "phone": "202-225-0000", "address": "1 Cannon House Office Building"}


def build(people, clerk, wiki, clerk_vacant=None, senate=None, wiki_senate=None, **tables):
    report = gen.Report()
    tables = {"departures": {}, "dates": {}, **tables}
    records, vacancies = gen.build_congress(
        people, (clerk, clerk_vacant or {}), senate or {}, wiki, wiki_senate or {}, report, **tables
    )
    return records, [v for v in vacancies if v["office"] == "us_house"], report


def valid_official(**changes):
    value = gen.base_record(
        "Ann Example",
        {"first": "Ann", "last": "Example"},
        gen.to_terms(person()),
        slug="ann-example",
        bioguide="A000001",
        elected=True,
        sources=[gen.source("Roster", "https://example.gov/roster")],
    )
    value.update(changes)
    return value


# --- contract ---------------------------------------------------------------


def test_valid_official_round_trips():
    record = valid_official()
    assert Official.model_validate(record).model_dump(mode="json") == record


@pytest.mark.parametrize(
    "changes",
    [
        {"sources": []},
        {"district": None},
        {"state": "XX"},
        {"state": "DC", "non_voting": True},  # DC has no district 3
        {"non_voting": True},
        {"website": "ftp://example.gov"},
        {"website": "javascript:alert(1)"},
        {"image_url": "example.gov/a.jpg"},
        {"in_office_since": "2025-02-30"},
        {"in_office_since": "2026-01-01"},  # after the current term started
        {"bioguide": None},
        {"elected": False},  # nobody is appointed to the House
        {"aliases": ["Ann Example"]},
        {"terms": []},
        {"slug": "Ann Example"},
        {"birthday": "1970-01-01"},
    ],
)
def test_contract_rejects(changes):
    with pytest.raises(ValidationError):
        Official.model_validate(valid_official(**changes))


@pytest.mark.parametrize("code", ["AS", "DC", "GU", "MP", "PR", "VI"])
def test_non_voting_seats_are_valid(code):
    terms = gen.to_terms(person(terms=[term(state=code, district=0)]))
    record = gen.base_record("Ann Example", {"first": "Ann", "last": "Example"}, terms, slug="ann-example", bioguide="A000001")
    record["sources"] = [gen.source("Roster", "https://example.gov/roster")]
    assert Official.model_validate(record).non_voting is True


def test_file_rejects_duplicate_slugs_and_people_not_in_office():
    def file(*officials, as_of="2026-12-22"):
        return {"schema_version": "officials.v1", "as_of": as_of, "vacancies": [], "officials": list(officials)}

    OfficialsFile.model_validate(file(valid_official()))
    with pytest.raises(ValidationError, match="duplicate slug"):
        OfficialsFile.model_validate(file(valid_official(), valid_official(bioguide="A000002")))
    with pytest.raises(ValidationError, match="takes office"):
        OfficialsFile.model_validate(file(valid_official(), as_of="2024-12-22"))
    with pytest.raises(ValidationError, match="term ended"):
        OfficialsFile.model_validate(file(valid_official(), as_of="2027-01-04"))


# --- helpers ----------------------------------------------------------------


def test_slug_matches_the_frontend_rules():
    assert gen.candidate_slug("José Peña") == "jose-pena"
    assert gen.candidate_slug("Søren Łukasz") == "soren-lukasz"
    assert gen.candidate_slug("Carlos A. Giménez") == "carlos-a-gimenez"


def test_every_colliding_slug_gets_its_state():
    people = [{"name": "Ann Example", "state": "OH"}, {"name": "Ann Éxample", "state": "TX"}, {"name": "Bo", "state": "TX"}]
    gen.assign_slugs(people)
    assert [p["slug"] for p in people] == ["ann-example-oh", "ann-example-tx", "bo"]
    with pytest.raises(gen.SourceProblem):
        gen.assign_slugs([{"name": "Ann", "state": "OH"}, {"name": "Ann", "state": "OH"}])


def test_party_labels():
    assert gen.party_label("Democrat") == "Democratic"
    assert gen.party_label("Democratic–Farmer–Labor") == "Democratic"
    assert gen.party_label("Democratic (DFL)") == "Democratic"
    assert gen.party_label("Repub lican") == "Republican"  # a tag inside the word
    assert gen.party_label("Independent") == "Independent"
    assert gen.party_label("New Progressive") == "New Progressive"


def test_aliases_come_only_from_the_sources():
    names = {"first": "James (Jim)", "last": "Doe", "nickname": "Jimbo", "official_full": "James Q. Doe"}
    assert gen.name_aliases("Jim Doe", names) == ["James Doe", "James Q. Doe", "Jimbo Doe"]
    assert gen.name_aliases("French Hill", {"first": "J.", "last": "Hill", "official_full": "J. French Hill"}) == [
        "J. French Hill"  # not "J. Hill"
    ]


def test_malformed_url_is_repaired_or_dropped():
    assert gen.clean_url("hhttps://fine.house.gov") == "https://fine.house.gov"
    assert gen.clean_url("mailto:a@example.gov") is None


def test_resident_commissioner_serves_four_years():
    halves = [
        term(state="PR", district=0, start="2021-01-03", end="2023-01-03"),
        term(state="PR", district=0, start="2023-01-03", end="2025-01-03"),
        term(state="PR", district=0, start="2025-01-03", end="2027-01-03"),
    ]
    built = gen.to_terms(person(terms=halves))
    assert [(item["start"], item["end"]) for item in built] == [("2021-01-03", "2025-01-03"), ("2025-01-03", "2029-01-03")]


def test_continuous_service():
    def since(*terms):
        built = gen.to_terms(person(terms=list(terms)))
        return built[gen.continuous_run(built)]["start"]

    first = term(start="2021-01-03", end="2023-01-03")
    assert since(first, term(start="2023-01-06", end="2025-01-03"), term()) == "2021-01-03"
    assert since(term(district=1, start="2023-01-03", end="2025-01-03"), term()) == "2023-01-03"  # new district
    assert since(first, term()) == "2025-01-03"  # a gap
    assert since(term(start="2023-01-03", end="2025-01-03"), term("sen", party="Democrat")) == "2025-01-03"  # new chamber


# --- parsers ----------------------------------------------------------------

CLERK_XML = """<MemberData><members>
<member><statedistrict>AQ00</statedistrict><member-info><bioguideID>R000600</bioguideID><lastname>Radewagen</lastname>
<party>R</party><state postal-code="AQ"/><office-building>CHOB</office-building><office-room>200</office-room>
<office-zip>20515</office-zip><office-zip-suffix>5201</office-zip-suffix><phone>(202) 225-8577</phone></member-info></member>
<member><statedistrict>CA34</statedistrict><member-info><bioguideID /><lastname /><party /><state postal-code="CA"/>
<footnote>Vacancy due to a resignation.</footnote></member-info></member></members></MemberData>"""


def test_parse_clerk():
    members, vacant = gen.parse_clerk(CLERK_XML)
    assert members["R000600"] == {
        "seat": ("AS", 0),
        "last": "Radewagen",
        "party": "R",
        "phone": "202-225-8577",
        "address": "200 Cannon House Office Building Washington DC 20515-5201",
    }
    assert vacant == {("CA", 34): "Vacancy due to a resignation."}


def test_parse_wikipedia_house():
    born = "<td>(<span>1970-01-01</span>) January 1, 1970</td>"
    page = f"""<table><tr><th>District</th><th>Member</th></tr>
    <tr data-mw='{{"a":"<td>x</td>"}}'><th>Ohio 3</th><td>Ann Example<sup>[1]</sup></td><td></td><td>Democratic</td>{born}
    <td></td><td></td><td>January 3, 2025</td></tr>
    <tr><th>Alaska at-large</th><td>Vacant</td></tr></table>"""
    assert gen.parse_wiki_house(page) == {
        ("OH", 3): gen.Listed("Ann Example", "Democratic", "2025-01-03"),
        ("AK", 0): None,
    }


def test_parse_wikipedia_governors():
    page = """<tr><td>New Mexico (<a>list</a>)</td><td></td>
    <th><span data-sort-value="Lujan Grisham, Michelle"><a href="https://en.wikipedia.org/wiki/Michelle_Lujan_Grisham">Michelle
    Lujan Grisham</a></span></th><td></td><td>Democratic</td><td>(1959-10-24) October 24, 1959</td><td>Congress</td>
    <td>January 1, 2019</td><td>2027 (term limits)</td><td></td></tr>"""
    listed = gen.parse_wiki_governors(page)["NM"]
    assert (listed.first, listed.last, listed.since, listed.end_year) == ("Michelle", "Lujan Grisham", "2019-01-01", 2027)


def nga_page(terms, party="Democratic"):
    return f"""<div class="hero-post__img-container"> <img src="https://www.nga.org/a.jpg" alt="x"/></div>
    <h1 class="title title--no-border">Gov. Ann Example</h1><ul><li><label class="label">Terms</label>{terms}</li>
    <li><label class="label">Party</label> {party} </li></ul><h4>Contact Information</h4><h5>Contact Information</h5>
    <p>Address</p> 1 State House<br/>Columbus, OH 43215 <p>Phone</p> 614/555-0100 <h4>Additional Information</h4>
    <a href="https://governor.example.gov/">Governor's Website</a> <h2>Search For Former Governors</h2>"""


def test_parse_nga_profile():
    profile = gen.parse_nga_profile(nga_page("January 7, 2019 - January 2, 2023<br/>January 2, 2023 - Current<br/>"))
    assert profile["terms"] == [("2019-01-07", "2023-01-02"), ("2023-01-02", None)]
    assert profile["name"] == "Ann Example"
    assert profile["phone"] == "614-555-0100"
    assert profile["address"] == "1 State House Columbus, OH 43215"
    assert profile["website"] == "https://governor.example.gov/"
    with pytest.raises(gen.SourceProblem):
        gen.parse_nga_profile(nga_page("January 7, 2019 - January 2, 2023"))


# --- merging Congress -------------------------------------------------------

SEAT = ("OH", 3)
WIKI = {SEAT: gen.Listed("Ann Example", "Democratic", "2025-01-03")}


def test_agreeing_sources_produce_a_record():
    records, vacancies, report = build([person()], {"A000001": clerk_member()}, WIKI)
    assert not report.problems and not vacancies
    assert (records[0]["party"], records[0]["elected"], records[0]["in_office_since"]) == ("Democratic", True, "2025-01-03")


def test_seat_is_vacant_when_clerk_and_wikipedia_agree():
    records, vacancies, report = build([person()], {}, {SEAT: None}, clerk_vacant={SEAT: "Resigned."})
    assert records == [] and not report.problems
    assert vacancies == [{"office": "us_house", "state": "OH", "district": 3}]


def test_unexplained_departure_stops_the_run_and_a_recorded_one_does_not():
    clerk = {"A000001": clerk_member()}
    _, _, report = build([person()], clerk, {SEAT: None})
    assert "who holds it" in report.problems[0]
    records, vacancies, report = build([person()], clerk, {SEAT: None}, departures={"A000001": RESOLUTION})
    assert records == [] and len(vacancies) == 1 and not report.problems
    # The record does nothing once the person is listed as serving.
    records, vacancies, report = build([person()], clerk, WIKI, departures={"A000001": RESOLUTION})
    assert len(records) == 1 and not vacancies and not report.problems


def test_party_and_date_disagreements_are_problems():
    _, _, report = build([person()], {"A000001": clerk_member(party="R")}, WIKI)
    assert "official roster" in report.problems[0]
    listed = gen.Listed("Ann Example", "Democratic", "2025-06-02")
    _, _, report = build([person()], {"A000001": clerk_member()}, {SEAT: listed})
    assert "in office since" in report.problems[0]
    fix = gen.Resolution("House History", "https://example.gov/history", since="2025-06-02")
    records, _, report = build([person()], {"A000001": clerk_member()}, {SEAT: listed}, dates={"A000001": fix})
    assert not report.problems
    assert records[0]["in_office_since"] == records[0]["term_start"] == "2025-06-02"
    assert "https://example.gov/history" in [s["url"] for s in records[0]["sources"]]


def test_official_roster_wins_on_office_address():
    member = person(terms=[term(address="9 Cannon House Office Building Washington DC 20515")])
    records, _, report = build([member], {"A000001": clerk_member()}, WIKI)
    assert records[0]["address"] == "1 Cannon House Office Building"
    assert any("office" in note for note in report.notes)


@pytest.mark.parametrize("how, elected", [("appointment", False), ("special-election", True), (None, True)])
def test_appointed_senator(how, elected):
    raw = term("sen", party="Independent", caucus="Democrat", start="2026-07-14")
    if how:
        raw["how"] = how
    roster = {**clerk_member(party="I"), "state": "OH", "website": None, "contact": None}
    listed = {"OH": [gen.Listed("Ann Example", "Independent", "2026-07-14")]}
    records, _, report = build([person(terms=[raw])], {}, {}, senate={"A000001": roster}, wiki_senate=listed)
    assert not report.problems
    assert (records[0]["elected"], records[0]["caucus"]) == (elected, "Democratic")


# --- merging governors ------------------------------------------------------


def governor(since="2023-01-09", end_year=2027, party="Democratic", nga_party="Democratic", terms=None, fix=None, bp=None):
    link = "https://en.wikipedia.org/wiki/Ann_Example"
    report = gen.Report()
    profile = gen.parse_nga_profile(nga_page("January 9, 2023 - Current", nga_party))
    profile["terms"] = terms or [(since, None)]
    records = gen.build_governors(
        {"OH": gen.Listed("Ann Example", party, since, link, "Ann", "Example", end_year)},
        {"OH": gen.Listed("Ann Example", party, bp or since, "https://ballotpedia.org/Ann_Example")},
        {"OH": ("https://www.nga.org/governors/ohio/", profile)},
        [],
        report,
        {"OH": fix} if fix else {},
    )
    return records[0], report


def test_governor_facts_need_two_of_three_sources():
    record, report = governor(nga_party="Republican")
    assert record["party"] == "Democratic" and report.notes and not report.problems
    _, report = governor(terms=[("2023-01-10", None)], bp="2023-01-11")
    assert "no two sources agree on in office since" in report.problems[0]


def test_governor_elected_status():
    assert governor()[0]["elected"] is True
    record, report = governor(since="2025-01-25")
    assert record["elected"] is None and "not a full term" in report.problems[0]
    fix = gen.Resolution("Biography", "https://example.org/bio", elected=False, surname="Example")
    record, report = governor(since="2025-01-25", fix=fix)
    assert record["elected"] is False and not report.problems
    # Later elected to a full term: the old record must not survive.
    assert governor(since="2025-01-25", end_year=2031, terms=[("2025-01-25", "2027-01-04"), ("2027-01-04", None)], fix=fix)[
        1
    ].problems
    # Somebody else took over: the record is about the predecessor.
    other = gen.Resolution("Biography", "https://example.org/bio", elected=False, surname="Predecessor")
    record, report = governor(fix=other)
    assert record["elected"] is True and not report.problems


def test_governor_missing_second_term_is_noticed():
    _, report = governor(since="2020-01-14", end_year=2028)
    assert report.problems
    fix = gen.Resolution("News", "https://example.org/news", term_start="2024-01-09", surname="Example")
    record, report = governor(since="2020-01-14", end_year=2028, fix=fix)
    assert not report.problems
    assert (record["in_office_since"], record["term_start"]) == ("2020-01-14", "2024-01-09")
    assert [t["end"] for t in record["terms"]] == ["2024-01-09", None]


# --- the committed file -----------------------------------------------------


@pytest.fixture(scope="module")
def committed():
    return gen.check_file()


def test_committed_file_covers_every_seat(committed):
    assert completeness_errors(committed) == []
    assert gen.main(["--check"]) == 0


def test_missing_official_is_reported(committed):
    smaller = committed.model_copy(update={"officials": committed.officials[:-1]})
    assert completeness_errors(smaller)


def test_committed_file_is_canonical(committed):
    raw = json.loads(gen.TARGET.read_text(encoding="utf-8"))
    rebuilt = gen.assemble(copy.deepcopy(raw["officials"]), copy.deepcopy(raw["vacancies"]), raw["as_of"])
    assert rebuilt.model_dump(mode="json") == raw


def test_committed_facts_are_presentable(committed):
    for official in committed.officials:
        assert official.party not in ("Democrat", "Unknown"), official.slug
        assert official.elected is not None, official.slug
        assert all(source.url.startswith("https://") for source in official.sources), official.slug
        assert official.caucus is None or official.party == "Independent", official.slug
        if official.phone:
            assert re.fullmatch(r"\d{3}-\d{3}-\d{4}", official.phone), official.slug
        if official.office != OfficialOffice.GOVERNOR:
            assert official.term_end, official.slug


def test_types_stay_in_step_with_the_frontend():
    source = (gen.TARGET.parent / "types.ts").read_text(encoding="utf-8")
    body = re.search(r"export interface Official \{(.*?)\n\}", source, re.S)[1]
    assert re.findall(r"^  (\w+):", body, re.M) == list(Official.model_fields)


def test_photo_candidates_prefer_small_official_copies():
    def candidates(office, image=None, bioguide=None, last="Example"):
        return gen.photo_candidates({"office": office, "image_url": image, "bioguide": bioguide, "last_name": last})

    big = "https://www.nga.org/wp-content/uploads/a-scaled.jpg"
    assert candidates("governor", big) == [
        "https://www.nga.org/wp-content/uploads/a-300x300.jpg",
        "https://www.nga.org/wp-content/uploads/a-150x150.jpg",
        big,
    ]
    assert candidates("governor") == []
    assert len(candidates("us_house", bioguide="A000001")) == 2
    assert all("A000001" in url for url in candidates("us_house", bioguide="A000001"))
    assert candidates("vice_president", image=big) == [big]
    # A new president must not get the previous one's portrait.
    assert candidates("president") == []
    assert candidates("president", last="Trump")
