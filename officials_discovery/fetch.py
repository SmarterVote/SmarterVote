"""Polite HTTP for public pages: robots.txt, one request at a time per host, retries.

Hosts are read in parallel, but each host gets a single request at a time with a
pause between requests: its robots.txt Crawl-delay if it names one, otherwise
``MIN_INTERVAL``. A cache directory is for development only; without one every
run reads the live pages.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from officials_discovery.model import SourceProblem

USER_AGENT = "Mozilla/5.0 (compatible; public-officials-directory/1.0)"
#: The product token matched against robots.txt groups.
ROBOTS_AGENT = "public-officials-directory"
MIN_INTERVAL = 1.0
CONCURRENCY = 8
ATTEMPTS = 4
RETRY_STATUS = (429, 500, 502, 503, 504)


class Robots:
    """robots.txt as RFC 9309 reads it: groups for one agent merge and the longest match wins.

    ``urllib.robotparser`` keeps only the first ``User-agent: *`` group, which
    drops the Crawl-delay of sites whose CDN prepends a group of its own.
    """

    def __init__(self, text: str, agent: str = ROBOTS_AGENT) -> None:
        groups: List[Tuple[List[str], List[Tuple[str, str]]]] = []
        open_group = False
        for line in text.lstrip("\ufeff").splitlines():
            key, _, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if not open_group:
                    groups.append(([], []))
                groups[-1][0].append(value.lower())
                open_group = True
            elif key in ("allow", "disallow", "crawl-delay") and groups:
                groups[-1][1].append((key, value))
                open_group = False
        own = [rules for agents, rules in groups if agent.lower() in agents]
        chosen = own or [rules for agents, rules in groups if "*" in agents]
        rules = [rule for group in chosen for rule in group]
        self.rules = [(key, value) for key, value in rules if key != "crawl-delay" and value]
        delays = [float(value) for key, value in rules if key == "crawl-delay" and re.fullmatch(r"\d+(\.\d+)?", value)]
        self.crawl_delay: Optional[float] = max(delays, default=None)

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best = (-1, True)
        for key, pattern in self.rules:
            regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in pattern.rstrip("$"))
            if re.match(regex + ("$" if pattern.endswith("$") else ""), path):
                best = max(best, (len(pattern), key == "allow"))
        return best[1]


def is_challenge(response: Any) -> bool:
    """A page that asks for a browser is a refusal. It is reported, never worked around."""
    return re.search(rb"<title>\s*(?:Client Challenge|Just a moment|Access Denied)", response.content[:4000]) is not None


def is_waiting_page(response: Any) -> bool:
    """Some hosts answer 200 with a page that only says to try again in a few seconds."""
    return response.status_code == 200 and b"<title>One moment, please" in response.content[:4000]


class Fetcher:
    """``await fetcher.get(url)`` returns the page text or raises SourceProblem."""

    def __init__(self, client: Any, cache_dir: Optional[Path] = None, min_interval: float = MIN_INTERVAL) -> None:
        self.client = client
        self.cache_dir = cache_dir
        self.min_interval = min_interval
        self.gate = asyncio.Semaphore(CONCURRENCY)
        self.host_locks: Dict[str, asyncio.Lock] = {}
        self.robots: Dict[str, Robots] = {}
        self.last_request: Dict[str, float] = {}

    async def get(self, url: str) -> str:
        return await self._fetch("GET", url)

    async def post(self, url: str, data: Mapping[str, str], key: str) -> str:
        """``key`` names the request in the cache, because form tokens change every time."""
        return await self._fetch("POST", url, data, key)

    async def _fetch(self, method: str, url: str, data: Optional[Mapping[str, str]] = None, key: str = "") -> str:
        cached = None
        if self.cache_dir:
            digest = hashlib.sha256(f"{method} {url} {key}".encode()).hexdigest()[:32]
            cached = self.cache_dir / f"{urlsplit(url).hostname}-{digest}.txt"
            if cached.exists():
                return cached.read_text(encoding="utf-8")
        host = urlsplit(url).netloc
        async with self.host_locks.setdefault(host, asyncio.Lock()):
            if host not in self.robots:
                self.robots[host] = await self._read_robots(url)
            robots = self.robots[host]
            if not robots.allows(url):
                raise SourceProblem(f"robots.txt of {host} does not allow {url}")
            text = await self._request(method, url, data, max(self.min_interval, robots.crawl_delay or 0))
        if cached:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_text(text, encoding="utf-8", newline="")
        return text

    async def _read_robots(self, url: str) -> Robots:
        parts = urlsplit(url)
        response = await self._send("GET", f"{parts.scheme}://{parts.netloc}/robots.txt", None, self.min_interval)
        if response.status_code == 429 or response.status_code >= 500:
            raise SourceProblem(f"robots.txt of {parts.netloc} is unavailable (HTTP {response.status_code})")
        # Any other 4xx means there are no rules (RFC 9309, 2.3.1.3).
        return Robots(response.text if response.status_code == 200 else "")

    async def _request(self, method: str, url: str, data: Optional[Mapping[str, str]], interval: float) -> str:
        response = await self._send(method, url, data, interval)
        if response.status_code != 200:
            raise SourceProblem(f"{method} {url}: HTTP {response.status_code}")
        if is_challenge(response):
            raise SourceProblem(f"{method} {url}: the site asks programs to prove they are a browser")
        return response.content.decode("utf-8", "replace")

    async def _send(self, method: str, url: str, data: Optional[Mapping[str, str]], interval: float) -> Any:
        import httpx

        host = urlsplit(url).netloc
        for attempt in range(ATTEMPTS):
            wait = self.last_request.get(host, float("-inf")) + interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            problem: Any = None
            try:
                async with self.gate:
                    self.last_request[host] = time.monotonic()
                    response = await self.client.request(method, url, data=data)
            except httpx.HTTPError as exc:
                problem = exc
            if problem is None and response.status_code not in RETRY_STATUS and not is_waiting_page(response):
                return response
            if attempt == ATTEMPTS - 1:
                break
            pause = 0 if problem else response.headers.get("retry-after", "")
            await asyncio.sleep(min(int(pause), 120) if str(pause).isdigit() and int(pause) else 3 * 2**attempt)
        if problem is not None:
            raise SourceProblem(f"{method} {url}: {problem!r}")
        if response.status_code == 200:
            raise SourceProblem(f"{method} {url}: the site keeps answering with a waiting page")
        return response


def parse_json(text: str, what: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SourceProblem(f"{what}: not JSON") from exc
