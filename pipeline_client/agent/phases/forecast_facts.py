"""Facts about a race that the forecast prompts, guards and fallback text share."""

import re
from typing import Any, Dict, List, Optional

from shared.forecast_math import normalize_party_label
from shared.forecast_summary import _seat_holder, seat_control_note

_TRAILING_PARENTHETICAL = re.compile(r"\s*\([^)]*\)\s*$")


def name_key(value: Any) -> str:
    """The comparison key for a candidate name: case-folded, without a trailing "(Democratic)"."""
    return _TRAILING_PARENTHETICAL.sub("", str(value or "")).strip().casefold()


def non_negative(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def active_candidates(race_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        candidate
        for candidate in race_json.get("candidates", [])
        if isinstance(candidate, dict) and not candidate.get("withdrawn") and str(candidate.get("name") or "").strip()
    ]


def same_party_contest(race_json: Dict[str, Any]) -> Optional[str]:
    """The one party every active candidate shares, or None.

    The party outcome of such a race is certain, so the panel estimates candidates instead.
    """
    active = active_candidates(race_json)
    # A candidate with no recorded party is unknown, not a match for another one.
    if len(active) < 2 or any(not str(candidate.get("party") or "").strip() for candidate in active):
        return None
    parties = {normalize_party_label(candidate.get("party")) for candidate in active}
    if len(parties) == 1:
        return next(iter(parties))
    return None


def head_to_head_poll_count(race_json: Dict[str, Any]) -> int:
    """Polls with a matchup between two or more current candidates; a primary poll says nothing about the general."""
    roster = {name_key(candidate["name"]) for candidate in active_candidates(race_json)}
    count = 0
    for poll in race_json.get("polling") or []:
        matchups = poll.get("matchups") if isinstance(poll, dict) else None
        if any(
            isinstance(matchup, dict) and len({name_key(name) for name in matchup.get("candidates") or []} & roster) >= 2
            for matchup in matchups or []
        ):
            count += 1
    return count


def _share_text(value: float) -> str:
    return f"{round(value, 1):g}"


def poll_facts(race_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Shares, leader and margin of each head-to-head poll, newest first, so the writer copies numbers and never
    subtracts.
    """
    roster = {name_key(candidate["name"]): candidate["name"] for candidate in active_candidates(race_json)}
    facts: List[Dict[str, Any]] = []
    for poll in race_json.get("polling") or []:
        if not isinstance(poll, dict):
            continue
        for matchup in poll.get("matchups") or []:
            if not isinstance(matchup, dict):
                continue
            names = matchup.get("candidates") or []
            shares = matchup.get("percentages") or []
            if len(names) != len(shares):
                continue
            pairs = []
            for name, share in zip(names, shares):
                full = roster.get(name_key(name))
                value = non_negative(share)
                if full and value is not None:
                    pairs.append((full, value))
            if len(pairs) < 2:
                continue
            ranked = sorted(pairs, key=lambda pair: pair[1], reverse=True)
            margin = round(ranked[0][1] - ranked[1][1], 1)
            facts.append(
                {
                    "pollster": str(poll.get("pollster") or "").strip() or "Unnamed pollster",
                    "end_date": str(poll.get("date") or "").strip()[:10] or "undated",
                    "shares": dict(pairs),
                    "leader": ranked[0][0] if margin > 0 else None,
                    "margin_points": margin,
                    "margin": f"{ranked[0][0]} +{_share_text(margin)}" if margin > 0 else "tied",
                }
            )
            break  # One matchup per poll: the first with two current candidates.
    facts.sort(key=lambda fact: "" if fact["end_date"] == "undated" else fact["end_date"], reverse=True)
    return facts


def _poll_fact_line(fact: Dict[str, Any]) -> str:
    shares = ", ".join(f"{name} {_share_text(value)}" for name, value in fact["shares"].items())
    return f"- {fact['pollster']}, ended {fact['end_date']}: {shares} -> margin {fact['margin']}"


def _seat_fact_lines(race_json: Dict[str, Any]) -> List[str]:
    """Seat status, who may be said to "hold" it, and each candidate's incumbent flag."""
    holder, incumbent_running = _seat_holder(race_json)
    lines = [f"- Seat status: {seat_control_note(race_json)}."]
    if holder is None:
        lines.append(
            "- No party is recorded as holding this seat: never say a party will hold, keep, retain or defend it; "
            "call it an open seat."
        )
    else:
        side = "independent" if holder == "Other" else holder
        lines.append(
            f"- Only the {side} side holds this seat now, so only it can hold, keep, retain or defend it; "
            "a win by anyone else is a pickup (flip)."
        )
        if not incumbent_running:
            lines.append("- No incumbent is on the ballot: this is an open seat.")
    for candidate in active_candidates(race_json):
        status = "incumbent" if candidate.get("incumbent") else "not an incumbent"
        lines.append(f"- {candidate['name']} ({candidate.get('party') or 'no party listed'}): {status}.")
    return lines


def forecast_facts_block(race_json: Dict[str, Any]) -> str:
    """The pre-computed facts the forecast writer and its fact-check use instead of their own arithmetic."""
    facts = poll_facts(race_json)
    lines = ["Seat and incumbency:", *_seat_fact_lines(race_json), ""]
    if facts:
        lines.append(
            f"Head-to-head polls of the current candidates, newest first ({plural(len(facts), 'poll')}, "
            "margins already computed):"
        )
        lines.extend(_poll_fact_line(fact) for fact in facts)
    else:
        lines.append(
            "Head-to-head polls of the current candidates: none logged. Do not describe a poll of these candidates "
            "or a poll margin."
        )
    return "\n".join(lines)
