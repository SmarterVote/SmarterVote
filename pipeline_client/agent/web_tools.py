"""Web fetching, HTML stripping, and Searlo search with caching.

All HTTP-level infrastructure for the research agent lives here.
"""

import asyncio
import io
import ipaddress
import logging
import os
import random
import re
import socket
import weakref
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

import httpx

from .cost import (
    mark_search_provider_exhausted,
    record_fetched_chars,
    reserve_page_fetch,
    reserve_search_call,
    search_provider_exhausted,
)
from .run_budget import RunBudget
from .spend_guard import active_spend_guard

logger = logging.getLogger("pipeline")
# Wikimedia API policy requires an identifying User-Agent with contact details.
_WIKIMEDIA_API_UA = "SmarterVoteBot/1.0 (https://smarter.vote; contact: dev@smarter.vote)"
_SEARCH_MAX_QUERY_CHARS = 500

# ---------------------------------------------------------------------------
# Search cache
# ---------------------------------------------------------------------------


#: Set by the results phase: a count cached an hour ago is a wrong count.
_fresh_reads_only: ContextVar[bool] = ContextVar("fresh_reads_only", default=False)

#: Every page and search result text read inside fresh_web_reads, so a reported
#: count can be checked against what was actually read.
_fresh_read_texts: ContextVar[Optional[List[str]]] = ContextVar("fresh_read_texts", default=None)


@contextmanager
def fresh_web_reads() -> Iterator[List[str]]:
    """Skip cached searches and pages inside this block, and collect what is read."""
    texts: List[str] = []
    token = _fresh_reads_only.set(True)
    texts_token = _fresh_read_texts.set(texts)
    try:
        yield texts
    finally:
        _fresh_read_texts.reset(texts_token)
        _fresh_reads_only.reset(token)


def fresh_read_texts() -> Optional[List[str]]:
    """What this fresh-read block has read so far, or None outside one."""
    return _fresh_read_texts.get()


def _collect_read_text(text: str) -> None:
    texts = _fresh_read_texts.get()
    if texts is not None and text:
        texts.append(text)


def _get_search_cache():
    """Return the shared SearchCache instance, or None if unavailable."""
    try:
        from pipeline_client.agent.search_cache import get_search_cache

        return get_search_cache()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# HTML stripping
# ---------------------------------------------------------------------------


def _strip_html(html: str) -> str:
    """Strip HTML tags and collapse whitespace to get readable page text."""
    text = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    # Replace block-level tags with newlines so paragraphs stay readable
    text = re.sub(r"</(p|div|li|h[1-6]|tr|br)[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    for entity, char in [
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&nbsp;", " "),
        ("&quot;", '"'),
        ("&#39;", "'"),
    ]:
        text = text.replace(entity, char)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Control characters are invalid in JSON strings; keep tab, newline and carriage return.
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PAGE_MAX_CHARS = 16000
_PAGE_MIN_USEFUL_CHARS = 300
_PAGE_PROXY_RETRY_CHARS = 900
_BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_BROWSER_HTML_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

# ---------------------------------------------------------------------------
# URL validation (SSRF protection)
# ---------------------------------------------------------------------------


class UnsafeURLError(ValueError):
    """The URL uses a disallowed scheme or resolves to a non-public address."""


class UnresolvableHostError(httpx.ConnectError):
    """The URL's host did not resolve, so the fetch must not proceed.

    The message carries the resolver's own text, which the link checker uses to tell a dead host from a DNS blip.
    """


# ``ipaddress``'s is_* properties miss some of these (carrier-grade NAT is not ``is_private``).
_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),  # "this network"
    ipaddress.ip_network("10.0.0.0/8"),  # RFC 1918
    ipaddress.ip_network("100.64.0.0/10"),  # carrier-grade NAT (RFC 6598)
    ipaddress.ip_network("127.0.0.0/8"),  # loopback
    ipaddress.ip_network("169.254.0.0/16"),  # link-local / GCP metadata
    ipaddress.ip_network("172.16.0.0/12"),  # RFC 1918
    ipaddress.ip_network("192.0.0.0/24"),  # IETF protocol assignments
    ipaddress.ip_network("192.168.0.0/16"),  # RFC 1918
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("::/128"),  # unspecified
    ipaddress.ip_network("::1/128"),  # IPv6 loopback
    ipaddress.ip_network("fc00::/7"),  # IPv6 ULA
    ipaddress.ip_network("fe80::/10"),  # IPv6 link-local
]


def _is_blocked_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True when *addr* is not a routable public address."""
    if isinstance(addr, ipaddress.IPv6Address):
        mapped = addr.ipv4_mapped or addr.sixtofour
        if mapped is not None and _is_blocked_address(mapped):
            return True
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_unspecified
        or addr.is_multicast
    ):
        return True
    return any(addr.version == network.version and addr in network for network in _BLOCKED_NETWORKS)


def _url_hostname(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Disallowed URL scheme: {parsed.scheme!r}")
    hostname = parsed.hostname
    if not hostname:
        raise UnsafeURLError("URL has no hostname")
    return hostname


def _literal_ip(hostname: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        return None


def _getaddrinfo(hostname: str) -> list:
    """Indirection over ``socket.getaddrinfo`` so tests can stub DNS without patching ``socket``."""
    return socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)


def _check_host_addresses(hostname: str) -> None:
    """Resolve *hostname* (all A/AAAA records) and fail closed on any non-public address."""
    literal = _literal_ip(hostname)
    if literal is not None:
        addresses = [literal]
    else:
        try:
            infos = _getaddrinfo(hostname)
        except (socket.gaierror, UnicodeError) as exc:
            raise UnresolvableHostError(f"DNS resolution failed for {hostname}: {exc}") from exc
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
            except ValueError:
                continue
        if not addresses:
            raise UnresolvableHostError(f"DNS resolution returned no addresses for {hostname}")
    for addr in addresses:
        if _is_blocked_address(addr):
            raise UnsafeURLError(f"URL resolves to private/internal address: {addr}")


def _validate_url(url: str) -> None:
    """Raise if the URL uses a disallowed scheme or targets a non-public address.

    A host that does not resolve fails closed too, because the fetch would resolve it again itself.
    Blocking: use ``_validate_url_async`` from coroutines.
    """
    _check_host_addresses(_url_hostname(url))


async def _validate_url_async(url: str) -> None:
    """``_validate_url`` with the DNS lookup moved off the event loop."""
    hostname = _url_hostname(url)
    if _literal_ip(hostname) is not None:
        _check_host_addresses(hostname)
        return
    await asyncio.to_thread(_check_host_addresses, hostname)


async def ssrf_request_hook(request: httpx.Request) -> None:
    """httpx ``event_hooks["request"]`` hook validating every request, redirects included."""
    await _validate_url_async(str(request.url))


# Bounds memory for hostile or huge responses, decompression bombs included: the cap applies after decoding.
MAX_PAGE_BYTES = 5 * 1024 * 1024


class ResponseTooLarge(ValueError):
    """A response body exceeded the caller's byte cap."""


async def _read_capped(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: Dict[str, str] | None,
    max_bytes: int,
    truncate: bool,
    timeout: float | None = None,
) -> httpx.Response:
    """Stream a GET and buffer at most *max_bytes* of (decoded) body."""
    extra: Dict[str, Any] = {"timeout": timeout} if timeout is not None else {}
    async with client.stream("GET", url, headers=headers, follow_redirects=False, **extra) as streamed:
        chunks: List[bytes] = []
        total = 0
        truncated = False
        async for chunk in streamed.aiter_bytes():
            remaining = max_bytes - total
            if len(chunk) > remaining:
                if not truncate:
                    raise ResponseTooLarge(f"Response from {url} exceeded {max_bytes} bytes")
                chunks.append(chunk[:remaining])
                total = max_bytes
                truncated = True
                break
            chunks.append(chunk)
            total += len(chunk)
        response_headers = [
            (name, value)
            for name, value in streamed.headers.multi_items()
            if name.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
        ]
        response = httpx.Response(
            status_code=streamed.status_code,
            headers=response_headers,
            content=b"".join(chunks),
            request=streamed.request,
            extensions=streamed.extensions,
        )
        if truncated:
            logger.debug("Truncated response from %s at %d bytes", url, max_bytes)
        return response


async def _get_validated(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: Dict[str, str] | None = None,
    max_redirects: int = 5,
    max_bytes: int | None = None,
    truncate: bool = True,
    timeout: float | None = None,
) -> httpx.Response:
    """GET a URL while validating each redirect target before following it.

    With *max_bytes* and a real ``httpx.AsyncClient`` the body is streamed and
    capped (truncated, or ``ResponseTooLarge`` when ``truncate`` is False).
    """
    current_url = url
    for _ in range(max_redirects + 1):
        await _validate_url_async(current_url)
        if max_bytes is not None and isinstance(client, httpx.AsyncClient):
            resp = await _read_capped(
                client, current_url, headers=headers, max_bytes=max_bytes, truncate=truncate, timeout=timeout
            )
        elif timeout is not None:
            resp = await client.get(current_url, headers=headers, timeout=timeout)
        else:
            resp = await client.get(current_url, headers=headers)
        if not getattr(resp, "is_redirect", False):
            return resp
        location = resp.headers.get("location")
        if not location:
            return resp
        current_url = urljoin(str(resp.url), location)
    raise ValueError(f"Too many redirects while fetching {url}")


_UNUSABLE_PAGE_MARKERS = [
    "enable javascript",
    "please enable javascript",
    "turn javascript on",
    "access denied",
    "forbidden",
    "attention required",
    "verify you are human",
    "captcha",
    "cloudflare",
    "security check",
    "temporarily unavailable",
    "the request could not be satisfied",
    "request blocked",
    "error 403",
    "403 error",
    "generated by cloudfront",
    "you don't have permission to access",
    "our systems have detected unusual traffic",
]

# Real pages use these words in prose ("access denied to voters"), so a marker counts only when the page is short
# or the marker is near the top, as on block pages.
_UNUSABLE_MARKER_MAX_PAGE_CHARS = 1500
_UNUSABLE_MARKER_HEAD_CHARS = 300

_POLICY_PATH_TOKENS = [
    "issue",
    "issues",
    "policy",
    "policies",
    "platform",
    "priorit",
    "learn",
    "blog",
    "about",
]

_NON_POLICY_PATH_TOKENS = [
    "donate",
    "volunteer",
    "events",
    "join",
    "orientation",
    "testing",
    "sitemap",
]

_POLICY_TEXT_TOKENS = [
    "issues",
    "healthcare",
    "econom",
    "tax",
    "immigration",
    "border",
    "guns",
    "education",
    "abortion",
    "reproductive",
    "climate",
    "energy",
    "foreign",
    "defense",
    "election",
    "voting",
    "social justice",
    "technology",
    "liberty",
    "freedom",
    "democracy",
    "rights",
    "responsibility",
    "constitution",
    "federal",
    "inflation",
    "debt",
    "artificial intelligence",
]

_LOW_SIGNAL_PAGE_MARKERS = [
    "lorem ipsum",
    "created with nationbuilder",
    "please check your email for a link to activate",
]

_BOILERPLATE_SEGMENT_MARKERS = [
    "paid for by",
    "all rights reserved",
    "created with nationbuilder",
    "join my campaign",
    "contributions are not tax deductible",
    "dolor sit amet",
    "consectetur adipiscing",
    "eiusmod tempor incididunt",
    "ut enim ad minim veniam",
    "duis aute irure",
    "excepteur sint occaecat",
    "mollit anim id est laborum",
]

_POLICY_URL_PATH_TOKENS = [
    "/issue",
    "/policy",
    "/polic",
    "/platform",
    "/priorit",
    "/position",
    "/stance",
    "/agenda",
    "/on-the-issues",
    "/where-i-stand",
    "/values",
    "/beliefs",
    "/stands",
]

# ---------------------------------------------------------------------------
# Per-event-loop HTTP client singletons
# ---------------------------------------------------------------------------

# Keyed weakly by the loop object, not ``id(loop)``, which is reused after a loop is collected.
_fetch_clients_by_loop: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = weakref.WeakKeyDictionary()
_search_clients_by_loop: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def _loop_client(cache: "weakref.WeakKeyDictionary", factory: Any) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    for stale_loop in [lp for lp, client in list(cache.items()) if lp.is_closed() or client.is_closed]:
        cache.pop(stale_loop, None)
    client = cache.get(loop)
    if client is None or client.is_closed:
        client = factory()
        cache[loop] = client
    return client


def _get_fetch_client() -> httpx.AsyncClient:
    """Return a per-event-loop AsyncClient for page fetches."""
    return _loop_client(
        _fetch_clients_by_loop,
        lambda: httpx.AsyncClient(timeout=20, follow_redirects=False, headers={"User-Agent": _BROWSER_UA}),
    )


TEXT_PROXY_BASE = "https://r.jina.ai/"

# Without JINA_API_KEY, r.jina.ai answers 403/429 once the shared quota is spent, which looks like the site
# blocking us.
_proxy_attempts = 0
_proxy_failures = 0
_proxy_outage_logged = False


def text_proxy_url(url: str) -> str:
    return f"{TEXT_PROXY_BASE}{url}"


def text_proxy_headers() -> Dict[str, str]:
    headers = {"User-Agent": _BROWSER_UA}
    api_key = os.environ.get("JINA_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def record_proxy_result(*, ok: bool) -> None:
    """Track proxy health, and warn once when every attempt of a run has failed."""
    global _proxy_attempts, _proxy_failures, _proxy_outage_logged
    _proxy_attempts += 1
    if not ok:
        _proxy_failures += 1
    if (
        not _proxy_outage_logged
        and _proxy_attempts >= 5
        and _proxy_failures == _proxy_attempts
        and not os.environ.get("JINA_API_KEY", "").strip()
    ):
        _proxy_outage_logged = True
        logger.warning(
            "Text proxy (%s) has failed all %d attempts this run. Anonymous quota is likely exhausted; "
            "set JINA_API_KEY so page fetches can reach retrievable (tier 1/2) evidence instead of "
            "falling back to search snippets.",
            TEXT_PROXY_BASE,
            _proxy_attempts,
        )


_TABULAR_EXTENSIONS = (".xlsx", ".xlsm", ".csv", ".tsv")


def is_tabular_document(url: str) -> bool:
    """True for spreadsheet/CSV URLs, which states use for certified candidate lists and the text proxy answers 422 for."""
    path = urlparse(url or "").path.lower()
    return path.endswith(_TABULAR_EXTENSIONS)


def _xlsx_to_text(payload: bytes) -> str:
    """Extract the first worksheet's rows from an .xlsx (a zip of XML) without a spreadsheet dependency."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        shared: List[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in root.findall(f"{ns}si"):
                shared.append("".join(node.text or "" for node in item.iter(f"{ns}t")))
        sheets = [name for name in archive.namelist() if name.startswith("xl/worksheets/sheet")]
        if not sheets:
            return ""
        root = ElementTree.fromstring(archive.read(sorted(sheets)[0]))
        lines: List[str] = []
        for row in root.iter(f"{ns}row"):
            cells: List[str] = []
            for cell in row.findall(f"{ns}c"):
                value = cell.find(f"{ns}v")
                if value is None or value.text is None:
                    continue
                if cell.get("t") == "s":
                    index = int(value.text)
                    cells.append(shared[index] if 0 <= index < len(shared) else "")
                else:
                    cells.append(value.text)
            if any(cell.strip() for cell in cells):
                lines.append(" | ".join(cells))
        return "\n".join(lines)


async def _fetch_tabular_document(client: httpx.AsyncClient, url: str) -> Optional[str]:
    """Download and flatten a spreadsheet/CSV directly, bypassing the text proxy."""
    # A truncated spreadsheet is unreadable, so oversize documents fail outright.
    resp = await _get_validated(client, url, max_bytes=MAX_PAGE_BYTES * 4, truncate=False)
    resp.raise_for_status()
    path = urlparse(url).path.lower()
    if path.endswith((".xlsx", ".xlsm")):
        return _xlsx_to_text(resp.content)
    return resp.text


def _get_search_client() -> httpx.AsyncClient:
    """Return a per-event-loop AsyncClient for search API calls."""
    return _loop_client(_search_clients_by_loop, lambda: httpx.AsyncClient(timeout=_SEARLO_ATTEMPT_TIMEOUT_SECONDS))


# ---------------------------------------------------------------------------
# Page fetching
# ---------------------------------------------------------------------------


async def _fetch_page(url: str) -> str:
    """Fetch a URL and return stripped text content, with caching and fallback."""
    text = await _fetch_page_text(url)
    _collect_read_text(text)
    return text


async def _fetch_page_text(url: str) -> str:
    try:
        await _validate_url_async(url)
    except UnresolvableHostError:
        # Direct hops re-validate and fail closed; the text proxy resolves on its own network and may still work.
        pass
    except ValueError as exc:
        logger.warning("Blocked fetch of disallowed URL %s: %s", url, exc)
        return f"[Blocked: {exc}]"

    cache = None if _fresh_reads_only.get() else _get_search_cache()
    if cache:
        cached = cache.get_page(url)
        if cached:
            logger.debug(f"Page cache HIT: {url[:60]}")
            return cached
    if not reserve_page_fetch():
        return "[Page fetch budget reached; use the evidence already collected.]"

    failure_reasons: List[str] = []
    text = await _read_page(_get_fetch_client(), url, failure_reasons)
    if not text:
        return f"[Failed to fetch {url}: {' | '.join(failure_reasons[:3])}]"
    if cache:
        cache.set_page(url, text)
    return text


async def _read_page(client: httpx.AsyncClient, url: str, failure_reasons: List[str]) -> Optional[str]:
    """Try each way of reading *url* in turn: spreadsheet, direct, text proxy, then the site's other policy pages."""
    if is_tabular_document(url):
        try:
            text = await _fetch_tabular_document(client, url)
            if text and text.strip():
                text = _truncate_page(text)
                record_fetched_chars(len(text))
                return text
            failure_reasons.append("tabular document contained no readable rows")
        except Exception as exc:
            failure_reasons.append(f"tabular fetch: {exc}")

    # Some campaign sites block one header profile but allow the other.
    for headers in (None, _BROWSER_HTML_HEADERS):
        try:
            text = _readable_text(await _get_page(client, url, headers))
        except Exception as exc:
            failure_reasons.append(str(exc))
            continue
        if _is_unusable_page_text(text):
            failure_reasons.append("primary_fetch_unusable_content")
            continue
        record_fetched_chars(len(text))
        # Some anti-bot pages return HTTP 200 with short generic text, so a short page is checked against the proxy.
        if len(text) < _PAGE_PROXY_RETRY_CHARS:
            try:
                proxy_text = await _fetch_via_proxy(client, url)
                if not _is_unusable_page_text(proxy_text) and len(proxy_text) > len(text) + 200:
                    proxy_text = _truncate_page(proxy_text)
                    record_fetched_chars(len(proxy_text) - len(text))
                    return proxy_text
            except Exception as exc:
                failure_reasons.append(f"short-page proxy probe: {exc}")
        return _truncate_page(text)

    try:
        text = await _fetch_via_proxy(client, url)
        if not _is_unusable_page_text(text):
            text = _truncate_page(text)
            record_fetched_chars(len(text))
            return text
        failure_reasons.append("proxy_unusable_content")
    except Exception as exc:
        failure_reasons.append(f"proxy: {exc}")

    text = await _try_sitemap_policy_fallback(url, client, failure_reasons)
    if text:
        record_fetched_chars(len(text))
    return text


async def _get_page(client: httpx.AsyncClient, url: str, headers: Dict[str, str] | None = None) -> httpx.Response:
    resp = await _get_validated(client, url, headers=headers, max_bytes=MAX_PAGE_BYTES)
    resp.raise_for_status()
    return resp


async def _fetch_via_proxy(client: httpx.AsyncClient, url: str) -> str:
    """Fetch *url* through the text proxy, recording whether the proxy delivered a usable page."""
    try:
        resp = await _get_page(client, text_proxy_url(url), text_proxy_headers())
    except Exception:
        record_proxy_result(ok=False)
        raise
    text = resp.text.strip()
    record_proxy_result(ok=not _is_unusable_page_text(text))
    return text


def _readable_text(resp: httpx.Response) -> str:
    content_type = resp.headers.get("content-type", "")
    if "html" in content_type or "text" in content_type:
        return _strip_html(resp.text)
    return f"[Non-text content: {content_type}]"


def _truncate_page(text: str) -> str:
    if len(text) <= _PAGE_MAX_CHARS:
        return text
    return text[:_PAGE_MAX_CHARS] + f"\n\n[...truncated at {_PAGE_MAX_CHARS} chars]"


# ---------------------------------------------------------------------------
# Sitemap / policy page helpers
# ---------------------------------------------------------------------------


def _extract_sitemap_urls(xml_text: str, site_host: str) -> List[str]:
    urls = re.findall(r"<loc>(.*?)</loc>", xml_text or "", flags=re.IGNORECASE)
    out: List[str] = []
    for raw in urls:
        u = (raw or "").strip()
        if not u:
            continue
        parsed = urlparse(u)
        if parsed.scheme not in {"http", "https"}:
            continue
        if parsed.netloc.lower() != site_host.lower():
            continue
        if u not in out:
            out.append(u)
    return out


def _extract_policy_segments(text: str) -> List[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []

    segments = [re.sub(r"\s+", " ", segment).strip() for segment in re.split(r"\n+|(?<=[.!?])\s+", cleaned)]

    def select(minimum_chars: int, limit: int, wanted: Callable[[str], bool]) -> List[str]:
        chosen: Dict[str, str] = {}
        for segment in segments:
            low = segment.lower()
            if len(segment) < minimum_chars or segment.count(",") > 20 or not wanted(low):
                continue
            if any(marker in low for marker in _LOW_SIGNAL_PAGE_MARKERS + _BOILERPLATE_SEGMENT_MARKERS):
                continue
            chosen.setdefault(low[:180], segment)
            if len(chosen) >= limit:
                break
        return list(chosen.values())

    # Campaign pages with no issue keywords fall back to any substantive prose.
    selected = select(30, 16, lambda low: any(token in low for token in _POLICY_TEXT_TOKENS)) or select(
        60, 8, lambda low: "skip to main content" not in low and not low.startswith(("login", "volunteer"))
    )
    if selected:
        return selected

    compact = re.sub(r"\s+", " ", cleaned)
    compact = re.sub(
        r"\b(skip to main content|volunteer|events|donate|login|home|learn more|created with nationbuilder|please check your email for a link to activate|lorem ipsum)\b",
        " ",
        compact,
        flags=re.IGNORECASE,
    )
    compact = re.sub(r"\s+", " ", compact).strip()
    compact_low = compact.lower()
    if len(compact) >= 120 and not any(marker in compact_low for marker in _BOILERPLATE_SEGMENT_MARKERS):
        return [compact[:1200]]
    return []


async def _try_sitemap_policy_fallback(url: str, client: httpx.AsyncClient, failure_reasons: List[str]) -> Optional[str]:
    if not _is_likely_policy_url(url):
        return None

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None

    homepage_url = f"{parsed.scheme}://{parsed.netloc}/"
    discovered_pages = [homepage_url]
    for sitemap_url in (urljoin(homepage_url, "/sitemap.xml"), urljoin(homepage_url, "/sitemap_index.xml")):
        try:
            resp = await _get_page(client, sitemap_url, _BROWSER_HTML_HEADERS)
            discovered_pages.extend(_extract_sitemap_urls(resp.text, parsed.netloc))
        except Exception as exc:
            failure_reasons.append(f"sitemap({sitemap_url}): {exc}")

    if len(set(discovered_pages)) == 1:
        try:
            resp = await _get_page(client, homepage_url, _BROWSER_HTML_HEADERS)
            homepage_links = _extract_links_from_html(resp.text, homepage_url)
            discovered_pages.extend(homepage_links)
            failure_reasons.append(f"sitemap empty/failed; crawled homepage and found {len(homepage_links)} links")
        except Exception as exc:
            failure_reasons.append(f"homepage-crawl fallback: {exc}")

    def _priority(page_url: str) -> tuple[int, int]:
        parsed_url = urlparse(page_url)
        path = parsed_url.path.lower()
        if any(token in path for token in _NON_POLICY_PATH_TOKENS):
            return (1000, len(page_url))
        token_score = sum(1 for token in _POLICY_PATH_TOKENS if token in path)
        return (-token_score, len(page_url))

    ranked_candidates = sorted(dict.fromkeys(discovered_pages), key=_priority)
    candidates = [u for u in ranked_candidates if _priority(u)[0] < 1000][:8]
    if not candidates:
        candidates = [homepage_url]
    recovered_segments: List[str] = []
    source_urls: List[str] = []

    for candidate_url in candidates:
        try:
            text = _readable_text(await _get_page(client, candidate_url, _BROWSER_HTML_HEADERS))
            if _is_unusable_page_text(text):
                continue

            segments = _extract_policy_segments(text)
            if not segments:
                continue

            recovered_segments.extend(segments)
            source_urls.append(candidate_url)
            if len(recovered_segments) >= 12:
                break
        except Exception as exc:
            failure_reasons.append(f"policy-page({candidate_url}): {exc}")

    if not recovered_segments:
        return None

    unique_sources = source_urls[:4]
    header = "Recovered issue-related content from campaign sitemap pages after direct/proxy issue URL fetch failed."
    source_block = "\n".join(f"- {u}" for u in unique_sources)
    content_block = "\n".join(f"- {s}" for s in recovered_segments[:12])
    return _truncate_page(f"{header}\nSources:\n{source_block}\n\nExtracted points:\n{content_block}")


# ---------------------------------------------------------------------------
# Page content helpers
# ---------------------------------------------------------------------------


def _matched_block_marker(text: str) -> Optional[str]:
    """Return the first marker that signals a block page, else None."""
    stripped = (text or "").strip()
    if len(stripped) < _UNUSABLE_MARKER_MAX_PAGE_CHARS:
        region = stripped.lower()
    else:
        region = stripped[:_UNUSABLE_MARKER_HEAD_CHARS].lower()
    for marker in _UNUSABLE_PAGE_MARKERS:
        if marker in region:
            return marker
    return None


def _is_unusable_page_text(text: str) -> bool:
    """Return True for empty/blocked/placeholder pages that lack usable substance."""
    if not text or not text.strip():
        return True

    lowered = text.lower()
    if _matched_block_marker(text):
        return True

    if len(text.strip()) < _PAGE_MIN_USEFUL_CHARS and "[failed to fetch" not in lowered:
        return True

    return False


def _is_likely_policy_url(url: str) -> bool:
    lowered = (url or "").lower()
    return any(token in lowered for token in _POLICY_URL_PATH_TOKENS)


def _page_fetch_log_hint(url: str, page_text: str) -> Optional[str]:
    """Return a concise warning hint for suspicious fetch results, else None."""
    text = (page_text or "").strip()
    lowered = text.lower()

    if lowered.startswith("[failed to fetch"):
        return f"fetch failed for {url[:80]} — {text[:220]}"

    marker = _matched_block_marker(text)
    if marker:
        return f"content appears blocked/unusable for {url[:80]} (marker='{marker}', chars={len(text)})"

    if _is_likely_policy_url(url) and 0 < len(text) < _PAGE_PROXY_RETRY_CHARS:
        preview = " ".join(text.split())[:180]
        return f"short policy-page content for {url[:80]} ({len(text)} chars). preview='{preview}'"

    return None


# ---------------------------------------------------------------------------
# Searlo web/image search (with caching)
# ---------------------------------------------------------------------------


class SearchProviderUnavailable(RuntimeError):
    """Raised when the search provider cannot serve this run.

    Letting this escape the agent loop stops the phase instead of silently
    substituting uncited model knowledge for web research.
    """


#: 520-524 are the Cloudflare origin errors Searlo returns when its backend is down or slow.
_TRANSIENT_SEARCH_STATUSES = frozenset({429, 500, 502, 503, 504, 520, 521, 522, 523, 524})

#: Outer ceiling the agent loop puts on one search tool call. Searlo's whole retry schedule below must finish
#: inside it, or an outage reads as a tool timeout instead of SearchProviderUnavailable.
SEARCH_TOOL_TIMEOUT_SECONDS = 60.0

#: From 2027 Searlo reads every search live: most answers take 1-2s, but about 1 in 15 takes ~12s while a
#: result page makes the visitor wait, and Searlo advises waiting up to 30s. A slow answer is healthy, so one
#: attempt waits 25s; a second attempt covers a fast transient error. Failed calls are not charged.
_SEARLO_MAX_ATTEMPTS = 2
_SEARLO_ATTEMPT_TIMEOUT_SECONDS = 25.0
_SEARLO_BACKOFF_BASE_SECONDS = 1.0
_SEARLO_BACKOFF_MAX_JITTER = 1.2
_SEARLO_BACKOFF_CAP_SECONDS = 4.0


def _searlo_backoff_seconds(attempt: int) -> float:
    jitter = random.uniform(0.8, _SEARLO_BACKOFF_MAX_JITTER)
    return min(_SEARLO_BACKOFF_CAP_SECONDS, _SEARLO_BACKOFF_BASE_SECONDS * (2**attempt) * jitter)


def searlo_worst_case_seconds(max_attempts: int = _SEARLO_MAX_ATTEMPTS) -> float:
    """Upper bound on one Searlo search: every attempt times out, max jitter on every backoff."""
    attempts = max(1, max_attempts)
    backoff = sum(
        min(_SEARLO_BACKOFF_CAP_SECONDS, _SEARLO_BACKOFF_BASE_SECONDS * (2**attempt) * _SEARLO_BACKOFF_MAX_JITTER)
        for attempt in range(attempts - 1)
    )
    return attempts * _SEARLO_ATTEMPT_TIMEOUT_SECONDS + backoff


def _mark_searlo_unavailable(exc: SearchProviderUnavailable) -> None:
    # Sticky for the rest of the run: asking again would rediscover the outage one timeout at a time.
    mark_search_provider_exhausted("searlo")
    logger.error("Searlo search unavailable (%s); failing every remaining search in this run", exc)


def search_timeout_unavailable(timeout: float) -> SearchProviderUnavailable:
    """Build (and record) the failure for a search the outer tool timeout cut off."""
    exc = SearchProviderUnavailable(f"Searlo search did not answer within {timeout:.1f}s")
    _mark_searlo_unavailable(exc)
    return exc


async def _searlo_search(
    query: str,
    *,
    num_results: int,
    race_id: Optional[str],
    run_budget: RunBudget | None,
    images: bool = False,
    max_attempts: int = _SEARLO_MAX_ATTEMPTS,
) -> List[Dict[str, Any]]:
    """Search via Searlo, the only search provider.

    Transient server errors and network failures are retried with backoff.
    A non-retryable failure (a rejected key, an exhausted quota, an
    unparseable payload) or exhausted retries raise SearchProviderUnavailable.
    """
    api_key = os.environ.get("SEARLO_API_KEY", "")
    if not api_key:
        raise SearchProviderUnavailable("SEARLO_API_KEY is not configured; no search provider available")

    operation = "Searlo image search" if images else "Searlo search"
    if run_budget:
        run_budget.require_call_time(2.0, operation=operation)
    # Counted once per logical search, not per attempt, so a transient blip does not shrink the research budget.
    if not reserve_search_call("searlo"):
        return [{"error": "Run search budget reached; finish from cached evidence."}]

    endpoint = "images" if images else "web"
    last_exc: httpx.HTTPError | None = None
    resp = None
    for attempt in range(max(1, max_attempts)):
        timeout = (
            run_budget.bounded_timeout(_SEARLO_ATTEMPT_TIMEOUT_SECONDS, minimum_seconds=2.0, operation=operation)
            if run_budget
            else _SEARLO_ATTEMPT_TIMEOUT_SECONDS
        )
        guard = active_spend_guard()
        if guard is not None:
            await guard.charge_search()
        try:
            resp = await _get_search_client().get(
                f"https://api.searlo.tech/api/v1/search/{endpoint}",
                headers={"x-api-key": api_key},
                params={"q": query, "limit": min(max(num_results, 1), 10), "gl": "us", "hl": "en"},
                timeout=timeout,
            )
            resp.raise_for_status()
            break
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            status = exc.response.status_code if exc.response is not None else 0
            if status not in _TRANSIENT_SEARCH_STATUSES:
                raise SearchProviderUnavailable(f"Searlo search unavailable (HTTP {status or 'unknown'})") from exc
            if attempt >= max_attempts - 1:
                raise SearchProviderUnavailable(
                    f"Searlo search unavailable (HTTP {status}) after {max_attempts} attempts"
                ) from exc
            logger.warning(
                "Searlo returned HTTP %s for query %r; retrying (attempt %s/%s)",
                status,
                query[:160],
                attempt + 1,
                max_attempts,
            )
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= max_attempts - 1:
                raise SearchProviderUnavailable(f"Searlo search unavailable after {max_attempts} attempts: {exc}") from exc
            logger.warning(
                "Searlo request failed for query %r; retrying (attempt %s/%s): %s",
                query[:160],
                attempt + 1,
                max_attempts,
                exc,
            )

        wait = _searlo_backoff_seconds(attempt)
        if run_budget:
            wait = run_budget.bounded_sleep(wait, operation="Searlo retry")
        await asyncio.sleep(wait)

    if resp is None:  # pragma: no cover - the loop always breaks or raises
        raise SearchProviderUnavailable(f"Searlo search unavailable: {last_exc or 'retry limit reached'}")

    data = resp.json()
    # Searlo serves ``organic``/``images`` but documents ``items``; accept both.
    result_key = "images" if images else "organic"
    items = data.get(result_key)
    if items is None:
        items = data.get("items", [])
    if not isinstance(items, list):
        raise SearchProviderUnavailable(f"{operation} returned an invalid result payload")
    if images:
        results = []
        for item in items:
            image = item.get("image") if isinstance(item.get("image"), dict) else {}
            results.append(
                {
                    "title": item.get("title", ""),
                    "imageUrl": item.get("imageUrl") or image.get("src") or item.get("link", ""),
                    "url": image.get("contextLink") or item.get("sourceUrl") or item.get("link", ""),
                }
            )
    else:
        # Searlo sometimes returns Google's own redirect, which expires and cannot be cited.
        results = [
            {"title": item.get("title", ""), "snippet": item.get("snippet", ""), "url": item.get("link", "")}
            for item in items
            if not str(item.get("link", "")).startswith("https://www.google.com/goto?")
        ]

    cache = _get_search_cache()
    if cache:
        provider = "searlo-images" if images else "searlo"
        cache.set(_cache_query(query, images), results, race_id=race_id, provider=provider)
    logger.info("Completed %s with Searlo", operation.lower())
    return results


def _cache_query(query: str, images: bool) -> str:
    """The cache keys on query and race only, so image searches need a prefix to stay apart from web searches."""
    return f"images:{query}" if images else query


async def _cached_searlo_search(
    query: str,
    *,
    num_results: int,
    race_id: Optional[str],
    run_budget: RunBudget | None,
    images: bool,
) -> List[Dict[str, Any]]:
    results = await _uncollected_searlo_search(
        query, num_results=num_results, race_id=race_id, run_budget=run_budget, images=images
    )
    _collect_read_text("\n".join(f"{item.get('title', '')} {item.get('snippet', '')}" for item in results))
    return results


async def _uncollected_searlo_search(
    query: str,
    *,
    num_results: int,
    race_id: Optional[str],
    run_budget: RunBudget | None,
    images: bool,
) -> List[Dict[str, Any]]:
    label = "image search" if images else "search"
    normalized_query = re.sub(r"\s+", " ", query or "").strip()
    if not normalized_query:
        logger.warning("Empty %s query — skipping", label)
        return []
    if search_provider_exhausted("searlo"):
        raise SearchProviderUnavailable("Searlo search was marked unavailable earlier in this run")
    if len(normalized_query) > _SEARCH_MAX_QUERY_CHARS:
        logger.warning(
            "Truncating oversized %s query from %s to %s chars: %s",
            label,
            len(normalized_query),
            _SEARCH_MAX_QUERY_CHARS,
            normalized_query[:120],
        )
        normalized_query = (
            normalized_query[:_SEARCH_MAX_QUERY_CHARS].rsplit(" ", 1)[0] or normalized_query[:_SEARCH_MAX_QUERY_CHARS]
        )

    cache = None if _fresh_reads_only.get() else _get_search_cache()
    if cache:
        cached = cache.get(_cache_query(normalized_query, images), race_id)
        if cached:
            logger.debug("Search cache HIT (%s): %s", label, normalized_query[:60])
            return cached["results"]

    try:
        return await _searlo_search(
            normalized_query,
            num_results=num_results,
            race_id=race_id,
            run_budget=run_budget,
            images=images,
        )
    except SearchProviderUnavailable as exc:
        _mark_searlo_unavailable(exc)
        raise


async def _serper_search(
    query: str,
    *,
    num_results: int = 8,
    race_id: Optional[str] = None,
    run_budget: RunBudget | None = None,
) -> List[Dict[str, Any]]:
    """Execute a web search via Searlo, with caching. Serper is no longer used; the name is legacy."""
    return await _cached_searlo_search(query, num_results=num_results, race_id=race_id, run_budget=run_budget, images=False)


async def _serper_image_search(
    query: str,
    num_results: int = 10,
    race_id: Optional[str] = None,
    run_budget: RunBudget | None = None,
) -> List[Dict[str, Any]]:
    """Execute an image search via Searlo, with caching."""
    return await _cached_searlo_search(query, num_results=num_results, race_id=race_id, run_budget=run_budget, images=True)


def _same_host_links(urls: Iterable[str], base_url: str) -> List[str]:
    """Resolve *urls* against *base_url*, keeping each http(s) page on the same host once."""
    base_host = urlparse(base_url).netloc.lower()
    links: List[str] = []
    for url in urls:
        try:
            absolute = urljoin(base_url, url.strip())
            parsed = urlparse(absolute)
        except ValueError:
            continue
        if parsed.scheme in ("http", "https") and parsed.netloc.lower() == base_host:
            links.append(absolute.split("#")[0].rstrip("/"))
    return list(dict.fromkeys(links))


def _extract_links_from_html(html: str, base_url: str) -> List[str]:
    """Return the page's links to the same host, as absolute URLs."""
    hrefs = re.findall(r'<a\s+(?:[^>]*?\s+)?href=["\'](.*?)["\']', html, re.IGNORECASE)
    return _same_host_links((href for href in hrefs if href.strip() and not href.strip().startswith("#")), base_url)


async def get_homepage_policy_links(homepage_url: str) -> List[str]:
    """Return the issue and platform pages a campaign homepage links to."""
    try:
        await _validate_url_async(homepage_url)
    except UnresolvableHostError:
        pass  # As in _fetch_page_text: the proxy may still work.
    except ValueError as exc:
        logger.warning("Blocked homepage links fetch of disallowed URL %s: %s", homepage_url, exc)
        return []

    client = _get_fetch_client()
    try:
        links = _extract_links_from_html((await _get_page(client, homepage_url, _BROWSER_HTML_HEADERS)).text, homepage_url)
    except Exception:
        try:
            markdown = await _fetch_via_proxy(client, homepage_url)
        except Exception as exc:
            logger.debug("Homepage links proxy recovery failed: %s", exc)
            return []
        links = _same_host_links(re.findall(r"\[.*?\]\((https?://[^\s\)]+)\)", markdown), homepage_url)
    return [url for url in links if _is_likely_policy_url(url)]
