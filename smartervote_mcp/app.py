"""The MCP server object and what its tool modules share."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer

from smartervote_mcp.client import RacesApiClient

mcp = MCPServer("SmarterVote Races")

_ID_PATTERNS = {
    "race_id": re.compile(r"[a-z0-9][a-z0-9_-]{0,99}"),
    "run_id": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}"),
    "version": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,194}\.json"),
}


def path_id(value: Any, kind: Literal["race_id", "run_id", "version"] = "race_id") -> str:
    """Validate a tool argument destined for a URL path segment and percent-encode it.

    httpx resolves ``..`` segments, so an unvalidated ID such as ``x/../../queue/pending``
    would silently retarget a request (e.g. DELETE /api/queue/pending). IDs arrive from
    model output that may be steered by web content, so reject anything outside the
    known ID shapes rather than trying to sanitize it.
    """
    pattern = _ID_PATTERNS[kind]
    if not isinstance(value, str) or ".." in value or not pattern.fullmatch(value):
        raise ValueError(f"Invalid {kind} {value!r}: must match {pattern.pattern} with no '/', '..', or whitespace")
    return quote(value, safe="")


def races_api() -> RacesApiClient:
    return RacesApiClient.from_env()


def require_confirm(confirm: bool, *, action: str) -> None:
    if confirm is not True:
        raise ValueError(f"{action} is destructive; call again with confirm=True once the user has approved it.")
