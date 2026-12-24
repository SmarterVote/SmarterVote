"""Cache for web-search results and fetched pages: Firestore when deployed, SQLite otherwise."""

import hashlib
import json
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from shared.config import FIRESTORE_PAGE_CACHE_COLLECTION, FIRESTORE_SEARCH_CACHE_COLLECTION, local_paths
from shared.pipeline_config import RetentionConfig

logger = logging.getLogger("pipeline")


class SearchCache:
    """Persistent SQLite-based cache for search API results."""

    def __init__(
        self,
        cache_dir: Optional[str] = None,
        default_ttl_hours: Optional[int] = None,
    ):
        retention = RetentionConfig.from_env()
        self.default_ttl_hours = default_ttl_hours or retention.search_cache_ttl_hours
        self.page_ttl_hours = retention.page_cache_ttl_hours

        # Set up cache directory
        if cache_dir:
            self.cache_dir = Path(cache_dir)
        else:
            self.cache_dir = Path(os.getenv("SEARCH_CACHE_DIR", str(local_paths.cache_dir)))

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.cache_dir / "search_cache.db"

        # Initialize database
        self._init_db()

        logger.info(f"Search cache initialized at {self.db_path} (TTL: {self.default_ttl_hours}h)")

    def _init_db(self):
        """Initialize SQLite database schema."""
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    query_hash TEXT PRIMARY KEY,
                    query_text TEXT NOT NULL,
                    race_id TEXT,
                    provider TEXT,
                    results TEXT NOT NULL,
                    result_count INTEGER,
                    searched_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    hit_count INTEGER DEFAULT 0
                )
            """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_search_expires ON search_cache(expires_at)
            """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_search_race ON search_cache(race_id)
            """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS page_cache (
                    url_hash TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    content TEXT NOT NULL,
                    content_length INTEGER,
                    fetched_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    hit_count INTEGER DEFAULT 0
                )
            """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_page_expires ON page_cache(expires_at)
            """
            )
            conn.commit()

    def _query_hash(self, query_text: str, race_id: Optional[str] = None) -> str:
        """Generate consistent hash for a search query."""
        key = f"{query_text}:{race_id or ''}"
        return hashlib.sha256(key.encode()).hexdigest()

    def get(self, query_text: str, race_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return the unexpired entry for a query, or None."""
        query_hash = self._query_hash(query_text, race_id)

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """
                SELECT * FROM search_cache
                WHERE query_hash = ? AND expires_at > ?
                """,
                (query_hash, datetime.now(timezone.utc).isoformat()),
            )
            row = cursor.fetchone()

            if row:
                # Update hit count
                conn.execute(
                    "UPDATE search_cache SET hit_count = hit_count + 1 WHERE query_hash = ?",
                    (query_hash,),
                )
                conn.commit()

                logger.debug(f"Search cache HIT for '{query_text[:50]}...' (hits: {row['hit_count'] + 1})")
                return {
                    "query_text": row["query_text"],
                    "race_id": row["race_id"],
                    "provider": row["provider"],
                    "results": json.loads(row["results"]),
                    "result_count": row["result_count"],
                    "searched_at": row["searched_at"],
                    "from_cache": True,
                }

        logger.debug(f"Search cache MISS for '{query_text[:50]}...'")
        return None

    def set(
        self,
        query_text: str,
        results: List[Dict[str, Any]],
        race_id: Optional[str] = None,
        provider: str = "unknown",
        ttl_hours: Optional[int] = None,
    ) -> bool:
        """Store search results; False when they cannot be serialized or written."""
        query_hash = self._query_hash(query_text, race_id)
        ttl = ttl_hours or self.default_ttl_hours
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=ttl)

        try:
            results_json = json.dumps(results, default=str)
        except (TypeError, ValueError) as e:
            logger.warning(f"Failed to serialize search results: {e}")
            return False

        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO search_cache
                    (query_hash, query_text, race_id, provider, results, result_count, searched_at, expires_at, hit_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        query_hash,
                        query_text,
                        race_id,
                        provider,
                        results_json,
                        len(results),
                        now.isoformat(),
                        expires_at.isoformat(),
                    ),
                )
                conn.commit()

            logger.debug(f"Search cached: '{query_text[:50]}...' ({len(results)} results, TTL: {ttl}h)")
            return True

        except sqlite3.Error as e:
            logger.error(f"Failed to cache search results: {e}")
            return False

    def get_page(self, url: str) -> Optional[str]:
        """Return cached page text content, or None if not found/expired."""
        url_hash = hashlib.sha256(url.encode()).hexdigest()
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT content FROM page_cache WHERE url_hash = ? AND expires_at > ?",
                (url_hash, datetime.now(timezone.utc).isoformat()),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE page_cache SET hit_count = hit_count + 1 WHERE url_hash = ?",
                    (url_hash,),
                )
                conn.commit()
                logger.debug(f"Page cache HIT: {url[:60]}")
                return row["content"]
        logger.debug(f"Page cache MISS: {url[:60]}")
        return None

    def set_page(self, url: str, content: str, ttl_hours: Optional[int] = None) -> bool:
        """Cache stripped page text content. TTL defaults to 24h (pages change faster than searches)."""
        url_hash = hashlib.sha256(url.encode()).hexdigest()
        ttl = ttl_hours or self.page_ttl_hours
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=ttl)
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO page_cache
                    (url_hash, url, content, content_length, fetched_at, expires_at, hit_count)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    """,
                    (url_hash, url, content, len(content), now.isoformat(), expires_at.isoformat()),
                )
                conn.commit()
            logger.debug(f"Page cached: {url[:60]} ({len(content)} chars, TTL: {ttl}h)")
            return True
        except sqlite3.Error as e:
            logger.error(f"Failed to cache page {url[:60]}: {e}")
            return False


class FirestoreSearchCache:
    """Cache shared by all deployed workers, whose local disks are ephemeral."""

    def __init__(self, project: Optional[str] = None, default_ttl_hours: Optional[int] = None):
        retention = RetentionConfig.from_env()
        self.default_ttl_hours = default_ttl_hours or retention.search_cache_ttl_hours
        self.page_ttl_hours = retention.page_cache_ttl_hours
        self.project = project or os.getenv("FIRESTORE_PROJECT") or os.getenv("PROJECT_ID")
        from google.cloud import firestore  # type: ignore

        self._db = firestore.Client(project=self.project) if self.project else firestore.Client()
        self._search_collection = os.getenv("SEARCH_CACHE_FIRESTORE_COLLECTION", FIRESTORE_SEARCH_CACHE_COLLECTION)
        self._page_collection = os.getenv("PAGE_CACHE_FIRESTORE_COLLECTION", FIRESTORE_PAGE_CACHE_COLLECTION)
        logger.info(
            "Search cache initialized in Firestore collection %s (TTL: %sh)",
            self._search_collection,
            self.default_ttl_hours,
        )

    def _query_hash(self, query_text: str, race_id: Optional[str] = None) -> str:
        key = f"{query_text}:{race_id or ''}"
        return hashlib.sha256(key.encode()).hexdigest()

    def _page_hash(self, url: str) -> str:
        return hashlib.sha256(url.encode()).hexdigest()

    @staticmethod
    def _active(data: Dict[str, Any], now: str) -> bool:
        expires_at = data.get("expires_at")
        if hasattr(expires_at, "isoformat"):
            expires_at = expires_at.isoformat()
        return isinstance(expires_at, str) and expires_at > now

    @staticmethod
    def _decode_results(raw: Any) -> List[Dict[str, Any]]:
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict)]
        if isinstance(raw, str):
            try:
                decoded = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return []
            return [r for r in decoded if isinstance(r, dict)] if isinstance(decoded, list) else []
        return []

    def get(self, query_text: str, race_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        query_hash = self._query_hash(query_text, race_id)
        now = datetime.now(timezone.utc).isoformat()
        try:
            doc_ref = self._db.collection(self._search_collection).document(query_hash)
            doc = doc_ref.get()
            if not getattr(doc, "exists", False):
                return None
            data = doc.to_dict() or {}
            if not self._active(data, now):
                return None
            doc_ref.update({"hit_count": int(data.get("hit_count") or 0) + 1})
            return {
                "query_text": data.get("query_text") or query_text,
                "race_id": data.get("race_id"),
                "provider": data.get("provider"),
                "results": self._decode_results(data.get("results")),
                "result_count": data.get("result_count"),
                "searched_at": data.get("searched_at"),
                "from_cache": True,
            }
        except Exception as exc:
            logger.warning("Firestore search cache read failed: %s", exc)
            return None

    def set(
        self,
        query_text: str,
        results: List[Dict[str, Any]],
        race_id: Optional[str] = None,
        provider: str = "unknown",
        ttl_hours: Optional[int] = None,
    ) -> bool:
        query_hash = self._query_hash(query_text, race_id)
        ttl = ttl_hours or self.default_ttl_hours
        now = datetime.now(timezone.utc)
        try:
            expires_at = now + timedelta(hours=ttl)
            self._db.collection(self._search_collection).document(query_hash).set(
                {
                    "query_hash": query_hash,
                    "query_text": query_text,
                    "race_id": race_id,
                    "provider": provider,
                    "results": results,
                    "result_count": len(results),
                    "searched_at": now.isoformat(),
                    "expires_at": expires_at.isoformat(),
                    "ttl_at": expires_at,
                    "hit_count": 0,
                }
            )
            return True
        except Exception as exc:
            logger.warning("Firestore search cache write failed: %s", exc)
            return False

    def get_page(self, url: str) -> Optional[str]:
        now = datetime.now(timezone.utc).isoformat()
        try:
            doc_ref = self._db.collection(self._page_collection).document(self._page_hash(url))
            doc = doc_ref.get()
            if not getattr(doc, "exists", False):
                return None
            data = doc.to_dict() or {}
            if not self._active(data, now):
                return None
            doc_ref.update({"hit_count": int(data.get("hit_count") or 0) + 1})
            content = data.get("content")
            return content if isinstance(content, str) else None
        except Exception as exc:
            logger.warning("Firestore page cache read failed: %s", exc)
            return None

    def set_page(self, url: str, content: str, ttl_hours: Optional[int] = None) -> bool:
        now = datetime.now(timezone.utc)
        ttl = ttl_hours or self.page_ttl_hours
        try:
            expires_at = now + timedelta(hours=ttl)
            self._db.collection(self._page_collection).document(self._page_hash(url)).set(
                {
                    "url_hash": self._page_hash(url),
                    "url": url,
                    "content": content,
                    "content_length": len(content),
                    "fetched_at": now.isoformat(),
                    "expires_at": expires_at.isoformat(),
                    "ttl_at": expires_at,
                    "hit_count": 0,
                }
            )
            return True
        except Exception as exc:
            logger.warning("Firestore page cache write failed: %s", exc)
            return False


# Singleton instance for easy access
_search_cache_instance: Optional[SearchCache | FirestoreSearchCache] = None


def _should_use_firestore_cache() -> bool:
    backend = os.getenv("SEARCH_CACHE_BACKEND", "").strip().lower()
    if backend:
        return backend == "firestore"
    return (
        os.getenv("STORAGE_MODE", "").strip().lower() == "gcp"
        or bool(os.getenv("FIRESTORE_PROJECT"))
        or bool(os.getenv("K_SERVICE") or os.getenv("CLOUD_RUN_SERVICE"))
    )


def get_search_cache() -> SearchCache | FirestoreSearchCache:
    """Get or create the global search cache instance."""
    global _search_cache_instance
    if _search_cache_instance is None:
        if _should_use_firestore_cache():
            try:
                _search_cache_instance = FirestoreSearchCache()
            except Exception as exc:
                if os.getenv("K_SERVICE") or os.getenv("CLOUD_RUN_SERVICE"):
                    raise RuntimeError("Firestore search cache is required for deployed pipeline workers") from exc
                logger.warning("Could not initialize Firestore search cache; falling back to SQLite: %s", exc)
                _search_cache_instance = SearchCache()
        else:
            _search_cache_instance = SearchCache()
    return _search_cache_instance
