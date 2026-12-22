"""Contract, issue scope, steps, publish gate, selection and estimates for officials research."""

import re
from pathlib import Path

import pytest

from shared.models import CanonicalIssue
from shared.official_directory import by_priority
from shared.official_estimate import estimate_batch, how_many_fit, official_models
from shared.official_queue import OfficialRunOptions
from shared.official_research import (
    ISSUE_SCOPE,
    JUDGE_OFFICES,
    OfficialAction,
    OfficialResearchDocument,
    assert_publishable,
    is_judge,
    issues_in_scope,
    issues_out_of_scope,
    normalize_official_steps,
    validate_official_slug,
)
from shared.officials import OfficialOffice
from shared.state_officials import StateOfficeKind
from tests.official_fixtures import arkansas_file, catalog_prices, real_directory

TYPES = Path(__file__).resolve().parents[1] / "web/src/lib/officials/research-types.ts"


@pytest.mark.parametrize("model", [OfficialResearchDocument, OfficialAction])
def test_fields_match_the_typescript_contract(model):
    body = re.search(rf"interface {model.__name__} \{{(.*?)\n\}}", TYPES.read_text(encoding="utf-8"), re.S).group(1)
    assert set(re.findall(r"^  (\w+)\??:", body, re.M)) == set(model.model_fields)


def test_every_office_kind_has_a_scope_and_only_judges_have_none():
    kinds = {*OfficialOffice, *StateOfficeKind}
    assert set(ISSUE_SCOPE) == kinds
    assert {kind for kind in kinds if not ISSUE_SCOPE[kind]} == JUDGE_OFFICES
    for kind in kinds:
        inside, outside = issues_in_scope(kind), issues_out_of_scope(kind)
        assert sorted([*inside, *outside]) == sorted(CanonicalIssue)


def test_named_scopes():
    assert len(issues_in_scope("us_senate")) == 12
    assert {i.value for i in issues_in_scope("assessor")} == {"Economy", "Local Issues"}
    assert CanonicalIssue.EDUCATION in issues_in_scope("school_board")
    assert CanonicalIssue.IMMIGRATION in issues_in_scope("sheriff")


def test_an_unusual_judicial_office_is_treated_as_a_judge():
    assert is_judge("other_county", "judicial") and issues_in_scope("other_county", "judicial") == []
    assert not is_judge("prosecutor", "judicial") and not is_judge("court_clerk", "judicial")


def test_steps():
    assert normalize_official_steps(["review", "issues"]) == ["identity", "issues", "review"]
    for bad in ([], None, ["issues"], ["summary", "iteration"], ["finance"]):
        with pytest.raises(ValueError):
            normalize_official_steps(bad)


@pytest.mark.parametrize("slug", ["../x", "a/b", "a\n", "", "A", "a--b", "x" * 121, None, "a.json", "%2e%2e"])
def test_bad_slugs(slug):
    with pytest.raises(ValueError):
        validate_official_slug(slug)


def publishable_draft():
    source = {"url": "https://example.org/a", "type": "website", "title": "A", "last_accessed": "2026-12-01T00:00:00Z"}
    audit = {"status": "completed", "attempts": 1, "search_calls": 2, "page_fetches": 1, "source_count": 1}
    return {
        "schema_version": "official_research.v1",
        "slug": "terry-star",
        "name": "Terry Star",
        "office_label": "Sheriff, Elm County, Arkansas",
        "updated_utc": "2026-12-01T00:00:00Z",
        "summary": "Terry Star is the sheriff.",
        "summary_sources": [source],
        "issues": {
            issue.value: {
                "issue": issue.value,
                "stance": "Signed an order.",
                "confidence": "medium",
                "sources": [source],
                "research_audit": audit,
            }
            for issue in issues_in_scope("sheriff")
        },
        "issues_not_applicable": [issue.value for issue in issues_out_of_scope("sheriff")],
        "actions": [],
        "reviews": [
            {
                "model": "m",
                "reviewed_at": "2026-12-01T00:00:00Z",
                "verdict": "approved",
                "score": 90,
                "flags": [],
                "summary": "ok",
            }
        ],
        "validation_grade": {"grade": "A", "score": 90, "passed": True, "summary": "ok"},
        "pipeline_state": {"complete": True},
        "agent_metrics": {"cost_usd": 1},
    }


def test_gate_accepts_a_reviewed_draft_without_internal_fields():
    document = assert_publishable(publishable_draft(), "terry-star")
    assert not {"pipeline_state", "agent_metrics"} & set(document.model_dump())


def _no_position(draft):
    draft["issues"]["Local Issues"].update(stance="No public position found", sources=[], research_audit=None)


@pytest.mark.parametrize(
    "break_it",
    [
        lambda d: d["pipeline_state"].update(complete=False),
        lambda d: d.update(slug="someone-else"),
        lambda d: d.update(summary=""),
        lambda d: d.update(summary_sources=[]),
        lambda d: d["issues"].pop("Local Issues"),
        lambda d: d["issues"]["Local Issues"].update(sources=[]),
        lambda d: d["issues"]["Local Issues"].update(stance="DRAFT"),
        _no_position,
        lambda d: d.update(validation_grade=None),
        lambda d: d["validation_grade"].update(passed=False),
        lambda d: d["reviews"][0]["flags"].append({"field": "summary", "concern": "wrong person", "severity": "error"}),
        lambda d: d.update(surprise=1),
    ],
)
def test_gate_refuses(break_it):
    draft = publishable_draft()
    break_it(draft)
    with pytest.raises(ValueError):
        assert_publishable(draft, "terry-star")


# -- selection ---------------------------------------------------------------


def slugs(records):
    return {record.slug for record in records}


def test_a_city_gets_everyone_who_represents_it_and_a_list_of_doubts():
    selection = real_directory().select(state="AR", municipality="Elmville", us_house_district=3)
    chosen = slugs(selection.records)
    assert {
        "mel-mayor",  # city
        "kim-board",  # its own school district
        "terry-star",  # county-wide
        "sue-five",  # only senate district there
        "pat-bench",
        "gale-attorney",
        "sam-supreme",
        "steve-womack",
        "tom-cotton",
        "john-boozman",
        "sarah-huckabee-sanders",
    } == chosen
    assert slugs(selection.possible) == {"ann-ten", "ben-eleven", "jo-peace"}
    notes = " ".join(selection.notes)
    assert "state_house: 2 districts" in notes and "named after Elmville" in notes and "county_legislator" in notes


def test_a_known_district_settles_the_doubt():
    selection = real_directory().select(state="AR", municipality="elmville", us_house_district=3, districts=["ar/house-10"])
    assert "ann-ten" in slugs(selection.records)
    assert slugs(selection.possible) == {"jo-peace"}


def test_house_member_is_not_guessed():
    selection = real_directory().select(municipality="Elmville")
    assert not any(record.office == "us_house" for record in selection.records)
    assert any("--us-house-district" in note for note in selection.notes)


def test_gaps_in_the_data_are_named():
    state = arkansas_file()
    state["officials"] = [o for o in state["officials"] if o["office"] != "school_board"]
    for row in state["coverage"]:
        if row["office"] == "school_board":
            row.update(expected=7, found=0, status="not_found", note="No list.")
    selection = real_directory([state]).select(municipality="Elmville")
    gaps = [note for note in selection.notes if note.startswith("school_board")]
    assert gaps == ["school_board: Elmville School District has 0 of 7 seats in the data (not found). No list."]


def test_a_state_court_seat_elected_by_district_is_a_doubt():
    state = arkansas_file()
    next(o for o in state["officials"] if o["slug"] == "sam-supreme")["seat"] = "District 2, Position 1"
    selection = real_directory([state]).select(municipality="Elmville")
    assert "sam-supreme" in slugs(selection.possible) and "sam-supreme" not in slugs(selection.records)


def test_a_county_gets_its_towns_and_every_district_that_reaches_it():
    selection = real_directory().select(county="elm", us_house_district=3)
    chosen = slugs(selection.records)
    assert {"mel-mayor", "ode-oak", "lee-board", "ann-ten", "ben-eleven", "jo-peace"} <= chosen
    assert not {"bo-birch", "cy-twelve"} & chosen
    assert any("may cover only part" in note for note in selection.notes)


def test_filters_combine_and_mistakes_are_errors():
    directory = real_directory()
    assert slugs(directory.select(county="Elm County", office="sheriff").records) == {"terry-star"}
    assert slugs(directory.select(place_id="ar/oakton").records) == {"ode-oak"}
    for bad in (
        {},
        {"county": "nowhere"},
        {"slugs": ["no-such-person"]},
        {"state": "AR", "us_house_district": 3},
        {"county": "elm", "municipality": "elmville"},
        {"municipality": "elmville", "districts": ["ar/house-99"]},
        {"office": "wizard"},
    ):
        with pytest.raises(ValueError):
            directory.select(**bad)


def test_duplicate_slugs_across_files_are_refused():
    state = arkansas_file()
    state["officials"][0]["slug"] = "tom-cotton"
    with pytest.raises(ValueError, match="share the slug"):
        real_directory([state])


def test_priority_puts_local_power_first():
    ordered = [record.office for record in by_priority(real_directory().select(municipality="elmville").records)]
    assert ordered[:3] == ["mayor", "sheriff", "school_board"]
    assert ordered[-1] == "supreme_court"


# -- estimates ---------------------------------------------------------------


def test_estimate_uses_the_higher_of_live_and_catalog_price():
    record = real_directory().records["terry-star"]
    model = official_models()["primary"]
    base = estimate_batch([record], ["summary"])["expected_usd"]
    row = estimate_batch([record], ["summary"], prices=catalog_prices())["officials"][0]["expected_usd"]
    dearer = catalog_prices(**{model: {"prompt": "0.00001", "completion": "0.00001"}})
    cheaper = catalog_prices(**{model: {"prompt": "0", "completion": "0"}})
    assert estimate_batch([record], ["summary"], prices=dearer)["officials"][0]["expected_usd"] > 10 * row
    assert estimate_batch([record], ["summary"], prices=cheaper)["officials"][0]["expected_usd"] == row
    assert base >= 0


def test_reused_issues_lower_the_estimate():
    record = real_directory().records["tom-cotton"]
    steps = ["issues", "review"]
    full = estimate_batch([record], steps)["officials"][0]
    reused = estimate_batch([record], steps, reused_issues={"tom-cotton": 12})["officials"][0]
    assert reused["by_step_usd"]["issues"] == 0 < full["by_step_usd"]["issues"]


def test_how_many_fit():
    assert how_many_fit([4, 4, 4], 10) == 2
    assert how_many_fit([], 10) == 0


def test_reviewers_do_not_change_with_the_research_model():
    default, strong = official_models(), official_models("premium", {"small": "openai/gpt-6.2-sol"})
    assert strong["small"] == "openai/gpt-6.2-sol" and strong["primary"] != default["primary"]
    assert {k: v for k, v in strong.items() if k.startswith("review")} == {
        k: v for k, v in default.items() if k.startswith("review")
    }
    for overrides in ({"review_claude": "openai/gpt-6.2-sol"}, {"small": "no/such-model"}):
        with pytest.raises(ValueError):
            official_models(overrides=overrides)


def test_queue_options_need_a_real_cap():
    good = {"steps": ["summary"], "max_usd": 1, "max_usd_per_official": 0.5}
    assert OfficialRunOptions(**good).steps == ["identity", "summary"]
    for change in ({"max_usd": 0}, {"max_usd": float("nan")}, {"steps": ["issues"]}, {"baseline_race_id": "../x"}):
        with pytest.raises(ValueError):
            OfficialRunOptions(**{**good, **change})
