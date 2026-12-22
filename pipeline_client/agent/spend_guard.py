"""Hard dollar caps, checked before every paid request.

A run that must not overspend works inside :func:`SpendGuard.active`. While a
guard is active, each OpenRouter HTTP attempt and each search HTTP attempt first
reserves its worst-case price in a :class:`shared.spend_ledger.SpendLedger`.
Race runs set no guard and are unaffected.

What makes the worst case a real bound:

* input: every token is at least one UTF-8 byte, so bytes are used as tokens;
* output: ``max_tokens``, sent on every request;
* price: the higher of OpenRouter's live price and the catalog price, plus a
  margin. It is sent as ``provider.max_price``, so OpenRouter will not route the
  request to a provider that charges more.

If a bill ever exceeds its reservation, it is recorded and the guard refuses
every later call.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, Iterator, Optional

from shared.live_prices import Ceiling, LivePriceError, LivePrices
from shared.spend_ledger import LedgerCapReached, SpendLedger, cap_micros, to_micros

from .cost import searlo_cost_per_call_usd
from .run_budget import RunBudgetExceeded

logger = logging.getLogger("pipeline")

#: Dearest search credit sold ($0.80 per 1,000), used unless the configured price is higher.
SEARCH_WORST_CASE_USD = 0.0008
#: Tokens a provider may add around the messages (chat template, tool preamble).
_REQUEST_OVERHEAD_TOKENS = 2_000
_MESSAGE_OVERHEAD_TOKENS = 32
_WAIT_SECONDS = 0.25
#: 4xx answers that may have been billed, because the request may have run.
_AMBIGUOUS_CLIENT_ERRORS = frozenset({408, 499})


class SpendCapExceeded(RunBudgetExceeded):
    """A dollar cap leaves no room for the next paid call. Checkpoint and stop."""

    def __init__(self, message: str, *, scope: str = "guard") -> None:
        super().__init__(message)
        #: "official" when only this person's cap is used up, so the batch may go on.
        self.scope = scope


_guard_ctx: ContextVar[Optional["SpendGuard"]] = ContextVar("_spend_guard", default=None)


def active_spend_guard() -> Optional["SpendGuard"]:
    return _guard_ctx.get()


def _micros_at(ceiling: Ceiling, input_tokens: int, output_tokens: int) -> int:
    # USD per million tokens equals micro-dollars per token.
    tokens = input_tokens * ceiling.any_input + output_tokens * ceiling.completion
    return to_micros(tokens / 1e6 + ceiling.request)


def _input_token_bound(request: Dict[str, Any]) -> int:
    server_tools = [tool for tool in request.get("tools") or [] if tool.get("type") != "function"]
    if server_tools or (request.get("extra_body") or {}).get("plugins"):
        raise SpendCapExceeded("provider-side tools such as web search are billed apart and cannot be capped")
    for message in request.get("messages") or []:
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise SpendCapExceeded("only text messages can be capped")
    payload = {key: request.get(key) for key in ("messages", "tools", "tool_choice") if request.get(key)}
    size = len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))
    return size + _REQUEST_OVERHEAD_TOKENS + _MESSAGE_OVERHEAD_TOKENS * len(request.get("messages") or [])


def capped_request(request: Dict[str, Any], prices: LivePrices) -> tuple[Dict[str, Any], int]:
    """*request* with a price ceiling attached, and the most it can cost in micro-dollars."""
    max_tokens = request.get("max_tokens")
    if type(max_tokens) is not int or max_tokens <= 0:
        raise SpendCapExceeded("a capped request needs max_tokens")
    input_tokens = _input_token_bound(request)
    try:
        ceiling = prices.ceiling(str(request["model"]), input_tokens)
    except LivePriceError as exc:
        raise SpendCapExceeded(f"{exc}, so its cost cannot be capped") from exc
    max_price = {"prompt": ceiling.prompt, "completion": ceiling.completion, "request": ceiling.request}
    extra_body = dict(request.get("extra_body") or {})
    extra_body["provider"] = {**(extra_body.get("provider") or {}), "max_price": max_price}
    return {**request, "extra_body": extra_body}, _micros_at(ceiling, input_tokens, max_tokens)


def _billed_micros(response: Any, request: Dict[str, Any], prices: LivePrices) -> Optional[int]:
    """What a response cost, or None when it does not say."""
    from .llm import _provider_usage_cost

    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    billed = _provider_usage_cost(usage)
    if billed is not None and billed > 0:
        return to_micros(billed)
    tokens = [getattr(usage, name, None) for name in ("prompt_tokens", "completion_tokens")]
    if any(type(count) is not int or count < 0 for count in tokens) or not sum(tokens):
        return None
    return _micros_at(prices.ceiling(str(request["model"]), tokens[0]), *tokens)


class SpendGuard:
    """Caps for one official within one batch, against a shared ledger."""

    def __init__(
        self,
        ledger: SpendLedger,
        *,
        prices: LivePrices,
        batch_id: str,
        slug: str,
        batch_cap_usd: float,
        official_cap_usd: float,
    ) -> None:
        self.ledger = ledger
        self.prices = prices
        self.batch_id = batch_id
        self.slug = slug
        self.batch_cap = cap_micros(batch_cap_usd)
        self.official_cap = cap_micros(official_cap_usd)
        self._halted: Optional[str] = None

    @contextmanager
    def active(self) -> Iterator["SpendGuard"]:
        token = _guard_ctx.set(self)
        try:
            yield self
        finally:
            _guard_ctx.reset(token)

    def spent_usd(self) -> float:
        return self.ledger.spent_usd(self.batch_id, self.slug)

    async def _reserve(self, micros: int, purpose: str) -> str:
        while True:
            if self._halted:
                raise SpendCapExceeded(self._halted)
            try:
                return await asyncio.to_thread(
                    self.ledger.reserve,
                    batch_id=self.batch_id,
                    slug=self.slug,
                    micros=micros,
                    batch_cap=self.batch_cap,
                    official_cap=self.official_cap,
                    purpose=purpose,
                )
            except LedgerCapReached as exc:
                # Another call of ours may settle for less than it reserved.
                if not exc.may_free_up or not self.ledger.calls_in_flight:
                    raise SpendCapExceeded(str(exc), scope=exc.scope) from exc
            await asyncio.sleep(_WAIT_SECONDS)

    async def _settle(self, reservation_id: str, reserved: int, actual: Optional[int]) -> None:
        if actual is not None and actual > reserved:
            self._halted = f"a call cost ${actual / 1e6:.4f}, more than the ${reserved / 1e6:.4f} reserved for it"
            logger.error("Stopping paid calls for %s: %s", self.slug, self._halted)
        try:
            await asyncio.to_thread(self.ledger.settle, reservation_id, actual)
        except Exception as exc:  # the reservation stays and keeps counting as spent
            logger.error("Could not record the cost of a call; it stays counted at its worst case: %s", exc)

    async def chat(self, request: Dict[str, Any], send: Callable[[Dict[str, Any]], Awaitable[Any]]) -> Any:
        """Send one chat request if its worst case fits every cap."""
        capped, reserved = capped_request(request, self.prices)
        reservation = await self._reserve(reserved, f"llm {request['model']}")
        with self.ledger.call_in_flight():
            try:
                response = await send(capped)
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                refused = type(status) is int and 400 <= status < 500 and status not in _AMBIGUOUS_CLIENT_ERRORS
                # A refused request never reached a model. After a timeout, a
                # dropped connection or a 5xx it may have, so that stays spent.
                await self._settle(reservation, reserved, 0 if refused else None)
                raise
            # On cancellation neither branch runs: the reservation stays, as after a crash.
            await self._settle(reservation, reserved, _billed_micros(response, request, self.prices))
        return response

    async def charge_search(self) -> None:
        """Record one search request at its worst-case price, before it is sent."""
        micros = max(1, to_micros(max(SEARCH_WORST_CASE_USD, searlo_cost_per_call_usd())))
        reservation = await self._reserve(micros, "search")
        await self._settle(reservation, micros, None)
