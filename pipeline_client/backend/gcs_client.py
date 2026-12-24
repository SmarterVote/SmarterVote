"""One place to build the Google Cloud Storage client."""

from __future__ import annotations

import logging
import threading
from typing import Any, Optional

logger = logging.getLogger("pipeline")

_client: Optional[Any] = None
_lock = threading.Lock()


def get_gcs_client() -> Optional[Any]:
    """Return a lazily built, process-wide GCS client, or None if unavailable.

    Returns None rather than raising when the library is missing or credentials
    cannot be resolved: callers run in local mode without GCS, and every call
    site already branches on a falsy client. The reason is logged once.
    """
    global _client
    if _client is not None:
        return _client
    with _lock:
        if _client is not None:  # another thread won the race
            return _client
        try:
            from google.cloud import storage  # type: ignore

            _client = storage.Client()
        except ImportError:
            logger.warning("google-cloud-storage is not installed; GCS features are unavailable")
            return None
        except Exception as exc:  # credentials missing, metadata server unreachable
            logger.warning("GCS client init failed: %s", exc)
            return None
    return _client


def reset_gcs_client() -> None:
    """Drop the memoized client. For tests; harmless in production."""
    global _client
    with _lock:
        _client = None
