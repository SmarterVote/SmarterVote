"""The officials command line: dry run by default, no spending without a cap and live prices."""

import json
import socket
from unittest.mock import AsyncMock, patch

import dotenv
import httpx
import pytest

from pipeline_client import officials
from pipeline_client.agent import review
from pipeline_client.agent.officials import engine
from shared import live_prices
from shared.model_catalog import MODEL_CATALOG
from shared.official_directory import default_data_dir
from shared.spend_ledger import FileSpendLedger
from tests.official_fixtures import arkansas_file
from tests.test_official_research import publishable_draft


def price_list(**changes):
    rows = {
        model: {"prompt": str(spec.input_per_m / 1e6), "completion": str(spec.output_per_m / 1e6)}
        for model, spec in MODEL_CATALOG.items()
    }
    rows.update(changes)
    return {"data": [{"id": model, "pricing": pricing} for model, pricing in rows.items() if pricing is not None]}


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    (data / "states").mkdir(parents=True)
    (data / "officials.json").write_text((default_data_dir() / "officials.json").read_text(encoding="utf-8"), encoding="utf-8")
    (data / "states" / "ar.json").write_text(json.dumps(arkansas_file()), encoding="utf-8")
    monkeypatch.setenv("OFFICIALS_DATA_DIR", str(data))
    monkeypatch.delenv("FIRESTORE_PROJECT", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setenv("SEARLO_API_KEY", "test")
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *_, **__: False)
    monkeypatch.setattr(officials, "FileSpendLedger", lambda: FileSpendLedger(tmp_path / "ledger.json"))
    monkeypatch.setattr(live_prices, "_download", price_list)

    def no_network(*_, **__):
        raise AssertionError("the network was used")

    monkeypatch.setattr(socket.socket, "connect", no_network)

    def run(*args):
        code = officials.main([str(arg) for arg in args])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    run.tmp, run.data = tmp_path, data
    return run


CITY = ("research", "--state", "AR", "--city", "Elmville", "--us-house-district", 3)


def test_dry_run_is_the_default_and_leaves_nothing_behind(cli, monkeypatch):
    monkeypatch.setattr(engine, "research_official", AsyncMock(side_effect=AssertionError("research started")))
    code, text = cli(*CITY)
    assert code == 0
    for expected in ("Mel Mayor", "May represent this place", "Ann Ten", "Steps:", "Models:", "Under $10.00", "Dry run"):
        assert expected in text
    assert text.index("Mel Mayor") < text.index("Sam Supreme")
    assert not (cli.tmp / "ledger.json").exists()


def test_dry_run_names_changed_prices_and_survives_without_them(cli, monkeypatch):
    model = "deepseek/deepseek-v4.1-flash-1214"
    monkeypatch.setattr(
        live_prices, "_download", lambda: price_list(**{model: {"prompt": "0.000009", "completion": "0.000009"}})
    )
    assert "price changed: deepseek/deepseek-v4.1-flash-1214" in cli(*CITY)[1]

    def down():
        raise httpx.ConnectError("down")

    monkeypatch.setattr(live_prices, "_download", down)
    code, text = cli(*CITY)
    assert code == 0 and "would refuse to run" in text


@pytest.mark.parametrize(
    "args", [(), ("--max-usd", 0), ("--max-usd", -1), ("--max-usd", "nan"), ("--max-usd", 1, "--steps", "issues")]
)
def test_execute_refuses_without_a_real_cap_or_review(cli, args):
    code, text = cli("research", "--slug", "terry-star", "--execute", *args)
    assert code == 2 and "error:" in text


@pytest.mark.parametrize("listing", ["down", "missing"])
def test_execute_refuses_without_live_prices(cli, monkeypatch, listing):
    def download():
        if listing == "down":
            raise httpx.ConnectError("down")
        return price_list(**{"x-ai/grok-4.7": None})

    monkeypatch.setattr(live_prices, "_download", download)
    with patch.object(engine, "research_official", AsyncMock()) as research:
        code, text = cli("research", "--slug", "terry-star", "--execute", "--max-usd", 1)
    assert code == 2 and "live price" in text
    research.assert_not_awaited()


def test_execute_runs_with_the_guard_label_and_models(cli):
    seen = {}

    async def fake(record, **options):
        seen.update(options, record=record)
        return engine.RunResult(record.slug, "completed", {"agent_metrics": {}}, 0.0)

    with patch.object(engine, "research_official", fake):
        code, _ = cli(
            "research", "--slug", "terry-star", "--execute", "--max-usd", 1, "--output", cli.tmp / "out",
            "--model-profile", "premium", "--model", "small=mistralai/mistral-5-flash", "--run-label", "strong",
        )  # fmt: skip
    assert code == 0
    assert seen["store"].root == cli.tmp / "out" / "runs" / "strong"
    assert seen["models"]["small"] == "mistralai/mistral-5-flash"
    assert seen["guard"].batch_cap == 1_000_000 and seen["guard"].official_cap == 400_000


def test_batch_stops_when_the_shared_money_is_gone_but_not_when_one_person_is_done(cli):
    from pipeline_client.agent.spend_guard import SpendCapExceeded

    for scope, expected in (("batch", 1), ("official", 2)):
        started = []

        async def fake(record, **_):
            started.append(record.slug)
            error = SpendCapExceeded("cap", scope=scope)
            return engine.RunResult(record.slug, "stopped_at_cap", {"agent_metrics": {}}, 0.0, "cap", error)

        with patch.object(engine, "research_official", fake):
            code, _ = cli("research", "--office", "mayor", "--execute", "--max-usd", 1)
        assert code == 1 and len(started) == expected


@pytest.mark.parametrize(
    "args",
    [("--run-label", "../x"), ("--model", "review_grok=openai/gpt-6.2-sol"), ("--model", "small"), ("--city", "Nowhere")],
)
def test_bad_arguments(cli, args):
    assert cli("research", "--slug", "terry-star", *args)[0] == 2


def test_race_research_is_found_reused_or_skipped(cli):
    races = cli.tmp / "races"
    races.mkdir()
    source = {"url": "https://x.org", "type": "news", "title": "N"}
    issue = {"stance": "Backed a bill.", "confidence": "high", "sources": [source]}
    race = {"id": "ar-senate-2026", "candidates": [{"name": "Tom Cotton", "issues": {"Economy": issue}}]}
    (races / "ar-senate-2026.json").write_text(json.dumps(race), encoding="utf-8")
    (races / "summaries.json").write_text("[]", encoding="utf-8")
    assert "(1 from race research)" in cli(*CITY, "--races", races)[1]
    text = cli(*CITY, "--races", races, "--skip-reusable")[1]
    assert "Tom Cotton: skipped" in text and "[tom-cotton]" not in text


def test_review_command_is_a_dry_run_then_reviews(cli, monkeypatch):
    path = cli.tmp / "outside.json"
    draft = {k: v for k, v in publishable_draft().items() if k not in ("pipeline_state", "agent_metrics")}
    path.write_text(json.dumps(draft), encoding="utf-8")
    code, text = cli("review", "--draft", path)
    assert code == 0 and "Review only: Terry Star" in text and "Dry run" in text
    assert cli("review", "--draft", path, "--execute")[0] == 2

    call = AsyncMock(return_value=('{"verdict": "approved", "score": 91, "flags": [], "summary": "Fine."}', {}))
    monkeypatch.setattr(review, "_call_review_model", call)
    monkeypatch.setattr(engine, "check_profile_links", AsyncMock(return_value=None))
    code, text = cli("review", "--draft", path, "--execute", "--max-usd", 1, "--output", cli.tmp / "out")
    assert code == 0 and "A 91/100, passed" in text
    saved = json.loads((cli.tmp / "out" / "drafts" / "terry-star.json").read_text(encoding="utf-8"))
    assert saved["issues"] == draft["issues"] and saved["validation_grade"]["passed"]
    assert cli("review", "--draft", "no-such-slug", "--output", cli.tmp / "out")[0] == 2


def test_ledger_command(cli):
    assert '"total_cap_usd": 10.0' in cli("ledger")[1]
    assert '"total_cap_usd": 4.0' in cli("ledger", "--set-total-cap", 4)[1]
    assert cli("ledger", "--set-total-cap", 0)[0] == 2
