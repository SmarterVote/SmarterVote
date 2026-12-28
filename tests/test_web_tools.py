"""Tests for web tools: Searlo search, page fetching, and content analysis."""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pipeline_client.agent import web_tools
from pipeline_client.agent.web_tools import (
    SearchProviderUnavailable,
    _fetch_page,
    _is_unusable_page_text,
    _page_fetch_log_hint,
    _serper_image_search,
    _serper_search,
)


@pytest.fixture(autouse=True)
def hermetic_dns(monkeypatch):
    """Resolve every test hostname to a public address so SSRF checks never touch real DNS."""
    import socket

    from pipeline_client.agent import web_tools

    def fake_getaddrinfo(hostname):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(web_tools, "_getaddrinfo", fake_getaddrinfo)


# ---------------------------------------------------------------------------
# Searlo search tests
# ---------------------------------------------------------------------------

_SEARLO_WEB = "https://api.searlo.tech/api/v1/search/web"
_SEARLO_IMAGES = "https://api.searlo.tech/api/v1/search/images"


@pytest.fixture
def run_acc():
    """Run-scoped cost accumulator, which is where the sticky outage flag lives."""
    from pipeline_client.agent import cost as cost_module

    acc = {"prompt_tokens": 0, "completion_tokens": 0, "serper_calls": 0, "searlo_calls": 0}
    token = cost_module._cost_ctx.set(acc)
    try:
        yield acc
    finally:
        cost_module._cost_ctx.reset(token)


def _searlo_ok(title="Primary", url=_SEARLO_WEB):
    return httpx.Response(
        200,
        request=httpx.Request("GET", url),
        json={"organic": [{"title": title, "snippet": "Evidence", "link": "https://example.com"}]},
    )


def _searlo_status(status, url=_SEARLO_WEB):
    return httpx.Response(status, request=httpx.Request("GET", url), text="upstream error")


def _search_client(*responses):
    client = MagicMock()
    client.get = AsyncMock(side_effect=list(responses))
    client.post = AsyncMock()
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("search", [_serper_search, _serper_image_search])
async def test_search_raises_when_searlo_key_is_missing(search):
    """With no Searlo key, searching must fail loudly.

    Handing the agent a soft error dict here would invite it to answer from
    unsourced model knowledge, which is the one failure this module exists to
    prevent.
    """
    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        pytest.raises(SearchProviderUnavailable, match="SEARLO_API_KEY"),
    ):
        await search("test query")


def test_search_provider_env_is_isolated_from_dotenv():
    """Guards the conftest fixture that keeps a developer's .env out of these tests."""
    assert os.environ.get("SERPER_API_KEY") is None
    assert os.environ.get("SEARLO_API_KEY") is None


@pytest.mark.asyncio
async def test_serper_search_uses_cache():
    """_serper_search returns cached results when available."""
    mock_cache = MagicMock()
    mock_cache.get.return_value = {"results": [{"title": "Cached", "snippet": "...", "url": "https://cached.com"}]}

    with patch("pipeline_client.agent.web_tools._get_search_cache", return_value=mock_cache):
        results = await _serper_search("test query", race_id="my-race")

    assert results == [{"title": "Cached", "snippet": "...", "url": "https://cached.com"}]
    mock_cache.get.assert_called_once_with("test query", "my-race")


@pytest.mark.asyncio
async def test_web_and_image_searches_do_not_share_cache_entries(tmp_path):
    from pipeline_client.agent.search_cache import SearchCache

    web = _searlo_ok("Race guide")
    images = httpx.Response(
        200,
        json={"images": [{"title": "Portrait", "imageUrl": "https://example.com/p.jpg", "sourceUrl": "https://example.com"}]},
        request=httpx.Request("GET", _SEARLO_IMAGES),
    )
    client = _search_client(web, images)
    cache = SearchCache(cache_dir=str(tmp_path))

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=cache),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
    ):
        for _ in range(2):
            pages = await _serper_search("Jane Roe", race_id="az-senate-2026")
            photos = await _serper_image_search("Jane Roe", race_id="az-senate-2026")
            assert pages[0]["snippet"] == "Evidence"
            assert photos[0]["imageUrl"] == "https://example.com/p.jpg"

    assert client.get.await_count == 2


@pytest.mark.asyncio
async def test_searlo_request_and_response_contract():
    client = _search_client(_searlo_ok("Race guide"))
    mock_cache = MagicMock()
    mock_cache.get.return_value = None

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=mock_cache),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
    ):
        results = await _serper_search(" Arizona   Senate 2026 ", num_results=4, race_id="az-senate-2026")

    request = client.get.call_args
    assert request.args[0] == _SEARLO_WEB
    assert request.kwargs["headers"] == {"x-api-key": "k"}
    assert request.kwargs["params"] == {"q": "Arizona Senate 2026", "limit": 4, "gl": "us", "hl": "en"}
    assert results == [{"title": "Race guide", "snippet": "Evidence", "url": "https://example.com"}]
    mock_cache.set.assert_called_once_with("Arizona Senate 2026", results, race_id="az-senate-2026", provider="searlo")
    client.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_truncates_oversized_queries():
    client = _search_client(httpx.Response(200, json={"organic": []}, request=httpx.Request("GET", _SEARLO_WEB)))
    long_query = " ".join(["georgia governor"] * 80)

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
    ):
        results = await _serper_search(long_query)

    assert results == []
    assert len(client.get.call_args.kwargs["params"]["q"]) <= 500


@pytest.mark.asyncio
async def test_image_search_uses_searlo_images_endpoint():
    response = httpx.Response(
        200,
        request=httpx.Request("GET", _SEARLO_IMAGES),
        json={
            "images": [
                {"title": "Candidate", "imageUrl": "https://example.com/photo.jpg", "sourceUrl": "https://example.com/c"}
            ]
        },
    )
    client = _search_client(response)

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
    ):
        results = await _serper_image_search("candidate headshot")

    assert client.get.call_args.args[0] == _SEARLO_IMAGES
    assert results == [{"title": "Candidate", "imageUrl": "https://example.com/photo.jpg", "url": "https://example.com/c"}]
    client.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_searlo_accepts_documented_items_shape_and_drops_google_redirects():
    redirect = {"title": "Item", "snippet": "Evidence", "link": "https://www.google.com/goto?url=CAESlw"}
    response = httpx.Response(
        200,
        request=httpx.Request("GET", _SEARLO_WEB),
        json={"items": [{"title": "Item", "snippet": "Evidence", "link": "https://example.com"}, redirect]},
    )
    client = _search_client(response)

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
    ):
        results = await _serper_search("important evidence")

    assert results == [{"title": "Item", "snippet": "Evidence", "url": "https://example.com"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503, 520, 521, 522, 523, 524])
async def test_searlo_retries_transient_status_and_succeeds(run_acc, status):
    """Transient statuses, including Cloudflare's 52x origin errors, are retried.

    The 2026-10-18 outage answered with 521, which used to be treated as
    terminal.
    """
    client = _search_client(_searlo_status(status), _searlo_ok())

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock),
    ):
        results = await _serper_search("query")

    assert results[0]["title"] == "Primary"
    assert client.get.await_count == 2
    # The retry is the same question asked again, so it must not be billed twice.
    assert run_acc["searlo_calls"] == 1


@pytest.mark.asyncio
async def test_searlo_outage_raises_after_retries_and_is_sticky(run_acc):
    """A persistent outage raises, then every later search fails without a request."""
    from pipeline_client.agent.cost import search_provider_exhausted

    attempts = web_tools._SEARLO_MAX_ATTEMPTS
    client = _search_client(*[_searlo_status(521)] * attempts)
    mock_cache = MagicMock()
    mock_cache.get.return_value = None

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=mock_cache),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        with pytest.raises(SearchProviderUnavailable, match="HTTP 521"):
            await _serper_search("first")
        assert client.get.await_count == attempts
        assert mock_sleep.await_count == attempts - 1
        assert search_provider_exhausted("searlo") is True

        mock_cache.get.reset_mock()
        with pytest.raises(SearchProviderUnavailable, match="earlier in this run"):
            await _serper_search("second")
        with pytest.raises(SearchProviderUnavailable, match="earlier in this run"):
            await _serper_image_search("candidate headshot")

    # No further network call, no cache lookup, no backoff.
    assert client.get.await_count == attempts
    assert mock_sleep.await_count == attempts - 1
    mock_cache.get.assert_not_called()
    client.post.assert_not_awaited()
    assert run_acc["searlo_calls"] == 1


@pytest.mark.asyncio
async def test_searlo_network_failures_raise_after_retries(run_acc):
    """A hung or refused connection is an outage too, not an empty result."""
    request = httpx.Request("GET", _SEARLO_WEB)
    client = MagicMock()
    client.get = AsyncMock(side_effect=httpx.ReadTimeout("timed out", request=request))

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(SearchProviderUnavailable, match=f"after {web_tools._SEARLO_MAX_ATTEMPTS} attempts"),
    ):
        await _serper_image_search("candidate headshot")

    assert client.get.await_count == web_tools._SEARLO_MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_searlo_auth_failure_is_not_retried(run_acc):
    """A rejected key will not heal by waiting, so spend nothing on backoff."""
    client = _search_client(_searlo_status(403))

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        pytest.raises(SearchProviderUnavailable, match="HTTP 403"),
    ):
        await _serper_search("query")

    assert client.get.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_searlo_outage_never_falls_back_to_serper(run_acc):
    """Searlo is the only provider: even with a Serper key present, nothing dials Serper."""
    seen_hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        return httpx.Response(521, text="origin down")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with (
            patch.dict(os.environ, {"SEARLO_API_KEY": "k", "SERPER_API_KEY": "legacy"}),
            patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
            patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
            patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock),
        ):
            with pytest.raises(SearchProviderUnavailable):
                await _serper_search("query")
            with pytest.raises(SearchProviderUnavailable):
                await _serper_image_search("query")
    finally:
        await client.aclose()

    assert seen_hosts == ["api.searlo.tech"] * web_tools._SEARLO_MAX_ATTEMPTS
    assert "google.serper.dev" not in seen_hosts


def test_searlo_worst_case_fits_inside_the_outer_tool_timeout():
    """Searlo's full retry schedule must finish before the agent loop's per-call timeout.

    When it did not (3 x 10s + backoff ~= 33s > 30s), the outer timeout always
    fired first during an outage and returned a silent [] instead of
    SearchProviderUnavailable.
    """
    worst = web_tools.searlo_worst_case_seconds()
    assert worst == pytest.approx(2 * 25.0 + 1.2)
    assert worst <= web_tools.SEARCH_TOOL_TIMEOUT_SECONDS - 5.0
    # The jittered backoff can never exceed what the budget assumes.
    with patch("pipeline_client.agent.web_tools.random.uniform", return_value=web_tools._SEARLO_BACKOFF_MAX_JITTER):
        actual_backoff = sum(web_tools._searlo_backoff_seconds(i) for i in range(web_tools._SEARLO_MAX_ATTEMPTS - 1))
    assert actual_backoff + web_tools._SEARLO_MAX_ATTEMPTS * web_tools._SEARLO_ATTEMPT_TIMEOUT_SECONDS == pytest.approx(worst)


class _LatencyClient:
    """Fake search client that answers after *latency* virtual seconds, or times out first.

    Each call advances ``clock["now"]`` by what the request would really cost
    (its latency, or its timeout if that is shorter); nothing actually sleeps.
    """

    def __init__(self, latencies, clock):
        self.latencies = list(latencies)
        self.clock = clock
        self.timeouts = []

    async def get(self, url, *, timeout, **kwargs):
        latency = self.latencies.pop(0)
        self.timeouts.append(timeout)
        if latency > timeout:
            self.clock["now"] += timeout
            raise httpx.ReadTimeout("timed out", request=httpx.Request("GET", url))
        self.clock["now"] += latency
        return _searlo_ok(url=url)


@pytest.mark.asyncio
@pytest.mark.parametrize("latency", [12.0, 20.0])
async def test_slow_but_healthy_searlo_answer_succeeds_on_the_first_attempt(run_acc, latency):
    """Searlo reads searches live; ~1 in 15 answers takes ~12s and must not be given up on."""
    clock = {"now": 0.0}
    client = _LatencyClient([latency], clock)

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        results = await _serper_search("query")

    assert results and results[0]["title"] == "Primary"
    assert len(client.timeouts) == 1
    mock_sleep.assert_not_awaited()
    assert clock["now"] == pytest.approx(latency)
    assert clock["now"] < web_tools.SEARCH_TOOL_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_search_client_default_timeout_does_not_cut_an_attempt_short():
    """The shared client's own timeout must allow a full per-attempt wait."""
    client = web_tools._get_search_client()
    for value in (client.timeout.connect, client.timeout.read, client.timeout.write, client.timeout.pool):
        assert value is None or value >= web_tools._SEARLO_ATTEMPT_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_hung_searlo_raises_unavailable_before_the_outer_tool_timeout(run_acc):
    """When every attempt hangs, the retry schedule ends in SearchProviderUnavailable inside the outer ceiling."""
    clock = {"now": 0.0}
    client = _LatencyClient([999.0] * web_tools._SEARLO_MAX_ATTEMPTS, clock)

    async def fake_sleep(seconds):
        clock["now"] += seconds

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.random.uniform", return_value=web_tools._SEARLO_BACKOFF_MAX_JITTER),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", side_effect=fake_sleep),
        pytest.raises(SearchProviderUnavailable, match="after 2 attempts"),
    ):
        await _serper_search("query")

    assert client.timeouts == [web_tools._SEARLO_ATTEMPT_TIMEOUT_SECONDS] * web_tools._SEARLO_MAX_ATTEMPTS
    assert clock["now"] == pytest.approx(web_tools.searlo_worst_case_seconds())
    assert clock["now"] < web_tools.SEARCH_TOOL_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_searlo_requests_use_the_budgeted_per_attempt_timeout(run_acc):
    from pipeline_client.agent import web_tools

    client = _search_client(_searlo_status(521), _searlo_ok())

    with (
        patch.dict(os.environ, {"SEARLO_API_KEY": "k"}),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=client),
        patch("pipeline_client.agent.web_tools.random.uniform", return_value=1.2),
        patch("pipeline_client.agent.web_tools.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        await _serper_search("query")

    assert [c.kwargs["timeout"] for c in client.get.await_args_list] == [web_tools._SEARLO_ATTEMPT_TIMEOUT_SECONDS] * 2
    mock_sleep.assert_awaited_once_with(pytest.approx(1.2))


@pytest.mark.asyncio
async def test_outer_search_timeout_raises_and_marks_searlo_unavailable(run_acc):
    """If a search still outlives the outer ceiling, it fails the phase instead of returning []."""
    from pipeline_client.agent.cost import search_provider_exhausted
    from pipeline_client.agent.llm import _await_with_run_budget
    from pipeline_client.agent.web_tools import search_timeout_unavailable

    async def hung():
        await asyncio.sleep(1.0)

    with pytest.raises(SearchProviderUnavailable, match="did not answer"):
        await _await_with_run_budget(
            hung(),
            run_budget=None,
            requested_timeout=0.01,
            operation="Searlo search",
            timeout_result=[],
            timeout_exception=search_timeout_unavailable,
        )
    assert search_provider_exhausted("searlo") is True
    with pytest.raises(SearchProviderUnavailable, match="earlier in this run"):
        await _serper_search("next query")


# ---------------------------------------------------------------------------
# Page content analysis tests
# ---------------------------------------------------------------------------


def test_is_unusable_page_text_detects_block_pages():
    """Blocked placeholder content is treated as unusable."""
    blocked = "Please enable JavaScript to continue. Attention required by security check."
    assert _is_unusable_page_text(blocked) is True


def _long_campaign_page(sentence: str) -> str:
    filler = (
        "Jane Doe is running for Congress to lower costs for working families, fund local schools, "
        "and repair roads and bridges across the district. "
    )
    return "Jane Doe for Congress - Issues\n\n" + filler * 20 + sentence + " " + filler * 5


def test_is_unusable_page_text_keeps_long_page_mentioning_social_security_check():
    page = _long_campaign_page("My opponent would cut your Social Security check.")
    assert len(page) > 1500
    assert _is_unusable_page_text(page) is False
    assert _page_fetch_log_hint("https://janedoe.com/issues", page) is None


def test_is_unusable_page_text_keeps_long_page_saying_forbidden():
    page = _long_campaign_page("Abortion should be forbidden after 15 weeks, with exceptions.")
    assert _is_unusable_page_text(page) is False


def test_is_unusable_page_text_still_rejects_short_cloudflare_interstitial():
    page = (
        "Attention Required! | Cloudflare\n"
        "Please complete the security check to access janedoe.com. "
        "Why do I have to complete a CAPTCHA? Completing the CAPTCHA proves you are a human and "
        "gives you temporary access to the web property. Verify you are human by completing the action below. "
        "Ray ID: 7d1f0e2b3c4a5d6e  Performance & security by Cloudflare"
    )
    assert len(page) < 1500
    assert _is_unusable_page_text(page) is True


def test_is_unusable_page_text_rejects_long_page_with_block_marker_in_title():
    page = "Access Denied\n" + "You don't have permission to access this server. Reference #18. " * 40
    assert len(page) > 1500
    assert _is_unusable_page_text(page) is True


def test_is_unusable_page_text_rejects_empty_page():
    assert _is_unusable_page_text("") is True
    assert _is_unusable_page_text("   \n ") is True


def test_page_fetch_log_hint_reports_failed_fetch_strings():
    url = "https://www.jeffwadlin.com/issues"
    page_text = "[Failed to fetch https://www.jeffwadlin.com/issues: 403 forbidden]"

    hint = _page_fetch_log_hint(url, page_text)

    assert hint is not None
    assert "fetch failed" in hint
    assert "jeffwadlin.com/issues" in hint


def test_page_fetch_log_hint_flags_short_policy_pages():
    url = "https://www.jeffwadlin.com/issues"
    page_text = "Wadlin for Senate This request returned 403 Forbidden."

    hint = _page_fetch_log_hint(url, page_text)

    assert hint is not None
    assert "short policy-page content" in hint or "blocked/unusable" in hint


# ---------------------------------------------------------------------------
# Page fetching tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_page_uses_proxy_fallback_when_primary_unusable():
    """_fetch_page falls back to proxy when direct fetch is too short/useless."""

    class _Resp:
        def __init__(self, text: str, content_type: str = "text/html; charset=utf-8"):
            self.text = text
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

    mock_client = MagicMock()
    mock_client.get = AsyncMock(
        side_effect=[
            _Resp("<html><body>Please enable JavaScript</body></html>"),
            _Resp("<html><body>Please enable JavaScript</body></html>"),
            _Resp("Proxy recovered page text " + ("x" * 500), "text/plain"),
        ]
    )

    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client),
    ):
        result = await _fetch_page("https://www.example.com/issues")

    assert "Proxy recovered page text" in result
    assert "[Failed to fetch" not in result


@pytest.mark.asyncio
async def test_fetch_page_attempts_jeff_wadlin_issues_url():
    """_fetch_page issues a direct request to the exact Wadlin issues URL."""

    class _Resp:
        def __init__(self, text: str, content_type: str = "text/html; charset=utf-8"):
            self.text = text
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

    target_url = "https://www.jeffwadlin.com/issues"
    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=_Resp("Valid issue content " + ("x" * 500)))

    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client),
    ):
        result = await _fetch_page(target_url)

    requested_urls = [call.args[0] for call in mock_client.get.call_args_list if call.args]
    assert requested_urls[0] == target_url, "First HTTP call must be directly to the Wadlin issues URL"
    assert "Valid issue content" in result


@pytest.mark.asyncio
async def test_fetch_page_jeff_wadlin_blocked_falls_back_to_proxy_with_correct_url():
    """When jeffwadlin.com returns a JS stub (~214 chars), _fetch_page retries via jina proxy
    using the original https:// URL (not a downgraded http:// version)."""

    class _Resp:
        def __init__(self, text: str, content_type: str = "text/html; charset=utf-8"):
            self.text = text
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

    target_url = "https://www.jeffwadlin.com/issues"
    expected_proxy_url = f"https://r.jina.ai/{target_url}"
    proxy_content = "Healthcare: I support a universal 80/20 Medicare-for-all option. " + ("x" * 400)

    mock_client = MagicMock()
    mock_client.get = AsyncMock(
        side_effect=[
            # Both direct header profiles return a tiny JS shell (~214 chars after stripping)
            _Resp("<html><body>Please enable JavaScript</body></html>"),
            _Resp("<html><body>Please enable JavaScript</body></html>"),
            # Jina proxy returns real content
            _Resp(proxy_content, "text/plain"),
        ]
    )

    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client),
    ):
        result = await _fetch_page(target_url)

    requested_urls = [call.args[0] for call in mock_client.get.call_args_list if call.args]
    assert requested_urls[0] == target_url, "First call must be the direct Wadlin issues URL"
    assert expected_proxy_url in requested_urls, f"Proxy call must use the original https:// URL \u2014 got: {requested_urls}"
    assert "Medicare-for-all" in result
    assert "[Failed to fetch" not in result


@pytest.mark.asyncio
async def test_fetch_page_short_low_signal_content_prefers_proxy_text():
    """Short low-signal content should trigger proxy probe and prefer richer proxy text."""

    class _Resp:
        def __init__(self, text: str, content_type: str = "text/html; charset=utf-8"):
            self.text = text
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

    target_url = "https://www.example.com/issues"
    expected_proxy_url = f"https://r.jina.ai/{target_url}"
    short_primary = "Issue overview page with minimal content and no detailed policy text." + ("x" * 340)
    rich_proxy = "Healthcare section: supports public option and PBM reform. " + ("y" * 2200)

    mock_client = MagicMock()
    mock_client.get = AsyncMock(
        side_effect=[
            _Resp(short_primary),
            _Resp(rich_proxy, "text/plain"),
        ]
    )

    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client),
    ):
        result = await _fetch_page(target_url)

    requested_urls = [call.args[0] for call in mock_client.get.call_args_list if call.args]
    assert requested_urls[0] == target_url
    assert expected_proxy_url in requested_urls
    assert "public option" in result


@pytest.mark.asyncio
async def test_fetch_page_policy_url_uses_sitemap_fallback_when_direct_and_proxy_fail():
    """When a policy URL is blocked and the proxy fails too, the fallback crawls the
    site's sitemap to recover policy-relevant content. Works for any candidate site."""

    HOST = "www.example-candidate.org"

    class _Resp:
        def __init__(self, text: str, status_code: int = 200, content_type: str = "text/html; charset=utf-8"):
            self.text = text
            self.status_code = status_code
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"Client error '{self.status_code}'",
                    request=httpx.Request("GET", f"https://{HOST}/issues"),
                    response=httpx.Response(self.status_code),
                )

    target_url = f"https://{HOST}/issues"
    proxy_url = f"https://r.jina.ai/{target_url}"
    sitemap_xml = f"""
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://{HOST}/blog</loc></url>
          <url><loc>https://{HOST}/about</loc></url>
        </urlset>
    """
    blog_html = """
        <html><body>
          <p>On healthcare, I support transparent pricing and stronger rural care access.</p>
          <p>On the economy, I support reducing inflation by limiting federal overspending.</p>
          <p>This platform focuses on practical policy changes for working families, including affordability, opportunity, and accountable government.</p>
          <p>These priorities are repeated across campaign materials to provide clarity for voters and avoid vague slogans.</p>
        </body></html>
    """
    about_html = "<html><body><p>Lorem ipsum dolor sit amet.</p></body></html>"

    async def _mock_get(url, headers=None):
        if url == target_url:
            return _Resp("<html><body>404 Not Found</body></html>", status_code=404)
        if url == proxy_url:
            return _Resp(
                "Title: Just a moment... Warning: Target URL returned error 403: Forbidden", content_type="text/plain"
            )
        if url == f"https://{HOST}/sitemap.xml":
            return _Resp(sitemap_xml, content_type="application/xml")
        if url == f"https://{HOST}/sitemap_index.xml":
            return _Resp("<sitemapindex></sitemapindex>", content_type="application/xml")
        if url == f"https://{HOST}/blog":
            return _Resp(blog_html)
        if url == f"https://{HOST}/about":
            return _Resp(about_html)
        return _Resp("<html><body>Not Found</body></html>", status_code=404)

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=_mock_get)

    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client),
    ):
        result = await _fetch_page(target_url)

    assert "Recovered issue-related content" in result
    assert "healthcare" in result.lower()
    assert "economy" in result.lower()
    assert "lorem ipsum" not in result.lower()


def test_extract_links_from_html():
    """_extract_links_from_html extracts same-domain http/https links and strips trailing slashes/fragments."""
    from pipeline_client.agent.web_tools import _extract_links_from_html

    html = """
        <html><body>
            <a href="/issues">Issues</a>
            <a href="https://www.example.com/about/">About</a>
            <a href="https://otherdomain.com/issues">Other</a>
            <a href="#fragment">Anchor</a>
            <a href="javascript:void(0)">JS</a>
            <a href="/platform#environment">Relative Fragment</a>
        </body></html>
    """
    links = _extract_links_from_html(html, "https://www.example.com")
    assert links == [
        "https://www.example.com/issues",
        "https://www.example.com/about",
        "https://www.example.com/platform",
    ]


@pytest.mark.asyncio
async def test_get_homepage_policy_links():
    """get_homepage_policy_links filters extracted links for policy keywords."""
    from pipeline_client.agent.web_tools import get_homepage_policy_links

    homepage_html = """
        <html><body>
            <a href="/issues">Issues Platform</a>
            <a href="/about-me">About candidate</a>
            <a href="/priorities">My Priorities</a>
            <a href="/donate">Donate here</a>
        </body></html>
    """

    class _Resp:
        def __init__(self, text: str):
            self.text = text
            self.status_code = 200

        def raise_for_status(self):
            return None

    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=_Resp(homepage_html))

    with patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client):
        links = await get_homepage_policy_links("https://www.example.com")

    # Should only return policy-related links, matching /issues and /priorities
    assert "https://www.example.com/issues" in links
    assert "https://www.example.com/priorities" in links
    assert "https://www.example.com/about-me" not in links
    assert "https://www.example.com/donate" not in links


@pytest.mark.asyncio
async def test_fetch_page_sitemap_blocked_falls_back_to_homepage_crawl():
    """When sitemaps return 404, fallback falls back to crawling the homepage for policy links."""
    HOST = "www.no-sitemap.com"

    class _Resp:
        def __init__(self, text: str, status_code: int = 200):
            self.text = text
            self.status_code = status_code
            self.headers = {"content-type": "text/html"}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("Err", request=None, response=None)

    homepage_html = f"""
        <html><body>
            <a href="https://{HOST}/priorities">Priorities</a>
        </body></html>
    """
    # Make Priorities HTML longer to pass the 300-char content check
    priorities_html = """
        <html><body>
          <p>On healthcare, I support public option policies to ensure that every citizen has access to affordable care.</p>
          <p>On economy, I support reducing regulatory overhead, which will help small businesses thrive and create new jobs.</p>
          <p>On education, we must increase funding for public schools and support teachers by raising their salaries across the state.</p>
          <p>On the environment, I advocate for investing in clean energy and reducing carbon emissions to protect our future generations.</p>
        </body></html>
    """

    async def _mock_get(url, headers=None):
        if url == f"https://{HOST}/issues":
            return _Resp("404", 404)
        if url == f"https://r.jina.ai/https://{HOST}/issues":
            return _Resp("Forbidden", 403)
        if url in (f"https://{HOST}/sitemap.xml", f"https://{HOST}/sitemap_index.xml"):
            return _Resp("Not Found", 404)
        if url == f"https://{HOST}/":
            return _Resp(homepage_html)
        if url == f"https://{HOST}/priorities":
            return _Resp(priorities_html)
        return _Resp("404", 404)

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=_mock_get)

    with (
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch("pipeline_client.agent.web_tools._get_fetch_client", return_value=mock_client),
    ):
        result = await _fetch_page(f"https://{HOST}/issues")

    assert "Recovered issue-related content" in result
    assert "healthcare" in result.lower()
    assert "economy" in result.lower()


def test_text_proxy_headers_include_api_key_when_configured(monkeypatch):
    """Anonymous r.jina.ai quota exhaustion looks identical to a site block at every call site."""
    from pipeline_client.agent import web_tools

    monkeypatch.delenv("JINA_API_KEY", raising=False)
    assert "Authorization" not in web_tools.text_proxy_headers()

    monkeypatch.setenv("JINA_API_KEY", "test-key")
    assert web_tools.text_proxy_headers()["Authorization"] == "Bearer test-key"


def test_text_proxy_url_is_unchanged():
    from pipeline_client.agent import web_tools

    assert web_tools.text_proxy_url("https://ballotpedia.org/X") == "https://r.jina.ai/https://ballotpedia.org/X"


def test_total_proxy_failure_is_logged_once(monkeypatch, caplog):
    """A run where every proxy fetch fails must say so, not emit N look-alike per-URL errors."""
    import logging

    from pipeline_client.agent import web_tools

    monkeypatch.delenv("JINA_API_KEY", raising=False)
    monkeypatch.setattr(web_tools, "_proxy_attempts", 0)
    monkeypatch.setattr(web_tools, "_proxy_failures", 0)
    monkeypatch.setattr(web_tools, "_proxy_outage_logged", False)

    with caplog.at_level(logging.WARNING, logger=web_tools.logger.name):
        for _ in range(8):
            web_tools.record_proxy_result(ok=False)

    outage_warnings = [record for record in caplog.records if "has failed all" in record.getMessage()]
    assert len(outage_warnings) == 1
    assert "JINA_API_KEY" in outage_warnings[0].getMessage()
    assert (web_tools._proxy_attempts, web_tools._proxy_failures) == (8, 8)


def test_proxy_success_prevents_outage_warning(monkeypatch, caplog):
    import logging

    from pipeline_client.agent import web_tools

    monkeypatch.delenv("JINA_API_KEY", raising=False)
    monkeypatch.setattr(web_tools, "_proxy_attempts", 0)
    monkeypatch.setattr(web_tools, "_proxy_failures", 0)
    monkeypatch.setattr(web_tools, "_proxy_outage_logged", False)

    with caplog.at_level(logging.WARNING, logger=web_tools.logger.name):
        web_tools.record_proxy_result(ok=True)
        for _ in range(8):
            web_tools.record_proxy_result(ok=False)

    assert not [record for record in caplog.records if "has failed all" in record.getMessage()]


def test_spreadsheet_urls_are_detected_as_tabular():
    from pipeline_client.agent.web_tools import is_tabular_document

    assert is_tabular_document("https://sos.nebraska.gov/x/Statewide_Candidate_Filing_List.xlsx")
    assert is_tabular_document("https://example.gov/list.csv")
    assert not is_tabular_document("https://ballotpedia.org/Some_Race,_2026")
    assert not is_tabular_document("https://example.gov/list.pdf")


def test_xlsx_extraction_reads_rows_without_a_spreadsheet_dependency():
    """Several states publish the certified candidate list as .xlsx.

    The text proxy answers 422 for those even though the file downloads fine, so
    the authoritative roster source was unreadable and finalization deadlocked.
    """
    import io
    import zipfile

    from pipeline_client.agent.web_tools import _xlsx_to_text

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    shared = (
        f'<sst xmlns="{ns}">'
        "<si><t>For Representative in Congress</t></si>"
        "<si><t>District 02</t></si>"
        "<si><t>Denise Powell</t></si>"
        "</sst>"
    )
    sheet = (
        f'<worksheet xmlns="{ns}"><sheetData>'
        '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c><c t="s"><v>2</v></c></row>'
        "<row><c><v>2026</v></c></row>"
        "</sheetData></worksheet>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", shared)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)

    text = _xlsx_to_text(buffer.getvalue())

    assert "For Representative in Congress | District 02 | Denise Powell" in text
    assert "2026" in text


@pytest.mark.asyncio
async def test_each_logical_search_reserves_one_budget_slot(run_acc):
    """Three logical searches cost three budget slots, all on Searlo."""
    from pipeline_client.agent.web_tools import _serper_search

    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=_searlo_ok())
    mock_client.post = AsyncMock()

    with (
        patch("pipeline_client.agent.web_tools._get_search_client", return_value=mock_client),
        patch("pipeline_client.agent.web_tools._get_search_cache", return_value=None),
        patch.dict(os.environ, {"SEARLO_API_KEY": "k", "SERPER_API_KEY": "legacy"}),
    ):
        first = await _serper_search("first query")
        second = await _serper_search("second query")
        third = await _serper_search("third query")

    assert first and second and third
    assert mock_client.post.await_count == 0
    assert mock_client.get.await_count == 3
    assert run_acc["serper_calls"] == 0
    assert run_acc["searlo_calls"] == 3


@pytest.mark.asyncio
async def test_searlo_outage_flag_does_not_leak_between_runs():
    """A fresh run re-probes Searlo in case the outage has cleared."""
    from pipeline_client.agent import cost as cost_module
    from pipeline_client.agent.cost import mark_search_provider_exhausted, search_provider_exhausted

    first_run = {"searlo_calls": 0}
    token = cost_module._cost_ctx.set(first_run)
    try:
        mark_search_provider_exhausted("searlo")
        assert search_provider_exhausted("searlo") is True
    finally:
        cost_module._cost_ctx.reset(token)

    second_run = {"searlo_calls": 0}
    token = cost_module._cost_ctx.set(second_run)
    try:
        assert search_provider_exhausted("searlo") is False
    finally:
        cost_module._cost_ctx.reset(token)


# ---------------------------------------------------------------------------
# SSRF guard
# ---------------------------------------------------------------------------


def _resolve_to(monkeypatch, *addresses):
    import socket

    from pipeline_client.agent import web_tools

    def fake_getaddrinfo(hostname):
        return [
            (socket.AF_INET6 if ":" in addr else socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, 0)) for addr in addresses
        ]

    monkeypatch.setattr(web_tools, "_getaddrinfo", fake_getaddrinfo)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_validate_url_blocks_non_public_addresses(monkeypatch, address):
    from pipeline_client.agent.web_tools import UnsafeURLError, _validate_url

    _resolve_to(monkeypatch, address)
    with pytest.raises(UnsafeURLError):
        _validate_url("https://attacker.example/path")


def test_validate_url_blocks_when_any_resolved_address_is_private(monkeypatch):
    from pipeline_client.agent.web_tools import UnsafeURLError, _validate_url

    _resolve_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    with pytest.raises(UnsafeURLError):
        _validate_url("https://rebinding.example/")


def test_validate_url_blocks_literal_private_ips_without_dns():
    from pipeline_client.agent.web_tools import UnsafeURLError, _validate_url

    for url in ("http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/latest/meta-data"):
        with pytest.raises(UnsafeURLError):
            _validate_url(url)


def test_validate_url_fails_closed_on_dns_error(monkeypatch):
    import socket

    from pipeline_client.agent import web_tools

    def broken(hostname):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(web_tools, "_getaddrinfo", broken)
    with pytest.raises(web_tools.UnresolvableHostError, match="Name or service not known"):
        web_tools._validate_url("https://nowhere.example/")


def test_validate_url_allows_public_addresses(monkeypatch):
    from pipeline_client.agent.web_tools import _validate_url

    _resolve_to(monkeypatch, "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946")
    _validate_url("https://www.example.com/")


@pytest.mark.asyncio
async def test_get_validated_rejects_redirect_to_metadata_server(monkeypatch):
    from pipeline_client.agent.web_tools import UnsafeURLError, _get_validated

    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/computeMetadata/v1/"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(UnsafeURLError):
            await _get_validated(client, "https://www.example.com/redirect")


@pytest.mark.asyncio
async def test_get_validated_caps_body_size():
    from pipeline_client.agent.web_tools import ResponseTooLarge, _get_validated

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"x" * 10_000)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resp = await _get_validated(client, "https://www.example.com/big", max_bytes=1_000)
        assert len(resp.content) == 1_000
        assert resp.text == "x" * 1_000
        with pytest.raises(ResponseTooLarge):
            await _get_validated(client, "https://www.example.com/big", max_bytes=1_000, truncate=False)


@pytest.mark.asyncio
async def test_ssrf_request_hook_validates_each_request(monkeypatch):
    from pipeline_client.agent.web_tools import UnsafeURLError, ssrf_request_hook

    def handler(request):
        if request.url.host == "www.example.com":
            return httpx.Response(301, headers={"location": "http://127.0.0.1/admin"})
        return httpx.Response(200)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks={"request": [ssrf_request_hook]}
    ) as client:
        with pytest.raises(UnsafeURLError):
            await client.get("https://www.example.com/")


def test_per_loop_clients_are_pruned_when_their_loop_closes():
    import asyncio

    from pipeline_client.agent import web_tools

    async def grab():
        return web_tools._get_fetch_client()

    first_loop = asyncio.new_event_loop()
    first = first_loop.run_until_complete(grab())
    first_loop.close()

    second_loop = asyncio.new_event_loop()
    try:
        second = second_loop.run_until_complete(grab())
        assert second is not first
        assert first_loop not in web_tools._fetch_clients_by_loop
        assert web_tools._fetch_clients_by_loop.get(second_loop) is second
    finally:
        second_loop.run_until_complete(second.aclose())
        second_loop.close()
