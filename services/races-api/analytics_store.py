"""
Analytics storage backend for request tracking.

Uses Firestore in production (when FIRESTORE_PROJECT env var is set),
falls back to SQLite for local development.
"""

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from shared.config import FIRESTORE_ANALYTICS_EVENTS_COLLECTION

logger = logging.getLogger("races_api")

# Firestore events carry ``expires_at`` for the collection's TTL policy. Keep
# this comfortably above the longest query window the API serves (720h).
ANALYTICS_EVENT_RETENTION = timedelta(days=90)

_SQLITE_EVENT_LIMIT = 10_000
_SQLITE_TRIM_INTERVAL = 100


def _extract_race_id(path: str) -> Optional[str]:
    """Extract race_id from paths like /races/mo-senate-2024."""
    parts = path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "races" and parts[1] and parts[1] != "summaries":
        return parts[1]
    return None


# Last-resort per-process secret, used only when no server secret is configured
# (local development). It is never empty, so IPs are never hashed unsalted.
_PROCESS_SECRET = secrets.token_bytes(32)


def _ip_hash_key(now: Optional[datetime] = None) -> bytes:
    """Return the HMAC key used to pseudonymise client IPs.

    ``ANALYTICS_IP_HASH_KEY`` (a dedicated secret) is preferred and gives
    stable hashes, so unique-visitor counts work across multi-day windows.
    Without it, derive a key that rotates daily from a server secret
    (``ADMIN_API_KEY``, else a per-process random secret) — an unkeyed SHA-256
    of an IPv4 address is reversible by enumerating the 2^32 address space.
    """
    configured = os.getenv("ANALYTICS_IP_HASH_KEY", "").strip()
    if configured:
        return configured.encode("utf-8")
    server_secret = os.getenv("ADMIN_API_KEY", "").strip().encode("utf-8") or _PROCESS_SECRET
    day = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    return hmac.new(server_secret, f"analytics-ip-salt:{day}".encode("utf-8"), hashlib.sha256).digest()


def hash_client_ip(client_ip: Optional[str], now: Optional[datetime] = None) -> Optional[str]:
    """Keyed (HMAC-SHA256) pseudonym for a client IP; ``None`` when unknown."""
    if not client_ip:
        return None
    return hmac.new(_ip_hash_key(now), client_ip.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Public store class
# ---------------------------------------------------------------------------


class AnalyticsStore:
    """
    Dual-backend analytics store.

    - Firestore AsyncClient when FIRESTORE_PROJECT env var is set (production)
    - SQLite otherwise (local development / testing)
    """

    def __init__(self):
        self._firestore_project = os.getenv("FIRESTORE_PROJECT")
        self._db_path = os.getenv("ANALYTICS_DB_PATH", "data/analytics.db")
        self._client = None

        if self._firestore_project:
            self._init_firestore()
        else:
            self._init_sqlite()

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    def _init_firestore(self) -> None:
        try:
            # Import deferred to runtime so the package is optional in dev
            import importlib

            from google.cloud import firestore as _firestore  # type: ignore  # noqa: F401

            fs_mod = importlib.import_module("google.cloud.firestore")
            self._client = fs_mod.AsyncClient(project=self._firestore_project)
            logger.info("Analytics: using Firestore project=%s", self._firestore_project)
        except ImportError:
            logger.warning("google-cloud-firestore not installed; falling back to SQLite")
            self._firestore_project = None
            self._init_sqlite()
        except Exception:
            logger.exception("Firestore init failed; falling back to SQLite")
            self._firestore_project = None
            self._init_sqlite()

    def _init_sqlite(self) -> None:
        db_dir = os.path.dirname(self._db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS analytics_events (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp    TEXT NOT NULL,
                    path         TEXT NOT NULL,
                    race_id      TEXT,
                    status_code  INTEGER NOT NULL,
                    response_ms  INTEGER NOT NULL,
                    ip_hash      TEXT,
                    referer      TEXT
                )
            """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ts  ON analytics_events(timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rid ON analytics_events(race_id)")
            conn.commit()
        logger.info("Analytics: using SQLite %s", self._db_path)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    async def log_request(
        self,
        path: str,
        status_code: int,
        response_ms: int,
        client_ip: Optional[str],
        referer: Optional[str],
    ) -> None:
        """Record a single request. Designed for fire-and-forget usage."""
        race_id = _extract_race_id(path)
        ip_hash = hash_client_ip(client_ip)
        ts = datetime.now(timezone.utc).isoformat()

        if self._client is not None:
            await self._log_firestore(ts, path, race_id, status_code, response_ms, ip_hash, referer)
        else:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(
                None,
                self._log_sqlite,
                ts,
                path,
                race_id,
                status_code,
                response_ms,
                ip_hash,
                referer,
            )

    async def _log_firestore(self, ts, path, race_id, status_code, response_ms, ip_hash, referer) -> None:
        try:
            doc = {
                "timestamp": ts,
                "path": path,
                "race_id": race_id,
                "status_code": status_code,
                "response_ms": response_ms,
                "ip_hash": ip_hash,
                "referer": referer,
                # Must be a timestamp (not an ISO string) for Firestore TTL.
                "expires_at": datetime.fromisoformat(ts) + ANALYTICS_EVENT_RETENTION,
            }
            await self._client.collection(FIRESTORE_ANALYTICS_EVENTS_COLLECTION).add(doc)
        except Exception:
            logger.debug("Firestore log_request failed", exc_info=True)

    def _log_sqlite(self, ts, path, race_id, status_code, response_ms, ip_hash, referer) -> None:
        try:
            with sqlite3.connect(self._db_path) as conn:
                conn.execute(
                    "INSERT INTO analytics_events "
                    "(timestamp, path, race_id, status_code, response_ms, ip_hash, referer) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (ts, path, race_id, status_code, response_ms, ip_hash, referer),
                )
                # Check deterministically every N inserts. This bounds the table
                # while avoiding a DELETE query on every request.
                row_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                if row_id % _SQLITE_TRIM_INTERVAL == 0:
                    conn.execute(
                        "DELETE FROM analytics_events WHERE id NOT IN "
                        "(SELECT id FROM analytics_events ORDER BY id DESC LIMIT ?) ",
                        (_SQLITE_EVENT_LIMIT,),
                    )
                conn.commit()
        except Exception:
            logger.debug("SQLite log_request failed", exc_info=True)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def get_overview(self, hours: int = 24) -> Dict[str, Any]:
        """Return aggregate stats for the last *hours* hours."""
        return _compute_overview(await self._events_since(hours), hours)

    async def get_race_stats(self, hours: int = 24) -> List[Dict[str, Any]]:
        """Return per-race request counts for the last *hours* hours."""
        return _compute_race_stats(await self._events_since(hours))

    async def get_timeseries(self, hours: int = 24, bucket_minutes: int = 60) -> List[Dict[str, Any]]:
        """Return bucketed request counts for charting."""
        events = await self._events_since(hours)
        return _compute_timeseries(events, hours, bucket_minutes) if events is not None else []

    async def _events_since(self, hours: int) -> Optional[List[Dict[str, Any]]]:
        """Events of the last *hours* hours, or None when Firestore cannot be read."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        if self._client is None:
            return await asyncio.to_thread(self._sqlite_events_since, cutoff)
        try:
            query = self._client.collection(FIRESTORE_ANALYTICS_EVENTS_COLLECTION).where("timestamp", ">=", cutoff)
            return [doc.to_dict() async for doc in query.stream()]
        except Exception:
            logger.exception("Firestore analytics query failed")
            return None

    def _sqlite_events_since(self, cutoff: str) -> List[Dict[str, Any]]:
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute("SELECT * FROM analytics_events WHERE timestamp >= ?", (cutoff,))]


# ---------------------------------------------------------------------------
# Pure computation helpers
# ---------------------------------------------------------------------------


def _compute_overview(docs: Optional[List[Dict[str, Any]]], hours: int) -> Dict[str, Any]:
    if not docs:
        return _empty_overview(hours)
    total = len(docs)
    errors = sum(1 for d in docs if (d.get("status_code") or 200) >= 400)
    latencies = [d.get("response_ms") or 0 for d in docs]
    avg_latency = int(sum(latencies) / len(latencies)) if latencies else 0
    unique_visitors = len({d.get("ip_hash") for d in docs if d.get("ip_hash")})
    error_rate = round(errors / total * 100, 1) if total > 0 else 0.0
    timeseries = _compute_timeseries(docs, hours, 60)
    return {
        "total_requests": total,
        "unique_visitors": unique_visitors,
        "avg_latency_ms": avg_latency,
        "error_rate": error_rate,
        "error_count": errors,
        "timeseries": timeseries,
        "hours": hours,
    }


def _empty_overview(hours: int) -> Dict[str, Any]:
    return {
        "total_requests": 0,
        "unique_visitors": 0,
        "avg_latency_ms": 0,
        "error_rate": 0.0,
        "error_count": 0,
        "timeseries": [],
        "hours": hours,
    }


def _compute_race_stats(docs: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    counts: Dict[str, int] = defaultdict(int)
    last_seen: Dict[str, str] = {}
    for d in docs or []:
        rid = d.get("race_id")
        if rid:
            counts[rid] += 1
            ts = d.get("timestamp", "")
            if ts > last_seen.get(rid, ""):
                last_seen[rid] = ts
    return [
        {"race_id": rid, "requests": counts[rid], "last_accessed": last_seen.get(rid)}
        for rid in sorted(counts, key=lambda x: -counts[x])
    ]


def _compute_timeseries(docs: List[Dict[str, Any]], hours: int, bucket_minutes: int) -> List[Dict[str, Any]]:
    now = datetime.now(timezone.utc)
    bucket_count = max(1, (hours * 60) // bucket_minutes)
    buckets: Dict[int, int] = defaultdict(int)

    for d in docs:
        ts_str = d.get("timestamp", "")
        try:
            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            minutes_ago = int((now - ts).total_seconds() / 60)
            bucket_idx = minutes_ago // bucket_minutes
            if 0 <= bucket_idx < bucket_count:
                buckets[bucket_count - 1 - bucket_idx] += 1
        except (ValueError, TypeError):
            continue

    result = []
    for i in range(bucket_count):
        bucket_time = now - timedelta(minutes=(bucket_count - 1 - i) * bucket_minutes)
        result.append({"time": bucket_time.strftime("%H:%M"), "requests": buckets[i]})
    return result
