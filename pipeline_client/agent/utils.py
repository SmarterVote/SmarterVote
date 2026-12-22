"""Shared utilities for the agent package."""

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from pipeline_client.logging_utils import sanitize_log_message

_logger = logging.getLogger("pipeline")


def iso_timestamp_or_now(*candidates: Any) -> str:
    """First candidate that parses as an ISO-8601 timestamp, else the current time, when the source was just retrieved."""
    for value in candidates:
        text = str(value or "").strip()
        if not text:
            continue
        try:
            datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            continue
        return text
    return datetime.now(timezone.utc).isoformat()


def _extract_json(text: str) -> Dict[str, Any]:
    """Extract JSON from LLM output, ignoring markdown fences and trailing text."""
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned)
    cleaned = cleaned.strip()

    # Fast path
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # If the reply opens as an object, never fall back to an array inside it: that would hide a truncated object.
    delimiters = [("{", "}"), ("[", "]")]
    if cleaned.startswith("{"):
        delimiters = [("{", "}")]
    for open_ch, close_ch in delimiters:
        start = cleaned.find(open_ch)
        if start == -1:
            continue
        depth = 0
        in_string = False
        escape_next = False
        end = -1
        for i, ch in enumerate(cleaned[start:], start):
            if escape_next:
                escape_next = False
                continue
            if ch == "\\" and in_string:
                escape_next = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end != -1:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                pass

    # Re-raise with original error for the caller to handle
    return json.loads(cleaned)


def make_logger(on_log: Optional[Callable] = None) -> Callable:
    """Return a log(level, msg) function writing to both module logger and callback."""

    def log(level: str, msg: str) -> None:
        safe_msg = sanitize_log_message(msg)
        _logger.log(getattr(logging, level.upper(), logging.INFO), safe_msg)
        if on_log:
            on_log(level, safe_msg)

    return log
