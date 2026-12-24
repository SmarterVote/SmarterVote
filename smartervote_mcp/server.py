"""SmarterVote MCP server backed by the races-api HTTP surface."""

from __future__ import annotations

import os

from smartervote_mcp.app import mcp

# Importing a tool module registers its tools.
from smartervote_mcp.tools import (  # noqa: F401
    analytics,
    catalog,
    forecasts,
    officials,
    planning,
    publish,
    queue,
    readiness,
    runs,
)


def main() -> None:
    """Run the MCP server."""
    transport = os.getenv("SMARTERVOTE_MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)


if __name__ == "__main__":
    main()
