"""Forecast reruns on unchanged evidence may not churn the published numbers."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from pipeline_client.agent.phases.forecast import PANEL_METHOD, STABILIZED_PANEL_METHOD
from pipeline_client.agent.phases.forecast_guard import apply_stability_guard, forecast_evidence_key
from pipeline_client.agent.phases.forecast_panel import build_consensus
from pipeline_client.agent.run_audit import build_run_audit
from shared.forecast_math import cap_probability_shift, forecast_probability_shift, poll_identity, rating_band_bounds
from tests.test_forecast_panel_phase import _ctx, _fake_loop, _race


def _poll(pollster="Emerson", date="2026-09-20", d=46, r=44):
    return {
        "pollster": pollster,
        "date": date,
        "matchups": [{"candidates": ["Stefany Shaheen", "Anthony DiLorenzo"], "percentages": [d, r]}],
        "source_url": f"https://example.org/{pollster}",
    }


def _member(d):
    return {"model": f"m{d}", "party_probabilities": {"Democratic": d, "Republican": round(1 - d, 4)}, "margin_estimate": 8.0}


# --- shared.forecast_math -------------------------------------------------------------


def test_poll_identity_ignores_order_case_and_duplicates():
    a = [_poll("Emerson", "2026-09-20"), _poll("Siena", "2026-09-01")]
    b = [_poll("siena ", "2026-09-01T00:00:00Z"), _poll("EMERSON", "2026-09-20"), _poll("Emerson", "2026-09-20")]
    assert poll_identity(a) == poll_identity(b)
    assert poll_identity(a) != poll_identity(a + [_poll("Quinnipiac", "2026-09-25")])
    assert poll_identity(None) == poll_identity([]) == frozenset()


def test_cap_probability_shift_holds_the_prior_leader_within_the_band():
    capped = cap_probability_shift({"Republican": 0.58, "Democratic": 0.42}, {"Republican": 0.66, "Democratic": 0.34})
    assert capped == {"Republican": 0.62, "Democratic": 0.38}
    down = cap_probability_shift({"Democratic": 0.60, "Republican": 0.40}, {"Democratic": 0.775, "Republican": 0.225})
    assert down["Democratic"] == pytest.approx(0.64)
    # Within the band: nothing to cap.
    assert cap_probability_shift({"Democratic": 0.60, "Republican": 0.40}, {"Democratic": 0.63, "Republican": 0.37}) is None
    assert cap_probability_shift({}, {"Democratic": 0.6}) is None


def test_forecast_probability_shift_measures_the_prior_leader():
    before = {"party_probabilities": {"Republican": 0.68, "Democratic": 0.32}}
    after = {"party_probabilities": {"Republican": 0.58, "Democratic": 0.42}}
    assert forecast_probability_shift(before, after) == pytest.approx(0.10)
    assert forecast_probability_shift(None, after) is None
    assert forecast_probability_shift(
        {"win_probability": 0.6, "predicted_winner_party": "Republican"},
        {"win_probability": 0.7, "predicted_winner_party": "Republican"},
    ) == pytest.approx(0.1)


# --- apply_stability_guard ----------------------------------------------------------


def _ar02():
    race = _race()
    race["polling"] = [_poll()]
    race["forecast"] = {
        "rating": "tilt_r",
        "party_probabilities": {"Republican": 0.58, "Democratic": 0.42},
        "margin_estimate": 4.0,
    }
    return race


def test_guard_caps_churn_on_an_unchanged_poll_set_and_keeps_the_rating():
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    consensus = build_consensus([_member(0.34), _member(0.34), _member(0.30)], poll_count=1)
    assert consensus["rating"] == "lean_r"  # 66% Republican: the observed churn

    note = apply_stability_guard(consensus, baseline, evidence, race)

    assert note and "Stability guard" in note
    assert consensus["party_probabilities"]["Republican"] == pytest.approx(0.62)
    assert consensus["win_probability"] == pytest.approx(0.62)
    assert consensus["rating"] == "tilt_r"
    assert consensus["predicted_winner_party"] == "Republican"
    assert consensus["margin_estimate"] == 6.0  # held within 2 points of the baseline's 4.0


def _iso_days_ago(days):
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def test_guard_does_not_hold_an_old_baseline_on_unchanged_evidence():
    # An unpolled race's evidence key never changes, so without an age limit the
    # exact-evidence guard would hold its rating band forever.
    from pipeline_client.agent.phases.forecast_guard import STABILITY_GUARD_MAX_BASELINE_AGE_DAYS

    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    baseline["generated_at"] = _iso_days_ago(STABILITY_GUARD_MAX_BASELINE_AGE_DAYS + 1)
    consensus = build_consensus([_member(0.34), _member(0.34), _member(0.30)], poll_count=1)

    note = apply_stability_guard(consensus, baseline, forecast_evidence_key(race), race)

    assert note is None
    assert consensus["rating"] == "lean_r"
    assert consensus["party_probabilities"]["Republican"] == pytest.approx(0.66)


def test_guard_still_holds_a_fresh_baseline_on_unchanged_evidence():
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    baseline["generated_at"] = _iso_days_ago(2)
    consensus = build_consensus([_member(0.34), _member(0.34), _member(0.30)], poll_count=1)

    note = apply_stability_guard(consensus, baseline, forecast_evidence_key(race), race)

    assert note and "Stability guard" in note
    assert consensus["rating"] == "tilt_r"


@pytest.mark.parametrize("generated_at", [None, "", "not-a-date"])
def test_guard_still_holds_when_baseline_age_is_unknown(generated_at):
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    if generated_at is not None:
        baseline["generated_at"] = generated_at
    consensus = build_consensus([_member(0.34), _member(0.34), _member(0.30)], poll_count=1)

    note = apply_stability_guard(consensus, baseline, forecast_evidence_key(race), race)

    assert note and "Stability guard" in note
    assert consensus["rating"] == "tilt_r"


def test_guard_keeps_the_baseline_band_on_unchanged_evidence():
    # A capped move may not carry the rating across a band by itself.
    race = _ar02()
    race["forecast"]["party_probabilities"] = {"Republican": 0.63, "Democratic": 0.37}
    consensus = build_consensus([_member(0.25), _member(0.25), _member(0.25)], poll_count=1)
    apply_stability_guard(consensus, copy.deepcopy(race["forecast"]), forecast_evidence_key(race), race)
    assert consensus["party_probabilities"]["Republican"] == pytest.approx(0.6499)
    assert consensus["rating"] == "tilt_r"


def test_guard_stops_small_uncapped_drift_across_a_band():
    # NC-10 / MO-06: 0.93 -> 0.96 is inside the 0.04 cap but read Likely -> Safe.
    race = _ar02()
    race["forecast"]["party_probabilities"] = {"Republican": 0.93, "Democratic": 0.07}
    baseline = copy.deepcopy(race["forecast"])
    consensus = build_consensus([_member(0.04)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, forecast_evidence_key(race), race)
    assert consensus["party_probabilities"]["Republican"] == pytest.approx(0.9499)
    assert consensus["rating"] == "likely_r"


def test_rating_band_bounds():
    assert rating_band_bounds(0.97) == (0.95, 1.0)
    assert rating_band_bounds(0.93) == (0.80, 0.9499)
    assert rating_band_bounds(0.60) == (0.55, 0.6499)
    assert rating_band_bounds(0.52) == (0.0, 0.5499)


@pytest.mark.parametrize(
    "change",
    [
        # A new poll at least as favorable to the rising leader as the baseline margin
        # (a tighter one now trips the directional guard's mirror case).
        lambda race: race["polling"].append(_poll("Siena", "2026-10-01", d=42, r=50)),
        lambda race: race["candidates"].append({"name": "New Republican", "party": "Republican"}),
        lambda race: race.update({"contest_stage": "runoff"}),
    ],
)
def test_guard_stands_aside_when_evidence_changed(change):
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    change(race)
    consensus = build_consensus([_member(0.34)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, evidence, race) is None
    assert consensus["rating"] == "lean_r"


@pytest.mark.parametrize("relabel", ["Nonpartisan", "No Party Affiliation", "unaffiliated", "Independent Party"])
def test_guard_treats_unaffiliated_ballot_labels_as_the_same_roster(relabel):
    # NE-Sen: discovery relabeled Dan Osborn "Independent" -> "Nonpartisan" and the
    # guard read it as a roster change, letting the forecast drift 0.58 -> 0.64.
    race = _ar02()
    race["candidates"].append({"name": "Dan Osborn", "party": "Independent"})
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["candidates"][-1]["party"] = relabel
    consensus = build_consensus([_member(0.34)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, evidence, race)
    assert consensus["party_probabilities"]["Republican"] == pytest.approx(0.62)


@pytest.mark.parametrize("renamed", ["Tim Long", "Timothy J. Long", "TIM LONG", "Tim Long Jr."])
def test_guard_treats_a_first_name_variant_as_the_same_roster(renamed):
    # MI-Sen: discovery renamed "Timothy Long" -> "Tim Long", the guard read a new
    # roster, and a no-new-poll rerun drifted from Lean D to Tilt D.
    race = _ar02()
    race["candidates"].append({"name": "Timothy Long", "party": "U.S. Taxpayers"})
    evidence = forecast_evidence_key(race)
    race["candidates"][-1]["name"] = renamed
    assert forecast_evidence_key(race) == evidence


def test_guard_counts_two_candidates_who_share_a_surname():
    # AK-Sen lists Daniel S. Sullivan and Dan J. Sullivan; dropping one is a roster change.
    race = _ar02()
    race["candidates"] += [
        {"name": "Daniel S. Sullivan", "party": "Republican"},
        {"name": "Dan J. Sullivan", "party": "Republican"},
    ]
    evidence = forecast_evidence_key(race)
    race["candidates"].pop()
    assert forecast_evidence_key(race) != evidence


@pytest.mark.parametrize("relabel", ["Democratic-Farmer-Labor", "DFL", "Democratic-NPL", "Democratic Party"])
def test_guard_treats_a_state_affiliate_relabel_as_the_same_roster(relabel):
    # MN-Sen: discovery labels Flanagan "Democratic-Farmer-Labor" on one run and
    # "Democratic" on the next; that is not a roster change.
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["candidates"][0]["party"] = relabel
    assert forecast_evidence_key(race) == evidence
    consensus = build_consensus([_member(0.34)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, evidence, race)


def test_guard_still_sees_a_real_party_change():
    race = _ar02()
    race["candidates"].append({"name": "Dan Osborn", "party": "Independent"})
    evidence = forecast_evidence_key(race)
    race["candidates"][-1]["party"] = "Democratic"
    assert forecast_evidence_key(race) != evidence


def test_guard_ignores_an_unpolled_write_in_independent():
    # NY-21: discovery added write-in independent Christopher Schmidt, whom no poll
    # names; the guard read a new roster and an unchanged poll set drifted the
    # rating Tilt D 0.55 -> Toss-up 0.52.
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["candidates"].append({"name": "Christopher Schmidt", "party": "Independent"})
    assert forecast_evidence_key(race) == evidence
    consensus = build_consensus([_member(0.34)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, evidence, race)
    assert consensus["rating"] == "tilt_r"


def test_guard_ignores_swapped_unpolled_minor_party_candidates():
    # WY-AL: discovery added Libertarian and Constitution candidates and dropped an
    # independent, none of them named in any poll.
    race = _ar02()
    race["candidates"].append({"name": "Pat Jones", "party": "Independent"})
    evidence = forecast_evidence_key(race)
    race["candidates"].pop()
    race["candidates"] += [
        {"name": "Lee Smith", "party": "Libertarian"},
        {"name": "Sam Brown", "party": "Constitution Party"},
    ]
    assert forecast_evidence_key(race) == evidence


def test_guard_counts_a_polled_independent():
    # A serious independent who appears in a poll matchup is real roster evidence.
    race = _ar02()
    race["polling"][0]["matchups"].append(
        {"candidates": ["Stefany Shaheen", "Anthony DiLorenzo", "dan OSBORN"], "percentages": [44, 42, 8]}
    )
    evidence = forecast_evidence_key(race)
    race["candidates"].append({"name": "Dan Osborn", "party": "Independent"})
    assert forecast_evidence_key(race) != evidence


def test_guard_does_nothing_without_a_baseline_or_inside_the_band():
    race = _ar02()
    evidence = forecast_evidence_key(race)
    consensus = build_consensus([_member(0.34)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, None, evidence, race) is None
    assert apply_stability_guard(consensus, copy.deepcopy(race["forecast"]), None, race) is None
    small = build_consensus([_member(0.40)] * 3, poll_count=1)
    assert apply_stability_guard(small, copy.deepcopy(race["forecast"]), evidence, race) is None
    assert small["party_probabilities"]["Republican"] == pytest.approx(0.60)


def test_guard_skips_same_party_races():
    race = _ar02()
    consensus = {"candidate_probabilities": {"A": 0.8, "B": 0.2}, "party_probabilities": {"Republican": 1.0}}
    assert apply_stability_guard(consensus, copy.deepcopy(race["forecast"]), forecast_evidence_key(race), race) is None


# --- the phase end to end -----------------------------------------------------------


async def _run_with_baseline(race_json, fake, *, resume_partial=False):
    from unittest.mock import AsyncMock, patch

    from pipeline_client.agent.phases.forecast import run_forecast_phase

    ctx = replace(
        _ctx(race_json),
        baseline_forecast=copy.deepcopy(race_json["forecast"]),
        baseline_forecast_evidence=forecast_evidence_key(race_json),
        resume_partial=resume_partial,
    )
    with (
        patch("pipeline_client.agent.phases._agent_loop", new=fake),
        patch("pipeline_client.agent.phases.fetch_kalshi_market_signals", new=AsyncMock(return_value=[])),
    ):
        await run_forecast_phase(ctx)


@pytest.mark.asyncio
async def test_phase_publishes_the_capped_numbers_and_records_the_guard():
    race = _race()  # baseline tilt_d at 58% D, no polls; the panel median is 68% D (lean_d)
    # The guard only holds a recent baseline (the shared fixture's date ages).
    race["forecast"]["generated_at"] = _iso_days_ago(1)
    baseline = copy.deepcopy(race)
    fake, _state = _fake_loop(writer_rating="tilt_d")
    await _run_with_baseline(race, fake)

    forecast = race["forecast"]
    assert forecast["party_probabilities"]["Democratic"] == pytest.approx(0.62)
    assert forecast["rating"] == "tilt_d"
    assert forecast["method"] == STABILIZED_PANEL_METHOD
    audit = build_run_audit(baseline, race)
    assert any("Stability guard applied" in change for change in audit["forecast_changes"])


@pytest.mark.asyncio
async def test_phase_does_not_cap_a_resumed_partial_run():
    race = _race()
    fake, _state = _fake_loop(writer_rating="lean_d")
    await _run_with_baseline(race, fake, resume_partial=True)
    assert race["forecast"]["rating"] == "lean_d"
    assert race["forecast"]["method"] == PANEL_METHOD


def test_guard_ignores_a_numberless_poll_that_cleanup_will_drop():
    # NJ-02: the polling step stored a GQR entry with matchups=[] mid-run; cleanup
    # dropped it before save, but the guard had already read it as new evidence
    # and let the forecast move 0.82 -> 0.74 on an unchanged poll set.
    race = _ar02()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["polling"].append({"pollster": "GQR", "date": "2026-09-19", "matchups": [], "source_url": "https://example.org/gqr"})
    assert forecast_evidence_key(race) == evidence
    consensus = build_consensus([_member(0.34)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, evidence, race)


def test_guard_keeps_a_rating_on_the_band_edge_despite_rounding():
    # FL-25: stored Lean D at 0.65 summed to 1.0001, renormalized to 0.64994, and
    # the guard read the baseline as Tilt D and let a no-new-poll rerun fall to 0.61.
    prior = {"Democratic": 0.65, "Republican": 0.3461, "Libertarian": 0.0038, "Independent": 0.0002}
    new = {"Democratic": 0.47, "Republican": 0.51, "Libertarian": 0.02}
    capped = cap_probability_shift(prior, new, keep_band=True, prior_rating="lean_d")
    assert capped["Democratic"] == pytest.approx(0.65)
    without_rating = cap_probability_shift(prior, new, keep_band=True)
    assert without_rating["Democratic"] < 0.65


def test_guard_ignores_a_stored_rating_that_disagrees_with_its_probabilities():
    prior = {"Republican": 0.93, "Democratic": 0.07}
    capped = cap_probability_shift(prior, {"Republican": 0.96, "Democratic": 0.04}, keep_band=True, prior_rating="tilt_r")
    assert capped["Republican"] == pytest.approx(0.9499)
    wrong_party = cap_probability_shift(
        prior, {"Republican": 0.96, "Democratic": 0.04}, keep_band=True, prior_rating="likely_d"
    )
    assert wrong_party["Republican"] == pytest.approx(0.9499)


def test_stability_guard_passes_the_baseline_rating():
    race = _ar02()
    race["forecast"]["party_probabilities"] = {"Republican": 0.65, "Democratic": 0.3461, "Libertarian": 0.0040}
    race["forecast"]["rating"] = "lean_r"
    baseline = copy.deepcopy(race["forecast"])
    consensus = build_consensus([_member(0.40)] * 3, poll_count=1)
    assert apply_stability_guard(consensus, baseline, forecast_evidence_key(race), race)
    assert consensus["rating"] == "lean_r"


# --- directional guard: only polls added, all favoring the baseline leader ---------


def _ny_gov():
    # NY-Gov: Safe D, Democrat ahead in every poll including a narrow Pollfinity +3.
    race = _race()
    race["polling"] = [_poll("Quinnipiac", "2026-10-19", 54, 40), _poll("Pollfinity", "2026-10-12", 47, 44)]
    race["forecast"] = {
        "rating": "safe_d",
        "party_probabilities": {"Democratic": 0.96, "Republican": 0.04},
        "margin_estimate": 12.0,
    }
    return race


def _rerun(race, added, panel_d):
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["polling"].append(added)
    consensus = build_consensus([_member(panel_d)] * 3, poll_count=len(race["polling"]))
    return apply_stability_guard(consensus, baseline, evidence, race), consensus


def test_directional_guard_holds_the_band_when_a_new_poll_favors_the_leader_more():
    # ActiVote Hochul +18 was the only new poll, yet the panel dropped Safe D to Likely D.
    note, consensus = _rerun(_ny_gov(), _poll("ActiVote", "2026-10-23", 59, 41), 0.85)
    assert note and note.startswith("Directional guard: 1 new poll(s) all favor Democratic")
    assert consensus["party_probabilities"]["Democratic"] == pytest.approx(0.95)
    assert consensus["rating"] == "safe_d"
    assert consensus["margin_estimate"] == 10.0  # may fall at most 2 points below the baseline's 12.0


def test_directional_guard_stands_aside_when_a_new_poll_is_less_favorable():
    note, consensus = _rerun(_ny_gov(), _poll("ActiVote", "2026-10-23", 50, 44), 0.85)
    assert note is None
    assert consensus["rating"] == "likely_d"


def test_directional_guard_stands_aside_when_a_new_poll_shows_the_other_side_ahead():
    race = _ny_gov()
    del race["forecast"]["margin_estimate"]  # without a margin, a new poll need only show the leader ahead
    assert _rerun(copy.deepcopy(race), _poll("ActiVote", "2026-10-23", 52, 48), 0.85)[0]
    note, consensus = _rerun(race, _poll("ActiVote", "2026-10-23", 44, 48), 0.85)
    assert note is None
    assert consensus["rating"] == "likely_d"


def test_directional_guard_leaves_a_move_toward_the_leader_alone():
    race = _ny_gov()
    race["forecast"].update({"rating": "likely_d", "party_probabilities": {"Democratic": 0.88, "Republican": 0.12}})
    note, consensus = _rerun(race, _poll("ActiVote", "2026-10-23", 59, 41), 0.97)
    assert note is None
    assert consensus["party_probabilities"]["Democratic"] == pytest.approx(0.97)
    assert consensus["rating"] == "safe_d"


@pytest.mark.parametrize(
    "change",
    [
        lambda race: race["candidates"].append({"name": "New Republican", "party": "Republican"}),
        lambda race: race.update({"contest_stage": "runoff"}),
        lambda race: race["polling"].pop(0),  # a baseline poll dropped: not only polls added
    ],
)
def test_directional_guard_stands_aside_when_more_than_polls_changed(change):
    race = _ny_gov()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["polling"].append(_poll("ActiVote", "2026-10-23", 59, 41))
    change(race)
    consensus = build_consensus([_member(0.85)] * 3, poll_count=2)
    assert apply_stability_guard(consensus, baseline, evidence, race) is None
    assert consensus["rating"] == "likely_d"


def test_directional_guard_needs_a_new_poll_it_can_map_to_the_parties():
    unmapped = _poll("ActiVote", "2026-10-23", 59, 41)
    unmapped["matchups"][0]["candidates"] = ["Someone Else", "Another Person"]
    note, consensus = _rerun(_ny_gov(), unmapped, 0.85)
    assert note is None
    assert consensus["rating"] == "likely_d"


def test_directional_guard_skips_same_party_races():
    race = _ny_gov()
    baseline = copy.deepcopy(race["forecast"])
    evidence = forecast_evidence_key(race)
    race["polling"].append(_poll("ActiVote", "2026-10-23", 59, 41))
    consensus = {"candidate_probabilities": {"A": 0.8, "B": 0.2}, "party_probabilities": {"Democratic": 1.0}}
    assert apply_stability_guard(consensus, baseline, evidence, race) is None


def test_evidence_key_ignores_a_pollster_relabel():
    """A population or bipartisan-mark relabel is the same survey; it must not disable the guard."""
    race = _ar02()
    race["polling"] = [_poll("Emerson College", "2026-09-20")]
    before = forecast_evidence_key(race)
    race["polling"] = [_poll("Emerson College (LV)", "2026-09-20")]
    assert forecast_evidence_key(race) == before
    race["polling"] = [_poll("Emerson College", "2026-09-20"), _poll("Siena", "2026-09-25")]
    assert forecast_evidence_key(race) != before


def test_strip_bipartisan_marks_leaves_no_dangling_separator():
    from pipeline_client.agent.polling_quality import strip_bipartisan_marks

    assert strip_bipartisan_marks("Firm A (R) / (D)") == "Firm A"
    assert strip_bipartisan_marks("Firm A (D)/ (R) ") == "Firm A"
    assert strip_bipartisan_marks("Firm A (R) / Firm B (D) ") == "Firm A/Firm B"
    assert strip_bipartisan_marks("Firm A (D), Firm B (R),") == "Firm A, Firm B"
