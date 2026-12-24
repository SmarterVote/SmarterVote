"""Where officials research keeps drafts and checkpoints: a local folder or GCS.

Publishing is not here. Drafts become public only through the admin API.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from shared.config import GCS_OFFICIAL_CHECKPOINTS_PREFIX, GCS_OFFICIAL_DRAFTS_PREFIX, local_paths
from shared.official_research import validate_official_slug


def default_output_dir() -> Path:
    return local_paths.data_dir / "officials"


class LocalResearchStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else default_output_dir()

    def _path(self, folder: str, slug: str) -> Path:
        return self.root / folder / f"{validate_official_slug(slug)}.json"

    def _load(self, folder: str, slug: str) -> Optional[Dict[str, Any]]:
        path = self._path(folder, slug)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def _save(self, folder: str, slug: str, data: Dict[str, Any]) -> None:
        path = self._path(folder, slug)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Written beside the target and swapped in, so a crash cannot leave half a checkpoint.
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)

    def load_draft(self, slug: str) -> Optional[Dict[str, Any]]:
        return self._load("drafts", slug)

    def save_draft(self, slug: str, draft: Dict[str, Any]) -> None:
        self._save("drafts", slug, draft)

    def load_checkpoint(self, slug: str) -> Optional[Dict[str, Any]]:
        return self._load("checkpoints", slug)

    def save_checkpoint(self, slug: str, draft: Dict[str, Any]) -> None:
        self._save("checkpoints", slug, draft)

    def delete_checkpoint(self, slug: str) -> None:
        self._path("checkpoints", slug).unlink(missing_ok=True)


class GcsResearchStore:
    def __init__(self, client: Any, bucket: str) -> None:
        if client is None or not bucket:
            raise ValueError("officials research needs a GCS client and bucket")
        self._bucket = client.bucket(bucket)

    def _blob(self, prefix: str, slug: str) -> Any:
        return self._bucket.blob(f"{prefix}/{validate_official_slug(slug)}.json")

    def _load(self, prefix: str, slug: str) -> Optional[Dict[str, Any]]:
        blob = self._blob(prefix, slug)
        return json.loads(blob.download_as_text()) if blob.exists() else None

    def _save(self, prefix: str, slug: str, data: Dict[str, Any]) -> None:
        self._blob(prefix, slug).upload_from_string(
            json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json"
        )

    def load_draft(self, slug: str) -> Optional[Dict[str, Any]]:
        return self._load(GCS_OFFICIAL_DRAFTS_PREFIX, slug)

    def save_draft(self, slug: str, draft: Dict[str, Any]) -> None:
        self._save(GCS_OFFICIAL_DRAFTS_PREFIX, slug, draft)

    def load_checkpoint(self, slug: str) -> Optional[Dict[str, Any]]:
        return self._load(GCS_OFFICIAL_CHECKPOINTS_PREFIX, slug)

    def save_checkpoint(self, slug: str, draft: Dict[str, Any]) -> None:
        self._save(GCS_OFFICIAL_CHECKPOINTS_PREFIX, slug, draft)

    def delete_checkpoint(self, slug: str) -> None:
        blob = self._blob(GCS_OFFICIAL_CHECKPOINTS_PREFIX, slug)
        if blob.exists():
            blob.delete()
