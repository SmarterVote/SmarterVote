"""Candidate lookup shared by the editing-tool modules."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

#: A tool handler: takes the model's arguments, returns the short text the model sees.
Handler = Callable[[Dict[str, Any]], str]


def find_candidate(race_json: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    for candidate in race_json.get("candidates", []):
        if isinstance(candidate, dict) and candidate.get("name") == name:
            return candidate
    return None


def active_candidates(race_json: Dict[str, Any]) -> list[Dict[str, Any]]:
    return [
        candidate
        for candidate in race_json.get("candidates", [])
        if isinstance(candidate, dict) and candidate.get("name") and candidate.get("withdrawn") is not True
    ]


def with_candidate(race_json: Dict[str, Any]) -> Callable[[Callable[[Dict[str, Any], str, Dict[str, Any]], str]], Handler]:
    """Decorate an *edit(candidate, name, args)* so it runs on the candidate that ``candidate_name`` names."""

    def decorate(edit: Callable[[Dict[str, Any], str, Dict[str, Any]], str]) -> Handler:
        def handler(args: Dict[str, Any]) -> str:
            name = args["candidate_name"]
            candidate = find_candidate(race_json, name)
            if not candidate:
                return f"Candidate '{name}' not found."
            return edit(candidate, name, args)

        return handler

    return decorate
