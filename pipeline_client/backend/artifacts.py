"""The audit artifact saved for each completed run."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pipeline_client.backend.gcs_client import get_gcs_client
from pipeline_client.backend.settings import settings
from shared.config import GCS_ARTIFACTS_PREFIX


def save_run_artifact(
    *,
    run_id: str,
    race_id: str,
    options: Dict[str, Any],
    output: Optional[Dict[str, Any]],
    run_started_utc: str,
    duration_ms: int,
) -> str:
    """Save to GCS in gcp storage mode, else to the local artifacts folder; returns the artifact id."""
    artifact_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-agent-{uuid.uuid4().hex[:8]}"
    body = json.dumps(
        {
            "step": "agent",
            "input": {"race_id": race_id},
            "options": {key: value for key, value in options.items() if key != "deadline_at"},
            "output": output,
            "run_started_utc": run_started_utc,
            "duration_ms": duration_ms,
            "run_id": run_id,
        },
        indent=2,
        default=str,
    )
    if settings.storage_mode == "gcp":
        client = get_gcs_client()
        if client is None or not settings.gcs_bucket:
            raise RuntimeError("STORAGE_MODE=gcp needs a bucket and a storage client to save run artifacts")
        blob = client.bucket(settings.gcs_bucket).blob(f"{GCS_ARTIFACTS_PREFIX}/{artifact_id}.json")
        blob.upload_from_string(body, content_type="application/json")
    else:
        settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
        (settings.artifacts_dir / f"{artifact_id}.json").write_text(body, encoding="utf-8")
    return artifact_id
