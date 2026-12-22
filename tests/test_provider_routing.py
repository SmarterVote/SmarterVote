"""Per-model OpenRouter provider preferences reach the request, and only for models that have one."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from openai import APIStatusError, BadRequestError

from pipeline_client.agent.llm import _call_openrouter
from shared.model_catalog import DEFAULT_RESEARCH_MODEL, MODEL_CATALOG, MODEL_PROVIDER_PREFERENCES, provider_routing_for


def _client():
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.usage = MagicMock(prompt_tokens=1, completion_tokens=1, cost=None)
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=resp)
    return client


def test_every_preference_is_for_a_catalogued_model_and_keeps_fallbacks():
    for model_id, order in MODEL_PROVIDER_PREFERENCES.items():
        assert model_id in MODEL_CATALOG
        assert order
        routing = provider_routing_for(model_id)
        assert routing == {"order": list(order), "allow_fallbacks": True}


def test_routing_resolves_through_legacy_aliases():
    assert provider_routing_for("deepseek-v4.1-flash") == provider_routing_for(DEFAULT_RESEARCH_MODEL)


def test_models_without_a_preference_get_no_routing():
    assert provider_routing_for("openai/gpt-6-luna") is None
    assert provider_routing_for(None) is None


@pytest.mark.asyncio
async def test_preference_is_sent_as_openrouter_provider_object():
    client = _client()
    with patch("pipeline_client.agent.llm._get_openrouter_client", return_value=client):
        await _call_openrouter([{"role": "user", "content": "hi"}], model=DEFAULT_RESEARCH_MODEL)
    kwargs = client.chat.completions.create.call_args.kwargs
    expected_order = list(MODEL_PROVIDER_PREFERENCES[DEFAULT_RESEARCH_MODEL])
    assert kwargs["extra_body"] == {"provider": {"order": expected_order, "allow_fallbacks": True}}


@pytest.mark.asyncio
async def test_no_extra_body_for_models_without_a_preference():
    client = _client()
    with patch("pipeline_client.agent.llm._get_openrouter_client", return_value=client):
        await _call_openrouter([{"role": "user", "content": "hi"}], model="openai/gpt-6-luna")
    assert "extra_body" not in client.chat.completions.create.call_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [DEFAULT_RESEARCH_MODEL, "vendor/not-in-the-catalog"])
async def test_reasoning_effort_is_sent_on_every_attempt_beside_the_routing(model):
    def error(cls, status, text):
        request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
        return cls(text, response=httpx.Response(status, request=request), body=None)

    ok = MagicMock()
    ok.usage = MagicMock(prompt_tokens=1, completion_tokens=1, cost=None)
    client = MagicMock()
    create = client.chat.completions.create = AsyncMock(
        side_effect=[error(BadRequestError, 400, "content policy"), error(APIStatusError, 503, "down"), ok, ok]
    )
    messages = [{"role": "system", "content": "s"}] + [{"role": "user", "content": str(n)} for n in range(3)]

    with (
        patch("pipeline_client.agent.llm._get_openrouter_client", return_value=client),
        patch("pipeline_client.agent.llm.asyncio.sleep", new_callable=AsyncMock),
    ):
        await _call_openrouter(messages, model=model, reasoning_effort="low")
        await _call_openrouter(messages, model=model)

    routing = {"provider": provider_routing_for(model)} if provider_routing_for(model) else {}
    bodies = [call.kwargs.get("extra_body") for call in create.call_args_list]
    assert bodies[:3] == [{**routing, "reasoning": {"effort": "low"}}] * 3
    assert bodies[3] == (routing or None)
    assert [len(call.kwargs["messages"]) for call in create.call_args_list] == [4, 3, 3, 4]
