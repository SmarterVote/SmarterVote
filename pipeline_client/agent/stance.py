"""Tell a real issue stance from a placeholder or a documented absence."""

import re

from shared.text_quality import is_placeholder_text

_MISSING_STANCE_MARKERS = {
    "missing",
    "unknown",
    "n/a",
    "na",
    "none",
    "temp",
    "pending",
    "tbd",
    "to be determined",
    "draft",
    "todo",
    "fixme",
    "placeholder",
    "wip",
    "work in progress",
    "in progress",
    "coming soon",
    "no position found",
}
_MISSING_STANCE_PREFIX_RE = re.compile(
    r"^(?:" + "|".join(re.escape(marker) for marker in sorted(_MISSING_STANCE_MARKERS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
# A longer text that opens with a marker is a real stance ("Missing and murdered Indigenous women...").
_MISSING_STANCE_MAX_LEN = 60


def is_no_position_stance(stance: str) -> bool:
    """True for the documented "No public position found" verdict."""
    return "no public position found" in stance.casefold()


def is_missing_stance_text(stance: str) -> bool:
    """True if *stance* is empty, a placeholder, or a documented absence rather than a real position."""
    normalized = stance.strip()
    if not normalized or is_placeholder_text(normalized) or is_no_position_stance(normalized):
        return True
    return len(normalized) <= _MISSING_STANCE_MAX_LEN and bool(_MISSING_STANCE_PREFIX_RE.match(normalized))
