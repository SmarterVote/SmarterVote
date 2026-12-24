"""Officials items on the pipeline queue, the MCP tools, and the deploy step."""

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import pipeline_client.worker as worker
from pipeline_client.agent.officials import engine
from pipeline_client.backend import official_processor
from pipeline_client.backend import queue_processor as qp
from pipeline_client.officials_store import GcsResearchStore
from shared.live_prices import LivePriceError
from smartervote_mcp import app as mcp_app
from smartervote_mcp.tools import officials as mcp_officials
from tests.official_fixtures import catalog_prices, real_directory
from tests.test_queue_worker import _fs_mock

REPO = Path(__file__).resolve().parents[1]


def item(**changes):
    options = {"steps": ["summary", "review"], "max_usd": 1.0, "max_usd_per_official": 0.5, "fresh": True}
    return {
        "kind": "official",
        "runner": "officials",
        "slug": "terry-star",
        "record": real_directory().records["terry-star"].model_dump(mode="json"),
        "options": {**options, **changes.pop("options", {})},
        "batch_id": "b1",
        "status": "running",
        "lease_owner": "me",
        **changes,
    }


async def process(data, monkeypatch, result=None, prices=None):
    db, item_ref, run_ref, race_ref = _fs_mock(data)
    collections = db.collection.side_effect
    db.collection.side_effect = lambda name: MagicMock() if name == "official_spend" else collections(name)
    research = AsyncMock(return_value=result or engine.RunResult("terry-star", "completed", {}, 0.12))
    monkeypatch.setattr(engine, "research_official", research)
    monkeypatch.setattr(official_processor, "fetch_live_prices", prices or catalog_prices)
    reason = await qp.process_claimed_item(db, MagicMock(), "bucket", "item-1", data, "me", runner="officials")
    run_ref.update.assert_not_called()
    race_ref.set.assert_not_called()
    race_ref.update.assert_not_called()
    updates = [call.args[0] for call in item_ref.update.call_args_list if "status" in call.args[0]]
    return reason, updates[-1], research


@pytest.mark.asyncio
async def test_item_runs_under_its_caps_and_never_touches_race_records(monkeypatch):
    reason, update, research = await process(item(), monkeypatch)
    assert reason is None and update["status"] == "completed" and update["spent_usd"] == 0.12
    guard = research.await_args.kwargs["guard"]
    assert (guard.batch_id, guard.batch_cap, guard.official_cap) == ("b1", 1_000_000, 500_000)
    assert research.await_args.kwargs["fresh"] is True


@pytest.mark.asyncio
async def test_a_second_lease_continues_instead_of_starting_over(monkeypatch):
    monkeypatch.setattr(GcsResearchStore, "load_draft", lambda self, slug: None)
    _, _, research = await process(item(lease_attempts=1), monkeypatch)
    assert research.await_args.kwargs["fresh"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("changes, runs", [({}, False), ({"batch_id": "older"}, True), ({"complete": False}, True)])
async def test_a_second_lease_of_finished_research_is_closed_without_paying(monkeypatch, changes, runs):
    draft = {
        "pipeline_state": {"complete": changes.get("complete", True), "steps": ["identity", "summary", "review"]},
        "agent_metrics": {"batch_id": changes.get("batch_id", "b1"), "cost_usd": 0.3},
    }
    monkeypatch.setattr(GcsResearchStore, "load_draft", lambda self, slug: draft)
    reason, update, research = await process(item(lease_attempts=1), monkeypatch)
    assert reason is None and update["status"] == "completed"
    assert research.await_count == int(runs)
    assert update["spent_usd"] == (0.12 if runs else 0.3)


@pytest.mark.asyncio
async def test_a_reached_cap_fails_the_item_as_budget(monkeypatch):
    from pipeline_client.agent.spend_guard import SpendCapExceeded

    stopped = engine.RunResult("terry-star", "stopped_at_cap", {}, 0.5, "cap reached", SpendCapExceeded("cap reached"))
    reason, update, _ = await process(item(), monkeypatch, stopped)
    assert reason == "budget_exhausted" and update["status"] == "failed" and "checkpoint" in update["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"options": {"max_usd": 0}}, {"batch_id": "../x"}, {"record": None}, "prices"])
async def test_a_bad_item_or_missing_prices_spends_nothing(monkeypatch, bad):
    def down():
        raise LivePriceError("no list")

    data = item() if bad == "prices" else item(**bad)
    _, update, research = await process(data, monkeypatch, prices=down if bad == "prices" else None)
    assert update["status"] == "failed" and update["error"]
    research.assert_not_awaited()


def test_only_the_local_worker_takes_officials_and_races_come_first(monkeypatch):
    queues = {"local": [("race", {"runner": "local"})], "officials": [("official", {"runner": "officials"})] * 3}
    monkeypatch.setattr(worker, "_pending_items", lambda db, runner, limit: queues.get(runner, []))
    monkeypatch.setattr(worker, "_ONCE", False)
    monkeypatch.setattr(worker, "_RUNNER", "local")
    assert [name for name, _ in worker._next_items(None, 2)] == ["race", "official"]
    assert [name for name, _ in worker._next_items(None, 1)] == ["race"]
    monkeypatch.setattr(worker, "_RUNNER", "cloud_run")
    assert worker._next_items(None, 5) == []


def test_gcs_store_paths():
    client = MagicMock()
    store = GcsResearchStore(client, "bucket")
    store.save_draft("terry-star", {})
    store.save_checkpoint("terry-star", {})
    names = [call.args[0] for call in client.bucket.return_value.blob.call_args_list]
    assert names == ["official_drafts/terry-star.json", "checkpoints/officials/terry-star.json"]
    with pytest.raises(ValueError):
        store.load_draft("../races/x")


# -- MCP ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_queue_is_an_estimate_unless_told_to_execute():
    client = MagicMock(post=AsyncMock(return_value={}))
    with patch.object(mcp_app, "races_api", return_value=client):
        await mcp_officials.queue_officials(["terry-star"], ["summary"], 1.0)
        assert client.post.await_args.kwargs["json"]["dry_run"] is True
        await mcp_officials.queue_officials(["terry-star"], ["summary"], 1.0, execute=True)
        assert client.post.await_args.kwargs["json"]["dry_run"] is False
        calls = client.post.await_count
        for slugs, steps, cap in (
            (["terry-star"], [], 1.0),
            (["terry-star"], ["issues"], 1.0),
            (["terry-star"], ["summary"], 0),
            (["terry-star"], ["summary"], float("nan")),
            ([], ["summary"], 1.0),
            (["x"] * 11, ["summary"], 1.0),
            (["../x"], ["summary"], 1.0),
        ):
            with pytest.raises(ValueError):
                await mcp_officials.queue_officials(slugs, steps, cap, execute=True)
        for call in (mcp_officials.unpublish_official("terry-star"), mcp_officials.publish_official("../x")):
            with pytest.raises(ValueError):
                await call
        assert client.post.await_count == calls


# -- deploy ------------------------------------------------------------------


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_deploy_strips_internal_fields_and_tolerates_none(tmp_path):
    script = REPO / "web/scripts/prepare-public-data.mjs"
    module = script.as_uri()

    def prepare():
        code = f"import {{ prepareOfficialResearch }} from {json.dumps(module)}; console.log(prepareOfficialResearch({json.dumps(str(tmp_path))}))"
        return subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60)

    assert prepare().stdout.strip() == "0"
    folder = tmp_path / "official_research"
    folder.mkdir()
    assert prepare().stdout.strip() == "0"
    path = folder / "terry-star.json"
    path.write_text(json.dumps({"slug": "terry-star", "pipeline_state": {}, "agent_metrics": {}, "summary": "x"}))
    assert prepare().stdout.strip() == "1"
    assert json.loads(path.read_text()) == {"slug": "terry-star", "summary": "x"}
    path.write_text(json.dumps({"slug": "someone-else"}))
    assert prepare().returncode != 0


def test_workflow_copies_officials_only_from_the_published_folder():
    workflow = (REPO / ".github/workflows/cloudflare-deploy.yaml").read_text(encoding="utf-8")
    assert "/officials/*.json" in workflow and "official_drafts" not in workflow
