"""The caps on officials research cannot be exceeded."""

import asyncio
import json
import multiprocessing
import random
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from pipeline_client.agent import llm, web_tools
from pipeline_client.agent.spend_guard import SpendCapExceeded, SpendGuard, active_spend_guard, capped_request
from shared import live_prices
from shared.live_prices import LivePriceError, fetch_live_prices
from shared.spend_ledger import FileSpendLedger, FirestoreSpendLedger, LedgerCapReached, LedgerError
from tests.official_fixtures import FakeModel, catalog_prices, reply

MODEL = "openai/gpt-6-luna"
STRONG = "openai/gpt-6.1-sol"


def request(model=MODEL, max_tokens=1_000):
    return {"model": model, "messages": [{"role": "user", "content": "hello"}], "max_tokens": max_tokens}


def guard_for(ledger, slug="a", batch=1.0, official=1.0, prices=None, batch_id="b1"):
    return SpendGuard(
        ledger,
        prices=prices or catalog_prices(),
        batch_id=batch_id,
        slug=slug,
        batch_cap_usd=batch,
        official_cap_usd=official,
    )


@pytest.fixture
def ledger(tmp_path):
    return FileSpendLedger(tmp_path / "ledger.json")


# -- the ledger --------------------------------------------------------------


def _reserve(ledger, micros, slug="a", batch_id="b1", batch_cap=1_000, official_cap=1_000):
    return ledger.reserve(batch_id=batch_id, slug=slug, micros=micros, batch_cap=batch_cap, official_cap=official_cap)


def test_default_total_cap_is_ten_dollars(ledger):
    assert ledger.summary()["total_cap_usd"] == 10


def test_each_cap_holds_and_persists(ledger):
    ledger.set_total_cap(0.0015)
    _reserve(ledger, 600)
    with pytest.raises(LedgerCapReached) as official:
        _reserve(ledger, 100, official_cap=650)
    with pytest.raises(LedgerCapReached) as batch:
        _reserve(ledger, 500, slug="b")
    again = FileSpendLedger(ledger.path)
    _reserve(again, 900, batch_id="b2")
    with pytest.raises(LedgerCapReached) as total:
        _reserve(again, 1, batch_id="b3")
    assert [e.value.scope for e in (official, batch, total)] == ["official", "batch", "total"]


def test_a_batch_cannot_raise_its_own_cap(ledger):
    _reserve(ledger, 10, batch_cap=100)
    with pytest.raises(LedgerCapReached):
        _reserve(ledger, 95, batch_cap=1_000_000)


def test_settling_replaces_the_hold_and_unknown_cost_stays_whole(ledger):
    ledger.settle(_reserve(ledger, 600), 100)
    ledger.settle(_reserve(ledger, 200), None)
    assert ledger.summary()["spent_usd"] == pytest.approx(300 / 1e6)
    with pytest.raises(LedgerError):
        ledger.settle("unknown", 1)


@pytest.mark.parametrize("damage", ["{", "[]", '{"schema_version": 1}'])
def test_a_damaged_ledger_refuses_to_spend(ledger, damage):
    ledger.path.write_text(damage, encoding="utf-8")
    with pytest.raises(LedgerError):
        _reserve(ledger, 1)


def _spend_from_another_process(path):
    ledger = FileSpendLedger(path)
    won = 0
    for _ in range(40):
        try:
            _reserve(ledger, 10)
            won += 1
        except LedgerCapReached:
            pass
    return won


def test_processes_share_one_cap(ledger):
    with multiprocessing.get_context("spawn").Pool(3) as pool:
        won = pool.map(_spend_from_another_process, [ledger.path] * 3)
    assert sum(won) == 100
    assert ledger.spent_usd("b1") == 0.001


class FakeFirestore:
    """One versioned document. Commits fail when it changed since it was read, as Firestore's do."""

    def __init__(self):
        self.data, self.version, self.lock, self.conflicts = None, 0, threading.Lock(), 0

    def collection(self, name):
        assert name == "official_spend"
        return self

    def document(self, _):
        return self

    def get(self, transaction=None):
        with self.lock:
            if transaction is not None:
                transaction.read = self.version
            data = json.loads(json.dumps(self.data))
        return SimpleNamespace(exists=data is not None, to_dict=lambda: data)

    def transaction(self, max_attempts=5):
        return FakeTransaction(self, max_attempts)


class FakeTransaction:
    _read_only = False

    def __init__(self, db, max_attempts):
        self.db, self._max_attempts, self._id, self.read, self.pending = db, max_attempts, None, None, None

    def _clean_up(self):
        self._id = self.pending = None

    def _begin(self, retry_id=None):
        self._id = b"id"

    def _rollback(self):
        self._clean_up()

    def set(self, _, data):
        self.pending = data

    def _commit(self):
        from google.api_core.exceptions import Aborted

        with self.db.lock:
            if self.db.version != self.read:
                self.db.conflicts += 1
                raise Aborted("contention")
            if self.pending is not None:
                self.db.data, self.db.version = json.loads(json.dumps(self.pending)), self.db.version + 1
        return []


def test_firestore_ledger_holds_the_cap_under_contention():
    pytest.importorskip("google.cloud.firestore")
    db = FakeFirestore()
    won, refused, broken = [], [], []

    def spend():
        ledger = FirestoreSpendLedger(db)
        for _ in range(10):
            try:
                won.append(_reserve(ledger, 50))
            except LedgerCapReached:
                refused.append(1)
            except Exception as exc:  # contention can exhaust retries; that refuses the call
                broken.append(exc)

    threads = [threading.Thread(target=spend) for _ in range(6)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert len(won) <= 20 and refused
    assert FirestoreSpendLedger(db).spent_usd("b1") == pytest.approx(len(won) * 50 / 1e6)


# -- prices ------------------------------------------------------------------


def test_reservation_uses_the_higher_live_price_and_sends_it_as_the_routing_limit():
    capped, usual = capped_request(request(), catalog_prices())
    live = catalog_prices(**{MODEL: {"prompt": "0.000001", "completion": "0.000005"}})
    dearer, reserved = capped_request(request(), live)
    assert reserved > 9 * usual
    assert dearer["extra_body"]["provider"]["max_price"] == {"prompt": 1.25, "completion": 6.25, "request": 0.0}
    cheaper = catalog_prices(**{MODEL: {"prompt": "0.00000001", "completion": "0.00000001"}})
    assert capped_request(request(), cheaper)[1] == usual


def test_existing_routing_preferences_are_kept():
    routed = {**request(), "extra_body": {"provider": {"order": ["x"]}, "reasoning": {"effort": "low"}}}
    body = capped_request(routed, catalog_prices())[0]["extra_body"]
    assert body["provider"]["order"] == ["x"] and body["reasoning"] == {"effort": "low"} and body["provider"]["max_price"]
    assert "max_price" not in routed["extra_body"]["provider"]


def test_long_prompt_tiers_cache_writes_and_request_fees_are_reserved():
    tier = {"min_prompt_tokens": 100_000, "prompt": "0.000001", "completion": "0.000005"}
    prices = catalog_prices(
        **{MODEL: {"prompt": "0.0000001", "completion": "0.0000005", "input_cache_write": "0.0000004", "overrides": [tier]}}
    )
    below, above = prices.ceiling(MODEL, 99_999), prices.ceiling(MODEL, 100_000)
    assert (below.prompt, below.any_input) == pytest.approx((0.125, 0.5))
    assert (above.prompt, above.completion) == pytest.approx((1.25, 6.25))
    fee = catalog_prices(**{MODEL: {"prompt": "0", "completion": "0", "request": "0.5"}})
    assert capped_request(request(), fee)[1] > 500_000


@pytest.mark.parametrize("pricing", [None, {}, {"prompt": "x", "completion": "0"}, {"prompt": "-1", "completion": "0"}])
def test_a_model_without_a_usable_live_price_is_refused(pricing):
    prices = catalog_prices(**{MODEL: pricing})
    with pytest.raises(LivePriceError):
        prices.require([MODEL])
    with pytest.raises(SpendCapExceeded):
        capped_request(request(), prices)


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [{"type": "openrouter:web_search"}]},
        {"extra_body": {"plugins": [{"id": "web"}]}},
        {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
        {"max_tokens": None},
    ],
)
def test_requests_with_unbounded_extras_are_refused(extra):
    with pytest.raises(SpendCapExceeded):
        capped_request({**request(), **extra}, catalog_prices())


def test_a_model_outside_the_catalog_is_refused():
    with pytest.raises(SpendCapExceeded):
        capped_request(request("nobody/unknown"), catalog_prices(**{"nobody/unknown": {"prompt": "0", "completion": "0"}}))


@pytest.mark.parametrize("answer", [httpx.ConnectError("down"), ValueError("html"), {}, {"data": []}, {"data": [{"id": "x"}]}])
def test_unreadable_price_list_is_an_error(monkeypatch, answer):
    def download():
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(live_prices, "_download", download)
    with pytest.raises(LivePriceError):
        fetch_live_prices()


def test_price_request_sends_no_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    seen = {}

    def get(url, **kwargs):
        seen.update(kwargs, url=url)
        return httpx.Response(200, json={"data": [{"id": MODEL, "pricing": {}}]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    fetch_live_prices()
    assert "secret" not in repr(seen)


# -- the guard ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_actual_cost_replaces_the_reservation(ledger):
    guard = guard_for(ledger)
    await guard.chat(request(), AsyncMock(return_value=reply(cost=0.0002)))
    assert guard.spent_usd() == pytest.approx(0.0002)
    assert ledger.summary()["held_usd"] == 0


@pytest.mark.asyncio
async def test_concurrent_calls_cannot_overshoot(ledger):
    """Many officials at once, each call billed up to its whole reservation."""
    _, worst = capped_request(request(), catalog_prices())
    cap = 10.5 * worst / 1e6
    rng = random.Random(1)
    billed = []

    async def send(_):
        held = ledger.summary()
        assert held["spent_usd"] + held["held_usd"] <= cap + 1e-9
        await asyncio.sleep(rng.random() / 100)
        cost = worst / 1e6 * rng.choice([0.5, 0.9, 1.0])
        billed.append(cost)
        return reply(cost=cost)

    async def one(index):
        await guard_for(ledger, slug=f"s{index}", batch=cap, official=cap).chat(request(), send)

    results = await asyncio.gather(*(one(index) for index in range(40)), return_exceptions=True)
    assert sum(billed) <= cap
    assert len(billed) >= 10, "money left over by cheap calls is used"
    assert {type(r) for r in results if r is not None} == {SpendCapExceeded}


@pytest.mark.asyncio
async def test_total_cap_spans_batches(ledger):
    _, worst = capped_request(request(), catalog_prices())
    ledger.set_total_cap(2.5 * worst / 1e6)
    send = AsyncMock(side_effect=lambda _: reply(cost=worst / 1e6))
    for batch_id in ("b1", "b2"):
        await guard_for(ledger, batch_id=batch_id).chat(request(), send)
    with pytest.raises(SpendCapExceeded):
        await guard_for(ledger, batch_id="b3").chat(request(), send)
    assert send.await_count == 2


@pytest.mark.asyncio
async def test_retries_each_reserve_and_a_failed_attempt_stays_spent(ledger, monkeypatch):
    class ServerError(Exception):
        status_code = 502

    model = FakeModel(lambda _: ServerError("bad gateway"))
    monkeypatch.setattr(llm, "_get_openrouter_client", lambda: model)
    monkeypatch.setattr(llm.asyncio, "sleep", AsyncMock())
    guard = guard_for(ledger)
    with guard.active(), pytest.raises(Exception):
        await llm._call_openrouter([{"role": "user", "content": "hi"}], model=MODEL, max_tokens=1_000)
    assert len(model.requests) >= 1
    sent = [r["extra_body"]["provider"]["max_price"] for r in model.requests]
    assert all(limit["prompt"] > 0 for limit in sent)
    _, one = capped_request({**model.requests[0]}, catalog_prices())
    assert guard.spent_usd() >= 0.9 * len(model.requests) * one / 1e6


@pytest.mark.asyncio
async def test_retries_stop_at_the_cap(ledger, monkeypatch):
    class ServerError(Exception):
        status_code = 502

    _, one = capped_request(request(), catalog_prices())
    guard = guard_for(ledger, batch=1.5 * one / 1e6)
    send = AsyncMock(side_effect=ServerError())
    with pytest.raises(ServerError):
        await guard.chat(request(), send)
    with pytest.raises(SpendCapExceeded):
        await guard.chat(request(), send)
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_a_refused_request_costs_nothing(ledger):
    class NotFound(Exception):
        status_code = 404

    guard = guard_for(ledger)
    with pytest.raises(NotFound):
        await guard.chat(request(), AsyncMock(side_effect=NotFound()))
    assert guard.spent_usd() == 0


@pytest.mark.asyncio
async def test_escalation_is_priced_as_the_stronger_model(ledger):
    _, cheap = capped_request(request(), catalog_prices())
    guard = guard_for(ledger, batch=3 * cheap / 1e6)
    send = AsyncMock(side_effect=lambda _: reply(cost=0.000001))
    await guard.chat(request(), send)
    with pytest.raises(SpendCapExceeded):
        await guard.chat(request(STRONG), send)
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_a_crash_during_a_call_leaves_the_money_spent(ledger):
    _, worst = capped_request(request(), catalog_prices())
    started = asyncio.Event()

    async def hang(_):
        started.set()
        await asyncio.sleep(60)

    call = asyncio.create_task(guard_for(ledger, batch=1.5 * worst / 1e6).chat(request(), hang))
    await started.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    restarted = guard_for(FileSpendLedger(ledger.path), batch=1.5 * worst / 1e6)
    assert restarted.spent_usd() == pytest.approx(worst / 1e6)
    send = AsyncMock()
    with pytest.raises(SpendCapExceeded):
        await restarted.chat(request(), send)
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_bill_above_the_reservation_stops_everything_after_it(ledger):
    guard = guard_for(ledger)
    await guard.chat(request(), AsyncMock(return_value=reply(cost=0.5)))
    assert guard.spent_usd() == pytest.approx(0.5)
    with pytest.raises(SpendCapExceeded, match="more than"):
        await guard.chat(request(), AsyncMock())


@pytest.mark.asyncio
async def test_no_call_when_the_ledger_cannot_be_written(ledger):
    ledger.path.write_text("broken", encoding="utf-8")
    send = AsyncMock()
    with pytest.raises(LedgerError):
        await guard_for(ledger).chat(request(), send)
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_searches_are_charged_before_they_are_sent(ledger, monkeypatch):
    monkeypatch.setenv("SEARLO_API_KEY", "test")
    get = AsyncMock(return_value=httpx.Response(200, json={"organic": []}, request=httpx.Request("GET", "https://x.test")))
    client = SimpleNamespace(get=get, post=get, request=get)
    monkeypatch.setattr(web_tools, "_get_search_client", lambda: client)
    with guard_for(ledger, batch=0.0015).active():
        await web_tools._searlo_search("one", num_results=3, race_id="x", run_budget=None)
        with pytest.raises(SpendCapExceeded):
            await web_tools._searlo_search("two", num_results=3, race_id="x", run_budget=None)
    assert get.await_count == 1


@pytest.mark.asyncio
async def test_race_calls_are_untouched_without_a_guard(monkeypatch):
    model = FakeModel(lambda _: reply("ok"))
    monkeypatch.setattr(llm, "_get_openrouter_client", lambda: model)
    assert active_spend_guard() is None
    await llm._call_openrouter([{"role": "user", "content": "hi"}], model=MODEL, max_tokens=50)
    assert "max_price" not in repr(model.requests[0])
