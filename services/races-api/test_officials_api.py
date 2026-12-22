"""Admin endpoints for officials research: estimate, queue, drafts, publish, unpublish."""

import copy
import json
from unittest.mock import MagicMock, patch

import pytest
from auth import verify_token
from routers import officials as officials_router

from shared.live_prices import LivePriceError
from tests.official_fixtures import catalog_prices, real_directory
from tests.test_official_research import publishable_draft

BODY = {"slugs": ["terry-star", "mel-mayor"], "steps": ["summary", "review"], "max_usd": 1.0}


class Blobs(dict):
    """The bucket, as gcs_helpers sees it: {(prefix, slug): document}."""

    def get_json(self, slug, prefix):
        return copy.deepcopy(self.get((prefix, slug)))

    def put_json(self, slug, prefix, data):
        self[(prefix, slug)] = json.loads(json.dumps(data))
        return True

    def delete_json(self, slug, prefix):
        return self.pop((prefix, slug), None) is not None

    def ids(self, prefix):
        return [slug for where, slug in self if where == prefix]

    def archive(self, slug, prefix, label):
        if (prefix, slug) in self:
            self[("retired", slug)] = self[(prefix, slug)]
        return (prefix, slug) in self


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("SKIP_AUTH", "true")
    import main
    from fastapi.testclient import TestClient

    db = MagicMock()
    db.collection.return_value.where.return_value.limit.return_value.stream.return_value = []
    budget = {"left_usd": 9.0, "total_cap_usd": 10.0}
    blobs = Blobs()
    with (
        patch("firestore_helpers._get_fs", return_value=db),
        patch.object(officials_router, "_load_directory", return_value=real_directory()),
        patch.object(officials_router, "try_live_prices", return_value=(catalog_prices(), "")) as prices,
        patch.object(officials_router, "FirestoreSpendLedger") as ledger,
        patch("gcs_helpers._gcs_get_race_json", side_effect=blobs.get_json),
        patch("gcs_helpers._gcs_put_race_json", side_effect=blobs.put_json),
        patch("gcs_helpers._gcs_delete_race_json", side_effect=blobs.delete_json),
        patch("gcs_helpers._gcs_list_race_ids", side_effect=blobs.ids),
        patch("gcs_helpers._gcs_archive_active_if_present", side_effect=blobs.archive),
    ):
        ledger.return_value.summary.return_value = budget
        client = TestClient(main.app)
        client.db, client.blobs, client.budget, client.prices = db, blobs, budget, prices
        yield client


def _queued(api):
    return [call.args[0] for call in api.db.collection.return_value.document.return_value.set.call_args_list]


def test_endpoints_need_a_login():
    assert officials_router.router.routes
    for route in officials_router.router.routes:
        assert verify_token in [dependency.dependency for dependency in route.dependencies], route.path


def test_queue_is_an_estimate_by_default(api):
    body = api.post("/api/officials/queue", json=BODY).json()
    assert body["dry_run"] and body["queued"] == [] and body["plan"]["expected_usd"] > 0
    assert _queued(api) == []


def test_queue_writes_items_the_worker_can_run(api):
    body = api.post("/api/officials/queue", json={**BODY, "dry_run": False}).json()
    items = _queued(api)
    assert [item["slug"] for item in items] == BODY["slugs"] and len(body["queued"]) == 2
    for item in items:
        assert (item["kind"], item["runner"], item["batch_id"]) == ("official", "officials", body["batch_id"])
        assert item["options"]["max_usd"] == 1.0 and item["options"]["max_usd_per_official"] == 0.4
        assert "race_id" not in item and "run_id" not in item


@pytest.mark.parametrize(
    "change, status",
    [
        ({"max_usd": None}, 422),
        ({"max_usd": 0}, 422),
        ({"steps": []}, 422),
        ({"steps": ["issues"]}, 422),
        ({"slugs": []}, 422),
        ({"slugs": ["a"] * 11}, 422),
        ({"slugs": ["../races/x"]}, 422),
        ({"slugs": ["nobody-here"]}, 404),
        ({"baselines": {"tom-cotton": "ar-senate-2026"}}, 422),
        ({"baselines": {"terry-star": "../x"}}, 422),
    ],
)
def test_queue_refuses(api, change, status):
    response = api.post("/api/officials/queue", json={**BODY, "dry_run": False, **change})
    assert response.status_code == status and _queued(api) == []


def test_queue_refuses_without_money_prices_or_when_busy(api):
    execute = {**BODY, "dry_run": False}
    stream = api.db.collection.return_value.where.return_value.limit.return_value.stream
    stream.return_value = [MagicMock(to_dict=lambda: {"kind": "official", "slug": "terry-star"})]
    assert api.post("/api/officials/queue", json=execute).status_code == 409
    stream.return_value = []
    api.prices.return_value = (None, "no list")
    assert api.post("/api/officials/queue", json=execute).status_code == 503
    api.prices.return_value = (MagicMock(require=MagicMock(side_effect=LivePriceError("missing"))), "")
    assert api.post("/api/officials/queue", json=execute).status_code == 503
    api.prices.return_value = (catalog_prices(), "")
    api.budget["left_usd"] = 0
    assert api.post("/api/officials/queue", json=execute).status_code == 409
    assert _queued(api) == []


def test_publish_and_unpublish(api):
    api.blobs[("official_drafts", "terry-star")] = publishable_draft()
    shown = api.get("/api/officials/drafts/terry-star").json()
    assert shown["publishable"] and shown["blocker"] is None
    assert api.post("/api/officials/terry-star/publish").status_code == 200
    published = api.blobs[("officials", "terry-star")]
    assert not {"pipeline_state", "agent_metrics"} & set(published)
    assert api.get("/api/officials/drafts").json() == {"drafts": ["terry-star"], "published": ["terry-star"]}
    assert api.post("/api/officials/terry-star/unpublish").status_code == 200
    assert ("officials", "terry-star") not in api.blobs and ("official_drafts", "terry-star") in api.blobs
    assert api.post("/api/officials/terry-star/unpublish").status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"validation_grade": None}, {"summary": ""}, {"pipeline_state": {}}, {"office_label": "Mayor, Elmville, Arkansas"}],
)
def test_publish_refuses(api, change):
    api.blobs[("official_drafts", "terry-star")] = {**publishable_draft(), **change}
    assert api.post("/api/officials/terry-star/publish").status_code == 409
    assert ("officials", "terry-star") not in api.blobs


@pytest.mark.parametrize("slug", ["Terry", "a--b", "a.json", "..%2Fraces"])
def test_bad_slugs(api, slug):
    assert api.get(f"/api/officials/drafts/{slug}").status_code in (400, 404)
    assert api.post(f"/api/officials/{slug}/publish").status_code in (400, 404)
    assert api.post(f"/api/officials/{slug}/unpublish").status_code in (400, 404)


@pytest.mark.parametrize(
    "change, blocker",
    [
        ({"validation_grade": None}, "Draft has not passed review"),
        ({"summary": 5}, "Draft does not match the schema: summary: Input should be a valid string"),
    ],
)
def test_draft_says_what_blocks_it(api, change, blocker):
    api.blobs[("official_drafts", "terry-star")] = {**publishable_draft(), **change}
    shown = api.get("/api/officials/drafts/terry-star").json()
    assert not shown["publishable"] and shown["blocker"] == blocker
    assert api.post("/api/officials/terry-star/publish").json()["detail"] == blocker
