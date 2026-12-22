"""Publish, unpublish and draft delete against an in-memory bucket: no content may be lost."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import firestore_helpers
import gcs_helpers
import pytest
from fakes import FakeBucket
from fastapi import HTTPException
from google.api_core.exceptions import ServiceUnavailable
from routers.races_admin import drafts

RACE_ID = "oh-governor-2026"
RESULT = {"status": "called", "winner_name": "Ann Lee", "as_of": "2026-11-04T03:05:00Z"}


@pytest.fixture
def bucket(monkeypatch):
    fake = FakeBucket()
    monkeypatch.setattr(gcs_helpers, "_GCS_BUCKET", "bucket")
    monkeypatch.setattr(gcs_helpers, "_get_gcs_admin", lambda: fake.client)
    fake.catalog = {}
    monkeypatch.setattr(firestore_helpers, "_fs_update_race", lambda _id, fields: fake.catalog.update(fields))
    return fake


@pytest.fixture
def request_():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(publish_service=MagicMock())))


def _retired(bucket):
    return [bucket.get(blob.name) for blob in bucket.list_blobs(f"retired/{RACE_ID}/")]


def _race(**overrides):
    return {
        "id": RACE_ID,
        "updated_utc": "2026-10-30T00:00:00Z",
        "candidates": [{"name": "Ann Lee"}, {"name": "Bob Ray"}],
        **overrides,
    }


@pytest.mark.parametrize("draft_result", [None, {**RESULT, "as_of": "2026-11-04T01:00:00Z"}])
def test_publish_removes_the_draft_when_the_live_result_is_carried_forward(bucket, draft_result):
    draft = _race(result=draft_result, description="new")
    bucket.put(f"drafts/{RACE_ID}.json", draft)
    bucket.put(f"races/{RACE_ID}.json", _race(result=RESULT))

    assert gcs_helpers.publish_race_to_gcs(RACE_ID, gcs_helpers._gcs_get_race_json(RACE_ID, "drafts")) is True
    assert bucket.get(f"drafts/{RACE_ID}.json") is None
    assert bucket.get(f"races/{RACE_ID}.json") == {**draft, "result": RESULT}


def test_result_publish_keeps_a_full_publish_that_lands_first(bucket, monkeypatch):
    monkeypatch.setattr(gcs_helpers, "validate_race_result", lambda *_a, **_k: [])
    bucket.put(f"drafts/{RACE_ID}.json", _race(result=RESULT))
    bucket.put(f"races/{RACE_ID}.json", _race(description="old"))
    bucket.before_write = [lambda: bucket.put(f"races/{RACE_ID}.json", _race(description="new"))]

    published = gcs_helpers.publish_race_result(RACE_ID)
    assert published == bucket.get(f"races/{RACE_ID}.json") == _race(description="new", result=RESULT)


def test_unpublish_turns_the_only_copy_into_a_draft(bucket, request_):
    published = _race(result=RESULT)
    bucket.put(f"races/{RACE_ID}.json", published)

    drafts.unpublish_race(request_, RACE_ID)
    assert bucket.get(f"races/{RACE_ID}.json") is None
    assert bucket.get(f"drafts/{RACE_ID}.json") == published
    assert _retired(bucket) == [published]
    assert bucket.catalog["status"] == "draft"
    assert bucket.catalog["draft_updated_at"]


def test_unpublish_keeps_an_existing_draft(bucket, request_):
    bucket.put(f"races/{RACE_ID}.json", _race(description="live"))
    bucket.put(f"drafts/{RACE_ID}.json", _race(description="draft"))

    drafts.unpublish_race(request_, RACE_ID)
    assert bucket.get(f"drafts/{RACE_ID}.json")["description"] == "draft"
    assert [copy["description"] for copy in _retired(bucket)] == ["live"]


@pytest.mark.parametrize("prefix", ["races", "drafts"])
def test_nothing_is_deleted_when_the_archive_fails(bucket, request_, prefix):
    bucket.put(f"{prefix}/{RACE_ID}.json", _race())
    bucket.fail_copies = True
    with pytest.raises(HTTPException) as failed:
        if prefix == "races":
            drafts.unpublish_race(request_, RACE_ID)
        else:
            drafts.delete_draft_race(RACE_ID)
    assert failed.value.status_code == 503
    assert bucket.get(f"{prefix}/{RACE_ID}.json") == _race()


def test_draft_delete_archives_first(bucket):
    bucket.put(f"drafts/{RACE_ID}.json", _race())
    drafts.delete_draft_race(RACE_ID)
    assert bucket.get(f"drafts/{RACE_ID}.json") is None
    assert _retired(bucket) == [_race()]


def test_a_storage_outage_is_not_reported_as_a_missing_draft(bucket):
    bucket.put(f"drafts/{RACE_ID}.json", _race())
    bucket.fail_deletes = True
    with pytest.raises(ServiceUnavailable):
        drafts.delete_draft_race(RACE_ID)
