"""Check the curated Kalshi market catalog against Kalshi's public API. Never writes the catalog."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx

from shared.data.kalshi_market_catalog import KALSHI_RACE_MARKETS

logger = logging.getLogger("kalshi_sync")

KALSHI_API_URL = "https://external-api.kalshi.com/trade-api/v2/markets"


def fetch_kalshi_election_markets(limit: int = 200) -> List[Dict[str, Any]]:
    """Fetch active election-related markets from Kalshi's public API."""
    markets_by_ticker: Dict[str, Dict[str, Any]] = {}
    headers = {"Accept": "application/json"}

    known_events = {
        mapping.event_ticker for mappings in KALSHI_RACE_MARKETS.values() for mapping in mappings if mapping.event_ticker
    }

    with httpx.Client(timeout=15.0, headers=headers) as client:
        for event_ticker in sorted(known_events):
            try:
                response = client.get(KALSHI_API_URL, params={"event_ticker": event_ticker, "limit": limit})
                if response.status_code == 200:
                    data = response.json()
                    fetched = data.get("markets", [])
                    for m in fetched:
                        m_ticker = m.get("ticker")
                        m_event = m.get("event_ticker")
                        if m_ticker and (m_event in known_events or event_ticker == m_event):
                            markets_by_ticker[m_ticker] = m
                time.sleep(0.1)
            except Exception as exc:
                logger.warning("Failed to fetch event %s: %s", event_ticker, exc)

    return list(markets_by_ticker.values())


def sync_kalshi_catalog(dry_run: bool = False) -> Dict[str, Any]:
    """Count the catalog tickers Kalshi still serves. ``dry_run`` is only echoed back, for the MCP tool."""
    fetched_markets = fetch_kalshi_election_markets()
    logger.info("Fetched %d political markets from Kalshi API", len(fetched_markets))

    active_tickers = {m.get("ticker") for m in fetched_markets}
    validated_count = sum(m.market_ticker in active_tickers for mappings in KALSHI_RACE_MARKETS.values() for m in mappings)

    return {
        "fetched_markets_count": len(fetched_markets),
        "validated_tickers_count": validated_count,
        "total_races_in_catalog": len(KALSHI_RACE_MARKETS),
        "dry_run": dry_run,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check the Kalshi election market catalog.")
    parser.add_argument("--dry-run", action="store_true", help="Accepted for compatibility; nothing is ever written.")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    res = sync_kalshi_catalog(dry_run=args.dry_run)
    print(f"Kalshi catalog check complete: {res}")


if __name__ == "__main__":
    main()
