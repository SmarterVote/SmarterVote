"""Guards that keep a rerun from moving the forecast when its evidence did not move."""

import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from shared.forecast_math import (
    RATING_HYSTERESIS,
    STABILITY_MAX_SHIFT,
    cap_probability_shift,
    leading_party,
    normalize_party_label,
    normalize_probabilities,
    poll_identity,
    rating_for,
    rating_with_hysteresis,
)

from ..polling_quality import normalize_pollster_name, same_survey_key
from ..roster import NAME_SUFFIXES
from .forecast_facts import active_candidates, name_key, non_negative

#: Companion cap on the margin, in points, when the stability guard applies.
STABILITY_MAX_MARGIN_SHIFT = 2.0
#: The evidence key ignores markets and the calendar, so without this limit the guard would freeze the rating of a race
#: that is never polled.
STABILITY_GUARD_MAX_BASELINE_AGE_DAYS = 14

_MAJOR_PARTIES = frozenset({"Democratic", "Republican"})
#: Ballot labels for a candidate with no party; re-verification swaps them without the field changing.
_UNAFFILIATED_LABELS = frozenset(
    {
        "independent",
        "nonpartisan",
        "non-partisan",
        "unaffiliated",
        "no party",
        "no party affiliation",
        "no party preference",
        "no political party",
        "npa",
    }
)


def _poll_set_identity(polls: Any) -> frozenset:
    """``poll_identity`` over normalized pollster names, so a relabel does not read as a new poll."""
    normalized = []
    for poll in polls if isinstance(polls, list) else []:
        if isinstance(poll, dict):
            key = same_survey_key(poll)
            poll = dict(poll, pollster=key[0] if key else normalize_pollster_name(poll.get("pollster")))
        normalized.append(poll)
    return poll_identity(normalized)


def forecast_evidence_key(race_json: Dict[str, Any]) -> tuple:
    """What can legitimately move a forecast: the poll set, the roster and the contest stage.

    Market prices are left out: they tick continuously, so the guard would never apply.
    """
    polls = _usable_polls(race_json.get("polling"))
    polled = _polled_surnames(polls)
    roster = tuple(
        sorted(
            (surname, party)
            for candidate in active_candidates(race_json)
            for surname, party in [(_evidence_surname(candidate.get("name")), _evidence_party(candidate.get("party")))]
            if party in _MAJOR_PARTIES or surname in polled
        )
    )
    return (_poll_set_identity(polls), roster, str(race_json.get("contest_stage") or ""))


def _polled_surnames(polls: list) -> set:
    """Surnames in any poll matchup. Only polled minor-party candidates count toward the guard's roster, because
    re-verification adds and drops the others.
    """
    return {
        _evidence_surname(name)
        for poll in polls
        if isinstance(poll, dict) and isinstance(poll.get("matchups"), list)
        for matchup in poll["matchups"]
        if isinstance(matchup, dict)
        for name in (matchup.get("candidates") or [])
        if str(name or "").strip()
    }


def _evidence_surname(name: Any) -> str:
    """Surname for the guard's roster identity, so a nickname is not a new candidate."""
    tokens = [token for token in re.findall(r"[^\W\d_]+", name_key(name)) if token not in NAME_SUFFIXES]
    return tokens[-1] if tokens else name_key(name)


def _usable_polls(polls: Any) -> list:
    """Polls that ``shared.race_cleanup`` will keep: at least one matchup naming two candidates."""
    return [
        poll
        for poll in (polls if isinstance(polls, list) else [])
        if not isinstance(poll, dict)
        or not isinstance(poll.get("matchups"), list)
        or any(
            isinstance(matchup, dict)
            and len([name for name in (matchup.get("candidates") or []) if str(name or "").strip()]) >= 2
            for matchup in poll["matchups"]
        )
    ]


def _evidence_party(label: Any) -> str:
    party = normalize_party_label(label)
    return "Independent" if party.casefold() in _UNAFFILIATED_LABELS else party


def _baseline_older_than_guard_limit(baseline_forecast: Dict[str, Any]) -> bool:
    """True when the baseline's ``generated_at`` is past the age limit; an unknown age keeps the guard on."""
    raw = baseline_forecast.get("generated_at")
    if isinstance(raw, datetime):
        generated = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            generated = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return False
    else:
        return False
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    age_days = (datetime.now(timezone.utc) - generated).total_seconds() / 86400
    return age_days > STABILITY_GUARD_MAX_BASELINE_AGE_DAYS


def apply_stability_guard(
    consensus: Dict[str, Any],
    baseline_forecast: Optional[Dict[str, Any]],
    baseline_evidence: Any,
    race_json: Dict[str, Any],
) -> Optional[str]:
    """Cap the consensus's move from the baseline forecast when the evidence is unchanged.

    The leader's probability may move at most ``STABILITY_MAX_SHIFT`` and stays in the baseline's rating band, unless
    the baseline is older than ``STABILITY_GUARD_MAX_BASELINE_AGE_DAYS``. With only added polls,
    ``_apply_directional_guard`` is tried instead.

    Mutates *consensus* and returns a note, or None when no guard applies. Same-party races are left alone.
    """
    if not isinstance(baseline_forecast, dict) or baseline_evidence is None:
        return None
    if consensus.get("candidate_probabilities"):
        return None
    evidence = forecast_evidence_key(race_json)
    if evidence != baseline_evidence:
        return _apply_directional_guard(consensus, baseline_forecast, baseline_evidence, evidence, race_json)
    if _baseline_older_than_guard_limit(baseline_forecast):
        return None
    prior_probs = normalize_probabilities(baseline_forecast.get("party_probabilities") or {})
    prior_leader = leading_party(prior_probs)
    if prior_leader is None:
        return None
    capped = cap_probability_shift(
        prior_probs, consensus["party_probabilities"], keep_band=True, prior_rating=baseline_forecast.get("rating")
    )
    if capped is None:
        return None
    proposed = normalize_probabilities(consensus["party_probabilities"]).get(prior_leader, 0.0)
    rating = _hold_consensus(consensus, capped, prior_leader, baseline_forecast, margin_ceiling=True)
    return (
        f"Stability guard: poll set, roster and contest stage unchanged since the baseline forecast, so the "
        f"{prior_leader} probability was held to {capped[prior_leader]:.2f} (baseline {prior_probs[prior_leader]:.2f}, "
        f"panel {proposed:.2f}, max move {STABILITY_MAX_SHIFT:.2f}); rating {baseline_forecast.get('rating')} -> {rating}."
    )


def _apply_directional_guard(
    consensus: Dict[str, Any],
    baseline_forecast: Dict[str, Any],
    baseline_evidence: Any,
    evidence: tuple,
    race_json: Dict[str, Any],
) -> Optional[str]:
    """Stop a rerun moving against what every added poll says.

    Applies when roster and stage are unchanged and no baseline poll was dropped. If every new poll has the baseline
    leader ahead by at least the baseline's ``margin_estimate`` (or simply ahead without one), the leader's
    probability may fall at most ``STABILITY_MAX_SHIFT`` and not below the baseline's band. If every new poll shows a
    smaller lead, the same limits apply to a rise.
    """
    if not (isinstance(baseline_evidence, tuple) and len(baseline_evidence) == 3):
        return None
    baseline_polls, *baseline_rest = baseline_evidence
    current_polls, *current_rest = evidence
    if current_rest != baseline_rest or not (isinstance(baseline_polls, frozenset) and baseline_polls < current_polls):
        return None
    prior_probs = normalize_probabilities(baseline_forecast.get("party_probabilities") or {})
    prior_leader = leading_party(prior_probs)
    others = sorted((party for party in prior_probs if party != prior_leader), key=prior_probs.get, reverse=True)
    if prior_leader is None or not others:
        return None
    proposed = normalize_probabilities(consensus["party_probabilities"]).get(prior_leader, 0.0)
    if abs(proposed - prior_probs[prior_leader]) < 1e-9:
        return None
    rising = proposed > prior_probs[prior_leader]
    prior_margin = baseline_forecast.get("margin_estimate")
    has_margin = isinstance(prior_margin, (int, float)) and not isinstance(prior_margin, bool)
    new_polls = [
        poll
        for poll in _usable_polls(race_json.get("polling"))
        if _poll_set_identity([poll]) and not _poll_set_identity([poll]) <= baseline_polls
    ]
    margins = [_poll_party_margin(poll, race_json, prior_leader, others[0]) for poll in new_polls]
    margins = [margin for margin in margins if margin is not None]
    if not margins:
        return None
    if rising:
        # Mirror: the leader's probability may not climb out of its band on polls tighter than before.
        if not all((margin < prior_margin) if has_margin else (margin <= 0) for margin in margins):
            return None
    elif any(margin <= 0 or (has_margin and margin < prior_margin) for margin in margins):
        return None
    capped = cap_probability_shift(
        prior_probs, consensus["party_probabilities"], keep_band=True, prior_rating=baseline_forecast.get("rating")
    )
    if capped is None:
        return None
    rating = _hold_consensus(consensus, capped, prior_leader, baseline_forecast, margin_ceiling=False)
    if rising:
        finding = f"show {prior_leader} " + (f"below baseline margin {prior_margin:g}" if has_margin else "not ahead")
    else:
        finding = f"favor {prior_leader} by " + (f">= baseline margin {prior_margin:g}" if has_margin else "a lead")
    return (
        f"Directional guard: {len(margins)} new poll(s) all {finding}, so the "
        f"{prior_leader} probability was held to {capped[prior_leader]:.2f} (baseline {prior_probs[prior_leader]:.2f}, "
        f"panel {proposed:.2f}, max {'rise' if rising else 'drop'} {STABILITY_MAX_SHIFT:.2f}); "
        f"rating {baseline_forecast.get('rating')} -> {rating}."
    )


def apply_rating_hysteresis(consensus: Dict[str, Any], baseline_forecast: Optional[Dict[str, Any]]) -> Optional[str]:
    """Keep the baseline's rating unless the probability clears that band by ``RATING_HYSTERESIS``.

    Runs after the stability guards and holds only the label. Mutates *consensus* and returns a note, or None.
    """
    if not isinstance(baseline_forecast, dict) or consensus.get("candidate_probabilities"):
        return None
    prior_rating = baseline_forecast.get("rating")
    proposed = consensus["rating"]
    held = rating_with_hysteresis(consensus["party_probabilities"], prior_rating)
    if held == proposed:
        return None
    leader = consensus.get("leading_party")
    consensus["rating"] = held
    consensus["predicted_winner_party"] = "Toss-up" if held == "tossup" else leader
    probability = consensus.get("win_probability")
    shown = f"{probability:.3f}" if isinstance(probability, (int, float)) else "unknown"
    return (
        f"Rating hysteresis: {leader} probability {shown} does not clear the {prior_rating} band by "
        f"{RATING_HYSTERESIS:.3f}, so the rating stays {held} (plain bands: {proposed})."
    )


def _poll_party_margin(poll: Any, race_json: Dict[str, Any], leader: str, runner_up: str) -> Optional[float]:
    """*leader*'s lead over *runner_up* in points, from the poll's first matchup naming a candidate of each.

    Candidates map to parties through the race's roster; None when no matchup maps.
    """
    parties = {
        name_key(candidate["name"]): normalize_party_label(candidate.get("party"))
        for candidate in active_candidates(race_json)
    }
    for matchup in (poll.get("matchups") or []) if isinstance(poll, dict) else []:
        if not isinstance(matchup, dict):
            continue
        names = matchup.get("candidates") or []
        shares = matchup.get("percentages") or []
        if len(names) != len(shares):
            continue
        best: Dict[str, float] = {}
        for name, share in zip(names, shares):
            party = parties.get(name_key(name))
            value = non_negative(share)
            if party in (leader, runner_up) and value is not None:
                best[party] = max(best.get(party, 0.0), value)
        if len(best) == 2:
            return best[leader] - best[runner_up]
    return None


def _hold_consensus(
    consensus: Dict[str, Any],
    capped: Dict[str, float],
    prior_leader: str,
    baseline_forecast: Dict[str, Any],
    margin_ceiling: bool,
) -> str:
    """Write the *capped* probabilities into *consensus* and return the resulting rating.

    The margin moves at most ``STABILITY_MAX_MARGIN_SHIFT`` down, and with *margin_ceiling* at most that much up.
    """
    leader = leading_party(capped)
    rating = rating_for(capped)
    margin = consensus.get("margin_estimate")
    prior_margin = baseline_forecast.get("margin_estimate")
    if (
        leader == prior_leader
        and isinstance(margin, (int, float))
        and isinstance(prior_margin, (int, float))
        and not isinstance(margin, bool)
        and not isinstance(prior_margin, bool)
    ):
        margin = max(float(margin), prior_margin - STABILITY_MAX_MARGIN_SHIFT)
        if margin_ceiling:
            margin = min(margin, prior_margin + STABILITY_MAX_MARGIN_SHIFT)
        margin = round(margin, 1)
    consensus.update(
        {
            "party_probabilities": capped,
            "rating": rating,
            "leading_party": leader,
            "predicted_winner_party": "Toss-up" if rating == "tossup" else leader,
            "win_probability": capped.get(leader) if leader else None,
            "margin_estimate": margin,
        }
    )
    return rating
