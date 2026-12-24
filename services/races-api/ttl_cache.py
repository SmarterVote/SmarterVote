"""A small thread-safe cache for storage reads."""

import threading
import time
from typing import Any, Callable, Dict, Hashable, Tuple


class TTLCache:
    """Caches loaded values. Loads run one at a time, so concurrent misses share a fetch."""

    def __init__(self, ttl_seconds: float):
        self.ttl_seconds = ttl_seconds
        self._entries: Dict[Hashable, Tuple[Any, float]] = {}
        self._generation = 0
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()

    def get(self, key: Hashable) -> Any:
        with self._lock:
            value, expires_at = self._entries.get(key, (None, 0.0))
            return value if time.monotonic() < expires_at else None

    def get_or_load(self, key: Hashable, load: Callable[[], Any]) -> Any:
        """Return the cached value, or ``load()``; None is never cached."""
        value = self.get(key)
        if value is not None:
            return value
        with self._load_lock:
            value = self.get(key)
            if value is not None:
                return value
            generation = self._generation
            value = load()
            with self._lock:
                # A load that clear() overtook may hold data from before the write that cleared the cache.
                if value is not None and self.ttl_seconds > 0 and generation == self._generation:
                    self._entries[key] = (value, time.monotonic() + self.ttl_seconds)
            return value

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()
