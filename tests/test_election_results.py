"""The checks that stand between a pipeline run and a published winner."""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from pipeline_client.agent.handlers import _make_results_handlers
from pipeline_client.agent.prompts import RESULTS_USER
from pipeline_client.agent.web_tools import _fresh_reads_only, fresh_web_reads
from shared.election_results import (
    poll_close_utc,
    post_election_frozen_steps,
    result_index_entry,
    unread_counts,
    validate_race_result,
)
from shared.models import RaceResult
from shared.pipeline_config import EXPLICIT_ONLY_PIPELINE_STEPS

AFTER_CLOSE = datetime(2026, 11, 4, 12, tzinfo=timezone.utc)
RACE = {
    "id": "oh-governor-2026",
    "state": "Ohio",
    "election_date": "2026-11-03",
    "candidates": [{"name": "Ann Lee", "party": "Democratic"}, {"name": "Bob Ray", "party": "Republican"}],
}
SOURCES = [
    {"url": "https://www.cleveland.com/results", "type": "news"},
    {"url": "https://www.dispatch.com/results", "type": "news"},
]


def called(**overrides):
    return {
        "status": "called",
        "winner_name": "Ann Lee",
        "called_by": "AP",
        "called_at": "2026-11-04T03:00:00Z",
        "candidates": [{"name": "Ann Lee", "pct": 52.0, "votes": 100}, {"name": "Bob Ray", "pct": 48.0, "votes": 90}],
        "sources": SOURCES,
        "as_of": "2026-11-04T03:05:00Z",
        **overrides,
    }


def errors_for(result, previous=None, now=AFTER_CLOSE):
    return validate_race_result(result, RACE, previous=previous, now=now)


def test_a_fully_sourced_call_passes():
    assert errors_for(called()) == []


def test_nothing_is_accepted_before_polls_close():
    before = datetime(2026, 11, 3, 23, tzinfo=timezone.utc)
    assert any("do not close" in error for error in errors_for(called(), now=before))


def test_poll_close_is_the_states_last_close_and_unknown_states_wait_longest():
    # 7:30 and 8 p.m. Eastern, which is UTC-5 on Election Day.
    assert poll_close_utc("Ohio") == datetime(2026, 11, 4, 0, 30, tzinfo=timezone.utc)
    assert poll_close_utc("Florida") == datetime(2026, 11, 4, 1, tzinfo=timezone.utc)
    assert poll_close_utc("Alaska") == datetime(2026, 11, 4, 6, tzinfo=timezone.utc)
    assert poll_close_utc("Alaska") == poll_close_utc("Atlantis")


def test_a_primary_article_cannot_support_a_general_election_result():
    old = [{**SOURCES[0], "published_at": "2026-05-05T00:00:00Z"}, SOURCES[1]]
    assert any("primary" in error for error in errors_for(called(sources=old)))


def test_the_results_step_cannot_add_someone_who_is_not_on_the_roster():
    """The model's own "unlisted" flag must not get an invented name past the roster check."""
    race = {**RACE}
    record = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    rows = [*called()["candidates"], {"name": "Cal Poe", "party": "Green", "votes": 5, "pct": 0.1, "unlisted": True}]
    assert "only a hand-set result may add it" in record(called(candidates=rows))
    assert "result" not in race


def test_the_public_row_keeps_the_unlisted_mark():
    rows = [*called()["candidates"], {"name": "Cal Poe", "party": "Green", "votes": 5, "pct": 0.1, "unlisted": True}]
    entry = result_index_entry("oh-governor-2026", {**RACE, "result": called(candidates=rows)})
    assert entry["candidates"][2] == {**rows[2], "image_url": None}


def test_the_winner_must_be_on_the_roster():
    assert any("not on the race roster" in error for error in errors_for(called(winner_name="Cal Poe")))


@pytest.mark.parametrize(
    "overrides",
    [
        {"called_by": None},
        {"called_at": None},
        {"sources": SOURCES[:1]},
        {"sources": [SOURCES[0], {"url": "https://cleveland.com/other", "type": "news"}]},
    ],
)
def test_a_call_needs_a_named_caller_and_two_independent_sources(overrides):
    assert errors_for(called(**overrides))


def test_a_vote_lead_cannot_name_a_winner():
    assert any("must not name a winner" in error for error in errors_for(called(status="counting")))


def test_certification_needs_an_official_source():
    assert errors_for(called(status="certified"))
    official = [{"url": "https://www.ohiosos.gov/results", "type": "government"}]
    assert errors_for(called(status="certified", sources=official)) == []


def test_impossible_counts_are_rejected():
    rows = [{"name": "Ann Lee", "pct": 70.0}, {"name": "Bob Ray", "pct": 40.0}]
    assert any("total" in error for error in errors_for(called(candidates=rows)))


@pytest.mark.parametrize("status", ["counting", "too_close", "certified"])
@pytest.mark.parametrize("rows", [[], [{"name": "Ann Lee"}, {"name": "Bob Ray"}]])
def test_a_counted_status_other_than_called_needs_counts(status, rows):
    result = called(status=status, candidates=rows, sources=[*SOURCES, {"url": "https://ohiosos.gov/r", "type": "government"}])
    if status != "certified":
        result["winner_name"] = None
    assert any("needs votes or pct" in error for error in errors_for(result))


@pytest.mark.parametrize("rows", [None, [], [{"name": "Ann Lee"}, {"name": "Bob Ray", "votes": None, "pct": None}]])
def test_a_sourced_call_may_carry_no_counts(rows):
    # ca-house-07: pages weeks later say who won but print no counts to copy.
    result = called(candidates=rows)
    assert errors_for(result) == []
    previous = called(status="counting", winner_name=None, called_by=None, called_at=None)
    assert errors_for(result, previous=previous) == []


@pytest.mark.parametrize(
    "overrides",
    [{"called_by": None}, {"called_at": None}, {"winner_name": "Nobody"}, {"sources": SOURCES[:1]}],
)
def test_a_call_without_counts_keeps_every_other_requirement(overrides):
    assert errors_for(called(candidates=[], **overrides))


def test_counts_on_a_call_must_include_the_winners():
    errors = errors_for(called(candidates=[{"name": "Bob Ray", "pct": 48.0}]))
    assert any("The winner 'Ann Lee' needs votes or pct" in error for error in errors)


def test_unopposed_and_unreported_races_need_no_counts():
    unopposed = {**RACE, "candidates": RACE["candidates"][:1]}
    result = called(status="unopposed", candidates=[], called_by=None, called_at=None)
    assert validate_race_result(result, unopposed, now=AFTER_CLOSE) == []
    assert errors_for({"status": "not_yet_reported", "sources": []}) == []


def test_a_runoff_needs_a_later_date():
    assert errors_for(called(status="runoff_required", winner_name=None))
    ok = called(status="runoff_required", winner_name=None, runoff_date="2026-12-01")
    assert errors_for(ok) == []


@pytest.mark.parametrize(
    "change",
    [
        {"status": "counting", "winner_name": None},
        {"winner_name": "Bob Ray"},
        {"candidates": [{"name": "Ann Lee", "votes": 50}, {"name": "Bob Ray", "votes": 40}]},
    ],
)
def test_moving_backward_needs_a_correction_note(change):
    assert errors_for(called(**change), previous=called())
    assert errors_for(called(**change, correction_note="AP retracted its call"), previous=called()) == []


@pytest.mark.parametrize("status", ["counting", "called"])
def test_a_candidate_the_last_count_covered_cannot_be_dropped(status):
    # tn-house-09: the share for one candidate was rejected as unread, the model
    # kept the other row alone, and that lone row showed as the leader.
    previous = called(status="counting", winner_name=None)
    lone = called(
        status=status,
        winner_name="Ann Lee" if status == "called" else None,
        candidates=[{"name": "Ann Lee", "pct": 49.6}],
        correction_note="The earlier partial count had the order reversed.",
    )
    errors = errors_for(lone, previous=previous)
    assert any("'Bob Ray'" in error and "dropping" in error for error in errors)
    both = {**lone, "candidates": [{"name": "Ann Lee", "pct": 49.6}, {"name": "Bob Ray", "pct": 48.5}]}
    assert errors_for(both, previous=previous) == []


def test_a_first_count_or_a_report_without_counts_is_not_a_drop():
    lone = called(status="counting", winner_name=None, candidates=[{"name": "Ann Lee", "pct": 49.6}])
    assert not any("dropping" in error for error in errors_for(lone))
    unreported = {"status": "not_yet_reported", "candidates": [], "sources": []}
    assert not any("dropping" in error for error in errors_for(unreported, previous=called()))


def test_handler_never_stores_a_rejected_result():
    race = {**RACE, "candidates": list(RACE["candidates"])}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=["bad"]):
        assert handler(called()).startswith("Rejected")
    assert "result" not in race


def test_handler_output_matches_the_public_schema():
    race = {**RACE}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        assert handler(called()).startswith("Recorded")
    model = RaceResult.model_validate({**race["result"], "sources": [{**s, "last_accessed": AFTER_CLOSE} for s in SOURCES]})
    assert model.winner_party == "Democratic"
    assert race["result"]["candidates"][1]["party"] == "Republican"


def test_handler_drops_a_correction_note_when_nothing_was_recorded():
    race = {**RACE}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        handler(called(correction_note="Corrects an earlier entry"))
    assert race["result"]["correction_note"] is None


def test_handler_keeps_a_correction_note_on_a_recorded_result():
    race = {**RACE, "result": called()}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        handler(called(correction_note="AP retracted its call"))
    assert race["result"]["correction_note"] == "AP retracted its call"


def test_results_prompt_asks_for_vote_counts_and_limits_correction_notes():
    assert "give votes and pct for every candidate a source reports" in " ".join(RESULTS_USER.split()).lower()
    assert "never round, estimate or compute a count" in " ".join(RESULTS_USER.split()).lower()
    assert "if none is recorded, there is nothing to correct" in " ".join(RESULTS_USER.split())


def test_results_step_is_never_part_of_a_default_run():
    assert EXPLICIT_ONLY_PIPELINE_STEPS == {"results"}


def test_steps_freeze_only_after_this_states_polls_close(monkeypatch):
    monkeypatch.delenv("PIPELINE_ALLOW_POST_ELECTION_STEPS", raising=False)
    before = datetime(2026, 11, 3, 23, tzinfo=timezone.utc)
    assert post_election_frozen_steps(RACE, now=before) == frozenset()
    assert post_election_frozen_steps(RACE, now=AFTER_CLOSE) == {"discovery", "polling", "forecast"}
    assert post_election_frozen_steps({**RACE, "election_date": "2026-12-01"}, now=AFTER_CLOSE) == frozenset()


def test_fresh_reads_flag_resets():
    with fresh_web_reads():
        assert _fresh_reads_only.get() is True
    assert _fresh_reads_only.get() is False


def test_public_index_entry_limits_sources():
    race = {**RACE, "title": "Ohio Governor", "result": called(sources=SOURCES * 2)}
    entry = result_index_entry("oh-governor-2026", race)
    assert entry["winner_name"] == "Ann Lee"
    assert len(entry["sources"]) == 2
    assert result_index_entry("x", RACE) is None


def test_counts_must_appear_in_what_was_read():
    result = called()
    page = "Ann Lee won with 52.0% and 100 votes; Bob Ray had 48% (90 votes)."
    assert unread_counts(result, [page]) == []
    assert unread_counts(result, ["Ann Lee 55% Bob Ray 45%"]) == [
        "Ann Lee: 100 votes",
        "Ann Lee: 52%",
        "Bob Ray: 90 votes",
        "Bob Ray: 48%",
    ]
    big = called(candidates=[{"name": "Ann Lee", "votes": 180002, "pct": 56.9}])
    assert unread_counts(big, ["Letlow 180,002 (56.9 percent)"]) == []
    assert unread_counts(big, ["1180,002 votes and 156.9%"]) == ["Ann Lee: 180,002 votes", "Ann Lee: 56.9%"]


def test_handler_drops_placeholder_zero_votes():
    race = {**RACE}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    shares = called(
        status="counting",
        winner_name=None,
        pct_reporting=92.8,
        candidates=[{"name": "Ann Lee", "votes": 0, "pct": 49.5}, {"name": "Bob Ray", "votes": 0, "pct": 49.3}],
    )
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        assert handler(shares).startswith("Recorded")
    assert [row["votes"] for row in race["result"]["candidates"]] == [None, None]
    assert [row["pct"] for row in race["result"]["candidates"]] == [49.5, 49.3]

    blank = called(
        status="counting",
        winner_name=None,
        pct_reporting=33.2,
        candidates=[{"name": "Ann Lee", "votes": 0}, {"name": "Bob Ray", "votes": 0}],
    )
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        handler(blank)
    assert [row["votes"] for row in race["result"]["candidates"]] == [None, None]

    # A real zero stays: a candidate on 0% while others have votes.
    real = called(
        status="counting",
        winner_name=None,
        pct_reporting=10.0,
        candidates=[{"name": "Ann Lee", "votes": 120, "pct": 100.0}, {"name": "Bob Ray", "votes": 0, "pct": 0.0}],
    )
    with patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        handler(real)
    assert [row["votes"] for row in race["result"]["candidates"]] == [120, 0]


def test_blank_counts_fail_the_counted_status_check():
    blank = called(
        status="counting",
        winner_name=None,
        pct_reporting=33.2,
        candidates=[{"name": "Ann Lee", "votes": None}, {"name": "Bob Ray", "votes": None}],
    )
    assert any("needs votes or pct" in error for error in errors_for(blank))


def test_handler_rejects_counts_it_never_read():
    race = {**RACE}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    with fresh_web_reads() as texts, patch("pipeline_client.agent.handlers.results.validate_race_result", return_value=[]):
        texts.append("Ann Lee 55% Bob Ray 45%")
        assert "appear in no page" in handler(called())
        assert "result" not in race
        texts.append("Ann Lee 52.0% (100 votes), Bob Ray 48% (90 votes)")
        assert handler(called()).startswith("Recorded")


def test_handler_records_a_call_without_counts_but_still_rejects_unread_ones():
    race = {**RACE}
    handler = _make_results_handlers(race, lambda *_: None)["record_race_result"]
    with fresh_web_reads() as texts:
        texts.append("AP: Ann Lee wins the governor's race")
        assert "appear in no page" in handler(called())
        assert "result" not in race
        assert handler(called(candidates=[])).startswith("Recorded")
    assert race["result"]["status"] == "called"
    assert race["result"]["candidates"] == []
