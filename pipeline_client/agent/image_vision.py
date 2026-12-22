"""Look at a candidate photo before storing it, for what no URL can tell (``jumbotron.png`` was a bridge).

The model is asked only what it can see, never "is this the right person": identity stays the
URL rules' job in ``images``. Overlaid text is reported but does not reject, because a model
cannot tell composited branding from a campaign backdrop or a printed t-shirt.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import os
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from .cost import accumulate, enforce_total_token_hard_limit
from .spend_guard import SpendCapExceeded, active_spend_guard
from .web_tools import ResponseTooLarge, _get_validated

logger = logging.getLogger("pipeline")

MAX_IMAGE_BYTES = 8 * 1024 * 1024

_PROMPT = """You are checking whether an image can serve as the official headshot for a
political candidate on a voter information site.

Report only what you can see. Do not guess who the person is.

Answer with JSON and nothing else:
{
  "faces": <int>,
  "is_photograph": <bool>,
  "obscured_face": <bool>,
  "subject_is_child": <bool>,
  "is_booking_photo": <bool>,
  "era": "contemporary" | "archival",
  "uniform_or_costume": <string|null>,
  "overlaid_text": <bool>,
  "reason": "<12 words max>"
}

"era" is "archival" when styling, grain or dress place the photograph before
about 1990. "uniform_or_costume" names sports kit, military dress, religious
vestments or similar, else null. "obscured_face" covers a helmet, a mask, or a
subject too distant or turned away to identify. Sunglasses alone do not make a
face obscured. "is_booking_photo" is true for a police booking or mugshot-style
photo: a height-chart or lineup wall, a booking placard or number board, or jail
booking framing."""


@dataclass(frozen=True)
class PhotoVerdict:
    """What the model saw, and whether that disqualifies the image."""

    usable: bool
    reason: str
    faces: Optional[int] = None
    era: Optional[str] = None
    overlaid_text: bool = False

    @property
    def has_branding(self) -> bool:
        return self.overlaid_text


def _sports_kit(costume: Any) -> bool:
    """True for competition kit, not for a candidate in a running shirt."""
    text = str(costume or "").lower()
    return any(word in text for word in ("jersey", "sports uniform", "team uniform", "sports kit"))


def _only_sunglasses(observations: dict[str, Any]) -> bool:
    """True when the sole obstruction is sunglasses, which are common in self-submitted portraits."""
    reason = str(observations.get("reason") or "").lower()
    if (observations.get("faces") or 0) < 1 or "sunglass" not in reason:
        return False
    other_obstructions = (
        "helmet",
        "mask",
        "face shield",
        "turned away",
        "too distant",
        "face hidden",
        "face covered",
        "face blocked",
        "unidentifiable",
    )
    return not any(obstruction in reason for obstruction in other_obstructions)


def verdict_from_observations(observations: dict[str, Any]) -> PhotoVerdict:
    """Turn what the model saw into a keep-or-discard decision."""
    faces = observations.get("faces")
    faces = faces if isinstance(faces, int) else None
    era = observations.get("era") if isinstance(observations.get("era"), str) else None
    overlaid = bool(observations.get("overlaid_text"))
    said = str(observations.get("reason") or "").strip()

    def no(reason: str) -> PhotoVerdict:
        return PhotoVerdict(False, reason, faces, era, overlaid)

    if observations.get("is_photograph") is False:
        return no("not a photograph")
    if faces == 0:
        return no("no face in the image")
    if faces is not None and faces >= 2:
        return no(f"{faces} people in the image")
    if observations.get("obscured_face") and not _only_sunglasses(observations):
        return no("face is obscured")
    if observations.get("is_booking_photo") is True:
        # Prejudicial even when it shows the right person.
        return no("booking/mugshot-style photo")
    if observations.get("subject_is_child"):
        # Can be wrong (Vermont sets no minimum age for governor), but a blank photo is
        # recoverable and publishing an unrelated child's face is not.
        return no("subject appears to be a child - verify before restoring")
    if era == "archival":
        return no("photograph looks archival")
    if _sports_kit(observations.get("uniform_or_costume")):
        return no(f"subject is in {observations.get('uniform_or_costume')}")
    return PhotoVerdict(True, said or "usable headshot", faces, era, overlaid)


def _record_usage(body: dict[str, Any], model: str) -> None:
    """Include the direct multimodal request in the run's normal cost totals."""
    usage = body.get("usage")
    if not isinstance(usage, dict):
        accumulate(0, 0, model)
        return
    try:
        cost = float(usage["cost"]) if usage.get("cost") is not None else None
    except (TypeError, ValueError):
        cost = None
    accumulate(
        int(usage.get("prompt_tokens") or 0),
        int(usage.get("completion_tokens") or 0),
        model,
        cost_usd=cost,
    )


# Wikimedia answers httpx's default agent with 403, which would leave its portraits uninspected.
_FETCH_HEADERS = {"User-Agent": os.getenv("IMAGE_FETCH_USER_AGENT", "SmarterVote/1.0 (+https://smarter.vote)")}


async def _fetch_image(url: str, client: httpx.AsyncClient) -> Optional[tuple[str, bytes]]:
    try:
        resp = await _get_validated(client, url, headers=_FETCH_HEADERS, max_bytes=MAX_IMAGE_BYTES, truncate=False, timeout=30)
    except ResponseTooLarge:
        return None
    resp.raise_for_status()
    payload = resp.content
    if not payload or len(payload) > MAX_IMAGE_BYTES:
        return None
    mime = resp.headers.get("content-type", "").split(";")[0].strip()
    if not mime.startswith("image/"):
        mime = mimetypes.guess_type(url)[0] or "image/jpeg"
    return mime, payload


def parse_observations(content: str) -> Optional[dict[str, Any]]:
    """Return the first JSON object in a model reply (which may be fenced or led by prose), or None."""
    decoder = json.JSONDecoder()
    text = content or ""
    start = text.find("{")
    while start != -1:
        try:
            value, _end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict):
            return value
        start = text.find("{", start + 1)
    return None


async def inspect_candidate_photo(
    url: str,
    *,
    model: str,
    api_key: str,
    client: Optional[httpx.AsyncClient] = None,
) -> Optional[PhotoVerdict]:
    """Return what the model saw, or ``None`` ("no opinion", not a rejection) if it could not look."""
    enforce_total_token_hard_limit()
    if active_spend_guard() is not None:
        # The guard can price only text, so a dollar-capped run may not send images.
        raise SpendCapExceeded("an image request cannot be capped")
    owns_client = client is None
    client = client or httpx.AsyncClient()
    try:
        fetched = await _fetch_image(url, client)
        if fetched is None:
            return None
        mime, payload = fetched
        encoded = base64.b64encode(payload).decode()
        resp = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "HTTP-Referer": os.getenv("OPENROUTER_HTTP_REFERER", "https://smarter.vote"),
                "X-Title": os.getenv("OPENROUTER_APP_TITLE", "SmarterVote"),
            },
            json={
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": _PROMPT},
                            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
                        ],
                    }
                ],
                "max_tokens": 400,
                "temperature": 0,
            },
            timeout=90,
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("error") or not body.get("choices"):
            return None
        _record_usage(body, model)
        observations = parse_observations(str(body["choices"][0]["message"]["content"]))
        if observations is None:
            logger.info("Image inspection reply for %s held no JSON object; treating as no verdict", url[:120])
            return None
        return verdict_from_observations(observations)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, asyncio.TimeoutError):
        return None
    finally:
        if owns_client:
            await client.aclose()
