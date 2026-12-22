"""Shared storage names and repository-root-relative local paths."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

GCS_DRAFTS_PREFIX = "drafts"
GCS_RACES_PREFIX = "races"
GCS_RETIRED_PREFIX = "retired"
GCS_ARTIFACTS_PREFIX = "artifacts"
GCS_CHECKPOINTS_PREFIX = "checkpoints"
GCS_OFFICIAL_DRAFTS_PREFIX = "official_drafts"
GCS_OFFICIALS_PREFIX = "officials"
GCS_OFFICIAL_CHECKPOINTS_PREFIX = f"{GCS_CHECKPOINTS_PREFIX}/officials"

# Every Firestore collection the system reads or writes. Import these rather
# than spelling the name inline: `tests/test_firestore_collection_names.py`
# fails on a bare `collection("...")` anywhere in the tree, so the set below is
# the whole vocabulary and a rename lands in one place.
FIRESTORE_QUEUE_COLLECTION = "pipeline_queue"
FIRESTORE_RUNS_COLLECTION = "pipeline_runs"
FIRESTORE_RATE_LIMITS_COLLECTION = "rate_limits"
FIRESTORE_RACES_COLLECTION = "races"
FIRESTORE_SEARCH_CACHE_COLLECTION = "search_cache"
FIRESTORE_PAGE_CACHE_COLLECTION = "page_cache"
FIRESTORE_METRICS_COLLECTION = "pipeline_metrics"
FIRESTORE_ANALYTICS_EVENTS_COLLECTION = "analytics_events"
FIRESTORE_RESEARCH_CHECKPOINTS_COLLECTION = "research_checkpoints"
FIRESTORE_OFFICIAL_SPEND_COLLECTION = "official_spend"

# Queue items for officials research carry this runner, not "local": a worker
# image built before officials existed would otherwise lease one as a race.
OFFICIALS_RUNNER = "officials"
OFFICIAL_QUEUE_KIND = "official"

# Non-race aggregate documents that historically shared the race catalog's
# storage prefixes/collection. They must never be surfaced, admitted, or
# backfilled as contests, and no API may accept them as a race_id: a request
# for race "summaries" addresses races/summaries.json, the public index, so an
# unpublish or delete of it would wipe every published race from the site.
NON_RACE_CATALOG_IDS = frozenset({"chamber_forecasts", "results", "summaries"})

# Subcollections, nested under a document rather than at the root. Named apart
# because `runs` is a child of a race document and is a different thing from the
# top-level `pipeline_runs`; the two are easy to confuse at a call site.
FIRESTORE_RACE_RUNS_SUBCOLLECTION = "runs"
FIRESTORE_RUN_LOGS_SUBCOLLECTION = "logs"


@dataclass(frozen=True)
class LocalPaths:
    repo_root: Path
    data_dir: Path
    drafts_dir: Path
    published_dir: Path
    retired_dir: Path
    artifacts_dir: Path
    cache_dir: Path
    metrics_db_path: Path

    @classmethod
    def resolve(cls, repo_root: str | Path | None = None) -> "LocalPaths":
        configured_root = repo_root or os.getenv("SMARTERVOTE_REPO_ROOT")
        root = Path(configured_root).expanduser().resolve() if configured_root else Path(__file__).resolve().parents[1]
        data = root / "data"
        return cls(
            repo_root=root,
            data_dir=data,
            drafts_dir=data / GCS_DRAFTS_PREFIX,
            published_dir=data / "published",
            retired_dir=data / GCS_RETIRED_PREFIX,
            artifacts_dir=root / "pipeline_client" / "artifacts",
            cache_dir=data / "cache",
            metrics_db_path=data / "pipeline_metrics.db",
        )


local_paths = LocalPaths.resolve()
