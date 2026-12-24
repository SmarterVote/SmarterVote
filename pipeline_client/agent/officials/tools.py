"""Tool schemas for recording an official's summary and actions."""

from __future__ import annotations

from typing import Any, Dict

from shared.models import CanonicalIssue

_SOURCES: Dict[str, Any] = {
    "type": "array",
    "description": "Pages that support this, which you searched up or fetched.",
    "items": {
        "type": "object",
        "properties": {"url": {"type": "string"}, "type": {"type": "string"}, "title": {"type": "string"}},
        "required": ["url"],
    },
}

SAVE_SUMMARY_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "save_summary",
        "description": "Record the short profile of the official.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "little_on_record": {"type": "boolean", "description": "True when little has been published about them."},
                "sources": _SOURCES,
            },
            "required": ["summary", "little_on_record", "sources"],
        },
    },
}

SAVE_ACTIONS_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "save_actions",
        "description": "Record what the official has done in office. An empty list means nothing was found.",
        "parameters": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "date": {"type": ["string", "null"], "description": "YYYY-MM-DD, or null."},
                            "issue": {"type": ["string", "null"], "enum": [issue.value for issue in CanonicalIssue] + [None]},
                            "sources": _SOURCES,
                        },
                        "required": ["title", "description", "date", "issue", "sources"],
                    },
                }
            },
            "required": ["actions"],
        },
    },
}
