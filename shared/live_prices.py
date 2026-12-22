"""OpenRouter's current price list, used to bound what a paid call can cost.

The catalog's prices are kept by hand and go stale. Spending code uses the
higher of the live and the catalog price, and does not run without the live list.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional

import httpx

from shared.model_catalog import MODEL_CATALOG, normalize_model_id

MODELS_URL = "https://openrouter.ai/api/v1/models"
#: Room above the price for provider choice; sent to OpenRouter as the most it may route to.
MARGIN = 1.25


class LivePriceError(RuntimeError):
    """The live price of a model is unknown, so no call to it can be capped."""


@dataclass(frozen=True)
class Ceiling:
    """The most a request may be billed: USD per million tokens, and per request."""

    prompt: float
    completion: float
    request: float
    #: Dearest way an input token is billed. Writing to a cache can cost more than the prompt price.
    any_input: float


def _amount(pricing: Mapping[str, Any], key: str, *, scale: float = 1e6) -> float:
    try:
        value = float(pricing.get(key) or 0) * scale
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise LivePriceError(f"OpenRouter lists an unusable {key} price: {pricing.get(key)!r}")
    return value


class LivePrices:
    def __init__(self, pricing: Mapping[str, Mapping[str, Any]]) -> None:
        self._pricing = pricing

    def _live(self, model: str) -> Mapping[str, Any]:
        listed = self._pricing.get(model)
        if not listed or listed.get("prompt") in (None, "") or listed.get("completion") in (None, ""):
            raise LivePriceError(f"{model} is not in OpenRouter's live price list")
        return listed

    def require(self, models: Iterable[str]) -> None:
        for model in models:
            self.per_million(model)

    def per_million(self, model: str) -> tuple[float, float]:
        """(input, output) at the higher of the live and the catalog price."""
        live = self._live(model)
        spec = MODEL_CATALOG.get(model)
        if spec is None:
            raise LivePriceError(f"{model} is not in the model catalog")
        return max(_amount(live, "prompt"), spec.input_per_m), max(_amount(live, "completion"), spec.output_per_m)

    def ceiling(self, model: str, input_tokens: int) -> Ceiling:
        """What to accept for a request of at most *input_tokens*, long-prompt price tiers included."""
        model = normalize_model_id(model) or model
        prompt, completion = self.per_million(model)
        live = self._live(model)
        tiers: List[Mapping[str, Any]] = [live]
        for tier in live.get("overrides") or []:
            threshold = tier.get("min_prompt_tokens")
            if not isinstance(threshold, (int, float)) or input_tokens >= threshold:
                tiers.append(tier)
        prompt = max([prompt, *(_amount(tier, "prompt") for tier in tiers)])
        completion = max([completion, *(_amount(tier, "completion") for tier in tiers)])
        cache_write = max(_amount(tier, "input_cache_write") for tier in tiers)
        return Ceiling(
            prompt=round(prompt * MARGIN, 6),
            completion=round(completion * MARGIN, 6),
            request=_amount(live, "request", scale=1.0) * MARGIN,
            any_input=max(prompt, cache_write) * MARGIN,
        )

    def changed(self, models: Iterable[str]) -> List[str]:
        """One line per model whose live price differs from the catalog."""
        lines = []
        for model in models:
            live, spec = self._live(model), MODEL_CATALOG[model]
            now = (_amount(live, "prompt"), _amount(live, "completion"))
            if any(abs(a - b) > 1e-6 for a, b in zip(now, (spec.input_per_m, spec.output_per_m))):
                lines.append(f"{model}: catalog ${spec.input_per_m:g}/${spec.output_per_m:g}, live ${now[0]:g}/${now[1]:g}")
        return lines


def _download() -> Any:
    response = httpx.get(MODELS_URL, timeout=30, follow_redirects=False)
    response.raise_for_status()
    return response.json()


def fetch_live_prices() -> LivePrices:
    """Read the public list. It needs no key and none is sent."""
    try:
        listed = _download()["data"]
        pricing: Dict[str, Mapping[str, Any]] = {row["id"]: row["pricing"] for row in listed}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise LivePriceError(f"Could not read OpenRouter's live prices: {type(exc).__name__}: {exc}") from exc
    if not pricing:
        raise LivePriceError("OpenRouter's live price list is empty")
    return LivePrices(pricing)


def try_live_prices() -> tuple[Optional[LivePrices], str]:
    """(prices, "") or (None, why): for estimates, which may fall back to the catalog."""
    try:
        return fetch_live_prices(), ""
    except LivePriceError as exc:
        return None, str(exc)
