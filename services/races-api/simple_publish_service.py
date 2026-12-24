"""Reads published race data from GCS, or from local files in development."""

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import gcs_helpers
from ttl_cache import TTLCache

from shared.config import NON_RACE_CATALOG_IDS

logger = logging.getLogger("races_api")

_DEFAULT_CACHE_TTL = 300
_SUMMARIES_BLOB = "races/summaries.json"
_CLOUD_RUNTIME_VARS = ("GOOGLE_CLOUD_PROJECT", "CLOUD_RUN_SERVICE", "K_SERVICE", "GAE_APPLICATION")


def _valid_index(payload: Any, source: Any) -> Optional[List[Dict]]:
    if not isinstance(payload, list):
        logger.warning("Ignoring invalid summaries index %s", source)
        return None
    return [item for item in payload if isinstance(item, dict) and item.get("id")]


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Could not read %s", path, exc_info=True)
        return None


class SimplePublishService:
    """Published races and their summaries; cloud reads are cached for ``CACHE_TTL_SECONDS`` (0 disables)."""

    def __init__(self, data_directory: str = "data/published/"):
        # Never create the GCS client here: this runs at import, and a slow metadata server would hold the
        # port closed past Cloud Run's startup probe (that was a 45-minute outage).
        self.data_directory = Path(data_directory)
        self.data_directory.mkdir(parents=True, exist_ok=True)
        self.cloud_configured = bool(gcs_helpers._GCS_BUCKET) and any(os.getenv(name) for name in _CLOUD_RUNTIME_VARS)
        self.cache_ttl = int(os.getenv("CACHE_TTL_SECONDS", str(_DEFAULT_CACHE_TTL)))
        self._race_cache = TTLCache(self.cache_ttl)
        self._summaries_cache = TTLCache(self.cache_ttl)
        logger.info(
            "SimplePublishService: local=%s, cloud=%s, cache_ttl=%ds",
            self.data_directory,
            self.cloud_configured,
            self.cache_ttl,
        )

    def clear_cache(self) -> None:
        """Discard all cached race data; the next request re-fetches from GCS."""
        self._race_cache.clear()
        self._summaries_cache.clear()

    def get_published_races(self) -> List[str]:
        """List published race IDs from the summaries index."""
        return sorted(str(summary["id"]) for summary in self.get_race_summaries())

    def get_race_summaries(self) -> List[Dict]:
        """Return cached race summaries."""
        return self._summaries_cache.get_or_load("summaries", self.get_race_summaries_fresh)

    def get_race_summaries_fresh(self) -> List[Dict]:
        """Read the summaries index from storage, for admin actions that must see races published moments ago."""
        return self._load_cloud_summaries() if self.cloud_configured else self._load_local_summaries()

    def get_race_data(self, race_id: str) -> Optional[Dict]:
        """Return one published race from GCS, else from local files."""
        if self.cloud_configured:
            data = self._race_cache.get_or_load(race_id, lambda: self._load_cloud_race(race_id))
            if data:
                return data
        return self._load_local_race(race_id)

    def _load_cloud_summaries(self) -> List[Dict]:
        try:
            blob = gcs_helpers._bucket().blob(_SUMMARIES_BLOB)
            indexed = _valid_index(json.loads(blob.download_as_text()), _SUMMARIES_BLOB)
        except Exception:
            logger.warning("Error reading %s from GCS", _SUMMARIES_BLOB, exc_info=True)
            indexed = None
        return indexed or []

    @staticmethod
    def _load_cloud_race(race_id: str) -> Optional[Dict]:
        try:
            return gcs_helpers._gcs_get_race_json(race_id, "races")
        except Exception as exc:
            logger.warning("Error reading race %s from GCS: %s", race_id, exc)
            return None

    def _load_local_summaries(self) -> List[Dict]:
        index_path = self.data_directory / "summaries.json"
        if index_path.exists():
            indexed = _valid_index(_read_json(index_path), index_path)
            if indexed is not None:
                return indexed
        summaries: List[Dict] = []
        for path in sorted(self.data_directory.glob("*.json")):
            race = _read_json(path) if path.name != "summaries.json" else None
            if isinstance(race, dict) and isinstance(race.get("race_json"), dict):
                race = race["race_json"]
            if not isinstance(race, dict):
                continue
            race_id = str(race.get("id") or path.stem)
            if race_id not in NON_RACE_CATALOG_IDS:
                summaries.append(gcs_helpers._summary_from_race_data(race_id, race))
        return summaries

    def _load_local_race(self, race_id: str) -> Optional[Dict]:
        # Defense in depth: routes validate race IDs, but never read outside the data directory.
        base_dir = self.data_directory.resolve()
        path = (base_dir / f"{race_id}.json").resolve()
        if path.parent != base_dir:
            logger.warning("Rejected race id resolving outside data directory: %r", race_id)
            return None
        if path.exists():
            data = _read_json(path)
            return data.get("race_json", data) if isinstance(data, dict) else None
        # Pipeline artifacts wrap the race and are named after the run.
        for candidate in self.data_directory.glob("*.json"):
            data = _read_json(candidate) if candidate.name != "summaries.json" else None
            if isinstance(data, dict) and "race_json" in data and data.get("race_id") == race_id:
                return data["race_json"]
        return None
