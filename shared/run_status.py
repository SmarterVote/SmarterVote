"""Status values and age rules for run, queue and race documents."""

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from shared.pipeline_config import RetentionConfig
from shared.race_catalog import _coerce_datetime as coerce_datetime

# Queue items and runs wait as "pending"; race documents call the same state "queued".
ACTIVE_STATUSES = frozenset({"pending", "running"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "continued"})
ACTIVE_RACE_STATUSES = frozenset({"queued", "running"})
INACTIVE_RACE_STATUSES = frozenset({"idle", "draft", "published", "empty", "failed", "cancelled"})

# Mirrored by RunStatus (also used for steps, which can be skipped) and RaceStatusType in web/src/lib/types.ts.
RUN_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES | {"skipped"}
RACE_STATUSES = ACTIVE_RACE_STATUSES | INACTIVE_RACE_STATUSES

STALE_ACTIVE_RUN_SECONDS = int(os.getenv("STALE_ACTIVE_RUN_SECONDS", "7200"))

_ACTIVITY_FIELDS = (
    "activity_at",
    "completed_at",
    "lease_renewed_at",
    "progress_updated_at",
    "updated_at",
    "started_at",
    "created_at",
)
_RETENTION = RetentionConfig.from_env()


def latest_activity_at(data: Dict[str, Any]) -> datetime | None:
    """The newest timestamp on a run or queue document."""
    return max(filter(None, (coerce_datetime(data.get(field)) for field in _ACTIVITY_FIELDS)), default=None)


def is_stale(data: Dict[str, Any], now: datetime) -> bool:
    """True after two quiet hours. Only meaningful for running work: a pending item may wait any time."""
    activity_at = latest_activity_at(data)
    return activity_at is None or now - activity_at > timedelta(seconds=STALE_ACTIVE_RUN_SECONDS)


def has_live_lease(item: Dict[str, Any], now: datetime) -> bool:
    """True while a worker holds a queue item; it keeps renewing even when a long model call is quiet."""
    expires_at = coerce_datetime(item.get("lease_expires_at"))
    return item.get("status") == "running" and expires_at is not None and expires_at > now


def queue_ttl_at(now: datetime | None = None) -> datetime:
    """When a finished queue item may be deleted."""
    return (now or datetime.now(timezone.utc)) + timedelta(days=_RETENTION.completed_queue_days)


def log_sort_key(entry: Dict[str, Any]) -> tuple[float, str]:
    """Ascending sort key across the ``timestamp``, numeric ``ts`` and id-only log schemas."""
    logged_at = coerce_datetime(entry.get("timestamp"))
    if logged_at:
        return (logged_at.timestamp(), "")
    if isinstance(entry.get("ts"), (int, float)):
        return (float(entry["ts"]), "")
    return (0.0, str(entry.get("id") or ""))
