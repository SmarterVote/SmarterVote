import json
from unittest.mock import MagicMock

import pytest

from pipeline_client.backend import artifacts

RUN = {
    "run_id": "run-1",
    "race_id": "ga-senate-2026",
    "options": {"goal": "x", "deadline_at": 1.0},
    "output": {"status": "draft"},
    "run_started_utc": "2026-01-01T00:00:00+00:00",
    "duration_ms": 5,
}
EXPECTED = {
    "step": "agent",
    "input": {"race_id": "ga-senate-2026"},
    "options": {"goal": "x"},
    "output": {"status": "draft"},
    "run_started_utc": "2026-01-01T00:00:00+00:00",
    "duration_ms": 5,
    "run_id": "run-1",
}


def test_local_mode_writes_a_file(monkeypatch, tmp_path):
    monkeypatch.setattr(artifacts.settings, "storage_mode", "local")
    monkeypatch.setattr(artifacts.settings, "artifacts_dir", tmp_path / "artifacts")
    artifact_id = artifacts.save_run_artifact(**RUN)
    assert json.loads((tmp_path / "artifacts" / f"{artifact_id}.json").read_text()) == EXPECTED


def test_gcp_mode_uploads_and_never_falls_back_to_local_disk(monkeypatch, tmp_path):
    client = MagicMock()
    monkeypatch.setattr(artifacts.settings, "storage_mode", "gcp")
    monkeypatch.setattr(artifacts.settings, "gcs_bucket", "bucket")
    monkeypatch.setattr(artifacts.settings, "artifacts_dir", tmp_path)
    monkeypatch.setattr(artifacts, "get_gcs_client", lambda: client)
    artifact_id = artifacts.save_run_artifact(**RUN)
    client.bucket.return_value.blob.assert_called_once_with(f"artifacts/{artifact_id}.json")
    upload = client.bucket.return_value.blob.return_value.upload_from_string.call_args
    assert json.loads(upload.args[0]) == EXPECTED

    monkeypatch.setattr(artifacts, "get_gcs_client", lambda: None)
    with pytest.raises(RuntimeError):
        artifacts.save_run_artifact(**RUN)
    assert list(tmp_path.iterdir()) == []
