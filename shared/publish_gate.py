"""What stops a race draft from being published; the races API enforces it and the MCP tools preview it."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Tuple

from shared.run_status import coerce_datetime


def _roster_blockers(data: Dict[str, Any]) -> Iterator[Tuple[str, str]]:
    names = [str(c.get("name") or "").strip().casefold() for c in data.get("candidates") or [] if isinstance(c, dict)]
    names = [name for name in names if name]
    if "candidates" in data and not names:
        yield "candidate_roster_empty", "Race draft has no named candidates and cannot be published"
    if len(names) != len(set(names)):
        yield "duplicate_candidates", "Race draft contains duplicate candidate names and cannot be published"

    forecast = data.get("forecast")
    if not isinstance(forecast, dict):
        return
    winner = str(forecast.get("predicted_winner_name") or "").strip()
    if winner and winner.casefold() not in names:
        yield "forecast_winner_not_in_roster", f"Forecast winner {winner!r} is not present in the candidate roster"
    latest = datetime.now(timezone.utc) + timedelta(minutes=5)
    for signal in forecast.get("market_signals") or []:
        as_of = signal.get("as_of") if isinstance(signal, dict) else None
        if not isinstance(as_of, str):
            continue
        observed_at = coerce_datetime(as_of)
        if observed_at is None:
            yield "market_signal_invalid_date", f"Prediction-market signal has invalid as_of timestamp: {as_of!r}"
        elif observed_at > latest:
            yield "market_signal_future_dated", "Prediction-market signal is future-dated and cannot be published"


def _review_blockers(data: Dict[str, Any]) -> Iterator[Tuple[str, str]]:
    # Flags address candidates by position, so a `stale` one (from an earlier roster) may point at someone else.
    error_count = sum(
        1
        for review in data.get("reviews") or []
        if isinstance(review, dict)
        for flag in review.get("flags") or []
        if isinstance(flag, dict) and flag.get("severity") == "error" and not flag.get("stale")
    )
    if error_count:
        yield (
            "unresolved_error_flags",
            f"Race has {error_count} unresolved error-severity review flag(s) and cannot be published",
        )

    grade = data.get("validation_grade")
    if not isinstance(grade, dict):
        return
    # A grade built only from reviews of an earlier roster says nothing about this one, even with passed=True.
    stale_reviews = grade.get("stale_review_count")
    if grade.get("current_review_count") == 0 and isinstance(stale_reviews, int) and stale_reviews > 0:
        yield (
            "reviews_out_of_date",
            f"Race reviews are out of date: all {stale_reviews} review(s) judged an earlier candidate roster. "
            "Re-run review before publishing",
        )
    if grade.get("passed") is False:
        score = "" if grade.get("score") is None else f", {grade['score']}/100"
        yield (
            "validation_not_passed",
            f"Race failed validation ({grade.get('grade') or 'unknown'}{score}) and cannot be published",
        )


def publish_blockers(data: Dict[str, Any], race_id: str | None = None) -> List[Tuple[str, str]]:
    """Every (code, message) that blocks publishing ``data`` under the storage key ``race_id``.

    An ungraded draft passes: runs without the review step never produce a grade.
    """
    blockers: List[Tuple[str, str]] = []
    data_id = data.get("id")
    if race_id is not None and data_id is not None and data_id != race_id:
        blockers.append(
            (
                "race_id_mismatch",
                f"Race draft id {data_id!r} does not match race_id {race_id!r} and cannot be published",
            )
        )
    blockers.extend(_roster_blockers(data))
    state = data.get("pipeline_state")
    if isinstance(state, dict) and state.get("complete") is False:
        remaining = [str(step) for step in state.get("remaining_steps") or []]
        if set(remaining) - {"review"}:
            blockers.append(
                (
                    "pipeline_incomplete_beyond_review",
                    "Race draft is operationally incomplete and cannot be published. "
                    f"Remaining steps: {', '.join(remaining)}.",
                )
            )
    blockers.extend(_review_blockers(data))
    return blockers
