"""Review-flag filtering and formatting for pipeline iteration passes."""

from typing import Any, Dict, Iterator, List, Tuple

_SEVERITY_RANK = {"info": 0, "warning": 1, "error": 2}


def _current_flags(reviews: List[Dict[str, Any]]) -> Iterator[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Yield ``(review, flag)``, skipping stale reviews: their positional flags may name a different candidate."""
    for review in reviews:
        if review.get("stale"):
            continue
        for flag in review.get("flags") or []:
            if isinstance(flag, dict):
                yield review, flag


def _render(flags: List[Tuple[Dict[str, Any], Dict[str, Any]]]) -> str:
    lines: List[str] = []
    current = None
    for review, flag in flags:
        if review is not current:
            current = review
            lines.append(f"\n--- Review by {review.get('model', 'unknown')} (verdict: {review.get('verdict', 'unknown')}) ---")
            if review.get("summary"):
                lines.append(f"Summary: {review['summary']}")
        lines.append(f"  [{str(flag.get('severity') or 'info').upper()}] {flag.get('field', '?')}: {flag.get('concern', '')}")
        if flag.get("suggestion"):
            lines.append(f"    Suggestion: {flag['suggestion']}")
    return "\n".join(lines)


def format_candidate_flags(reviews: List[Dict[str, Any]], index: int, name: str) -> str:
    """Render the current flags on this candidate's fields or naming them; empty when there are none."""

    def applies(flag: Dict[str, Any]) -> bool:
        text = " ".join(str(flag.get(key) or "") for key in ("field", "concern", "suggestion")).casefold()
        return str(flag.get("field") or "").startswith(f"candidates[{index}]") or name.casefold() in text

    return _render([(review, flag) for review, flag in _current_flags(reviews) if applies(flag)])


def format_race_flags(reviews: List[Dict[str, Any]]) -> str:
    """Render the current flags that are not on a candidate's fields; empty when there are none."""
    return _render(
        [
            (review, flag)
            for review, flag in _current_flags(reviews)
            if not str(flag.get("field") or "").startswith("candidates[")
        ]
    )


def _at_or_above(reviews: List[Dict[str, Any]], min_severity: str) -> Iterator[Dict[str, Any]]:
    threshold = _SEVERITY_RANK.get(min_severity, 1)
    return (flag for _, flag in _current_flags(reviews) if _SEVERITY_RANK.get(flag.get("severity", "info"), 0) >= threshold)


def has_actionable_flags(reviews: List[Dict[str, Any]], min_severity: str = "warning") -> bool:
    return any(True for _ in _at_or_above(reviews, min_severity))


def flagged_fields(reviews: List[Dict[str, Any]], min_severity: str = "warning") -> set:
    """Return the field paths carrying a flag at or above *min_severity*."""
    return {field for flag in _at_or_above(reviews, min_severity) if (field := str(flag.get("field") or "").strip())}
