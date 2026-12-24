"""Turn reviews into a validation grade, and retire reviews of a roster the race no longer has."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Dict, List, Optional

from shared.neutrality import is_neutrality_flag

#: A passing grade must rest on more than one model's opinion (see ``review.review_quorum``).
REVIEW_QUORUM = 2
#: A race must reach this to publish.
PASSING_SCORE = 80
#: Cost of each distinct warning. Warnings can lower a passing race's letter but not fail it; errors veto.
WARNING_SCORE_PENALTY = 3
#: Highest score a race with loaded wording in the site's own voice can reach (a B).
NEUTRALITY_SCORE_CAP = 89

_AUTOMATED_REVIEWS = frozenset({"automated-link-validator", "automated-profile-quality"})
_SEVERITY_RANK = {"info": 0, "warning": 1, "error": 2}
_POSITIONAL_FIELD_PATTERN = re.compile(r"^candidates\[(\d+)\]")
_STALE_REVIEW_REASON = "Roster changed after this review was written; positional flags no longer describe these candidates."
_ROSTER_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})


def clamp_score(value: Any) -> Optional[int]:
    """A reviewer score clamped to 0-100, or None when it is not a real number (``true`` and NaN are not)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return int(max(0, min(100, round(value))))


# --- stale reviews ---


def _roster_name_key(name: Any) -> str:
    """Normalize a name so cosmetic edits keep the roster's identity: "José A. Peña Jr." equals "jose pena"."""
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", str(name or "")) if not unicodedata.combining(ch))
    joined = re.sub(r"['\u2019.]", "", folded.casefold())  # O'Neil == ONeil, J.D. == JD
    tokens = re.sub(r"[^\w\s]|_", " ", joined).split()
    tokens = [t for t in tokens if t not in _ROSTER_NAME_SUFFIXES]
    return " ".join(t for index, t in enumerate(tokens) if index == 0 or index == len(tokens) - 1 or len(t) > 1)


def _raw_name_key(name: Any) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip().casefold()


def roster_fingerprint(race_json: Optional[Dict[str, Any]], name_key: Any = _roster_name_key) -> str:
    """Digest of the candidate list, in order: review flags are positional, so a reorder also makes them wrong."""
    candidates = race_json.get("candidates") or [] if isinstance(race_json, dict) else []
    names = [name_key(candidate.get("name")) for candidate in candidates if isinstance(candidate, dict)]
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest() if names else ""


def stamp_roster_fingerprint(reviews: List[Dict[str, Any]], race_json: Dict[str, Any]) -> None:
    """Record which roster each review judged, so a later run can tell it is stale."""
    fingerprint = roster_fingerprint(race_json)
    for review in reviews:
        if isinstance(review, dict):
            review["roster_fingerprint"] = fingerprint


def invalidate_stale_reviews(race_json: Dict[str, Any], *, baseline_race_json: Optional[Dict[str, Any]] = None) -> int:
    """Mark carried reviews that judged a roster this race no longer has, and return how many.

    A refresh does not re-run review, so without this a changed roster inherits error flags that block publication and
    point at whoever now holds the slot. Flags are kept but marked ``stale``; race-level flags stay in force.

    A review with no fingerprint can only have judged ``baseline_race_json``, the draft the run started from.
    """
    reviews = race_json.get("reviews") if isinstance(race_json, dict) else None
    if not isinstance(reviews, list):
        return 0

    current = roster_fingerprint(race_json)
    # Reviews stamped before names were normalized carry the raw-name digest.
    current_forms = {current, roster_fingerprint(race_json, _raw_name_key)}
    # With neither fingerprint nor baseline, staleness is unprovable and the review stands.
    unstamped_is_stale = isinstance(baseline_race_json, dict) and roster_fingerprint(baseline_race_json) != current

    stale_reviews = 0
    for review in reviews:
        if not isinstance(review, dict) or review.get("stale"):
            continue
        stored = review.get("roster_fingerprint")
        if not (stored not in current_forms if isinstance(stored, str) and stored else unstamped_is_stale):
            continue
        stale_reviews += 1
        review["stale"] = True
        review["stale_reason"] = _STALE_REVIEW_REASON
        for flag in review.get("flags") or []:
            if isinstance(flag, dict) and _POSITIONAL_FIELD_PATTERN.match(str(flag.get("field") or "")):
                flag["stale"] = True
    return stale_reviews


# --- the grade ---


def _flag_identity(flag: Dict[str, Any]) -> tuple[str, str]:
    """Key a flag by the defect it describes, not by which reviewer raised it."""
    field = str(flag.get("field") or "").strip().casefold()
    return ("field", field) if field else ("concern", " ".join(str(flag.get("concern") or "").split()).casefold())


def _severity_rank(flag: Dict[str, Any]) -> int:
    return _SEVERITY_RANK.get(str(flag.get("severity") or "info"), 0)


def _distinct_flags(reviews: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each distinct defect once, at its highest severity: reviewers agreeing on one is not several defects."""
    distinct: Dict[tuple[str, str], Dict[str, Any]] = {}
    for review in reviews:
        for flag in review.get("flags") or []:
            if not isinstance(flag, dict) or flag.get("stale"):
                continue
            previous = distinct.get(_flag_identity(flag))
            if previous is None or _severity_rank(flag) > _severity_rank(previous):
                distinct[_flag_identity(flag)] = flag
    return list(distinct.values())


def _has_any_issue_stance(race_json: Dict[str, Any]) -> bool:
    return any(
        isinstance(issue, dict) and str(issue.get("stance") or "").strip()
        for candidate in race_json.get("candidates") or []
        if isinstance(candidate, dict) and isinstance(candidate.get("issues"), dict)
        for issue in candidate["issues"].values()
    )


def _usable_scores(reviews: List[Dict[str, Any]]) -> List[int]:
    return [score for score in (clamp_score(review.get("score")) for review in reviews) if score is not None]


def _letter(score: int) -> str:
    return next((letter for floor, letter in ((90, "A"), (80, "B"), (70, "C"), (60, "D")) if score >= floor), "F")


def compute_validation_grade(
    reviews: List[Dict[str, Any]],
    race_json: Optional[Dict[str, Any]] = None,
    *,
    min_reviews: int = REVIEW_QUORUM,
) -> Optional[Dict[str, Any]]:
    """Grade the race from its model reviews' scores and all reviews' flags; None means not assessed.

    With ``race_json``, a race with candidates but no issue stances is not assessed: a passing grade would tell voters
    we checked substance that was never collected. An absent grade does not block publication.

    Fewer usable scores than ``min_reviews`` still give a grade, but never a passing one.
    """
    model_reviews = [review for review in reviews if review.get("model") not in _AUTOMATED_REVIEWS]
    current_reviews = [review for review in model_reviews if not review.get("stale")]
    # Stale reviews speak only when nothing current does, and then cannot pass (below).
    scores = _usable_scores(current_reviews) or _usable_scores(model_reviews)
    if not scores:
        return None
    if race_json is not None and race_json.get("candidates") and not _has_any_issue_stance(race_json):
        return None

    flags = _distinct_flags(reviews)
    errors = [flag for flag in flags if flag.get("severity") == "error"]
    warnings = [flag for flag in flags if flag.get("severity") == "warning"]
    neutrality_warnings = [flag for flag in warnings if is_neutrality_flag(flag)]

    score = round(sum(scores) / len(scores))
    if errors:
        score = min(score, PASSING_SCORE - 1)
    warning_penalty = WARNING_SCORE_PENALTY * len(warnings)
    if score >= PASSING_SCORE:
        warning_penalty = min(warning_penalty, score - PASSING_SCORE)
    score = max(0, score - warning_penalty)
    if neutrality_warnings:
        score = min(score, NEUTRALITY_SCORE_CAP)

    quorum_met = len(scores) >= max(1, min_reviews)
    score_passed = score >= PASSING_SCORE
    stale_count = len(model_reviews) - len(current_reviews)
    counted_reviews = current_reviews or model_reviews
    approved = f"{sum(review.get('verdict') == 'approved' for review in counted_reviews)}/{len(counted_reviews)} reviewers"

    deduction = f"after a {warning_penalty}-point advisory deduction for {len(warnings)} warning flag(s)"
    if errors:
        summary = (
            f"Below quality threshold - {approved} approved, but {len(errors)} "
            f"error-severity flag(s) block publication (scored {score}/100)."
        )
    elif score_passed and warnings:
        summary = f"Validated by {approved} at {score}/100 {deduction}."
    elif score_passed:
        summary = f"Validated by {approved} with an average score of {score}/100."
    elif warnings:
        summary = f"Below quality threshold - {approved} approved, {score}/100 {deduction}."
    else:
        summary = f"Below quality threshold - {approved} approved, average score {score}/100."

    if not quorum_met:
        summary = (
            f"Not validated: only {len(scores)} reviewer score(s) were usable, below the quorum of {min_reviews}. Scored: "
            f"{summary}"
        )
    if neutrality_warnings:
        summary = f"{summary} Held below A: {len(neutrality_warnings)} field(s) use loaded wording in the site's own voice."
    if not current_reviews:
        summary = (
            f"Reviews are out of date: all {stale_count} reviewer(s) judged an earlier candidate list, and the current "
            f"roster has not been re-reviewed. Earlier result: {summary}"
        )
    elif stale_count:
        summary = f"{summary} {stale_count} older review(s) judged an earlier candidate list and are not counted."

    return {
        "grade": _letter(score),
        "score": score,
        # A pass is a statement about the roster on the page, so some review must have judged that roster.
        "passed": score_passed and quorum_met and bool(current_reviews),
        "summary": summary,
        "current_review_count": len(current_reviews),
        "stale_review_count": stale_count,
    }
