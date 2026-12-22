"""Candidate photo URLs a human audit found to show the wrong person.

They are discarded from candidates and refused from every lookup, since Ballotpedia keeps
serving the same namesake. Add an entry only after looking at the image: the key is the URL as
stored, the value says who is pictured or why it is unusable.
"""

from typing import Any, Dict
from urllib.parse import unquote, urlparse

from .wikimedia_hosts import is_wikimedia_file_host

DENIED_IMAGE_URLS: Dict[str, str] = {
    "https://s3.amazonaws.com/ballotpedia-api4/files/thumbs/200/300/Michael_Lawler.png": (
        "namesake: an older man, not U.S. Rep. Mike Lawler (NY-17)"
    ),
    "https://kykernel.com/wp-content/uploads/2026/08/Quigley-Ad.png": (
        "campaign ad with a partisan slogan across it, not a headshot (Robert Quigley, KY-06)"
    ),
    "https://upload.wikimedia.org/wikipedia/commons/7/7a/Jonathan_Kreiss-Tomkins_and_Terry_Gardiner.jpg": (
        "two-person photo; the candidate cannot be identified"
    ),
    "https://s3.amazonaws.com/ballotpedia-api4/files/thumbs/200/300/Brett_Smith.jpg": (
        "bare-name Ballotpedia portrait (a man in a suit, studio backdrop) that cannot be tied to Brett Smith, "
        "the Pacific Green nominee for Oregon governor, whose own page is Brett_Smith_(Oregon)"
    ),
}


def image_key(url: str) -> str:
    """Host and path, case-folded: one key for a Wikimedia file, its thumbnails and its mirror hosts."""
    parsed = urlparse(unquote(url.strip()))
    host = parsed.netloc.lower()
    parts = [p for p in parsed.path.split("/") if p]
    if is_wikimedia_file_host(url) and len(parts) >= 5:
        # /wikipedia/commons/a/ab/File.jpg or /wikipedia/commons/thumb/a/ab/File.jpg/250px-File.jpg
        filename = parts[5] if parts[2] == "thumb" and len(parts) >= 6 else parts[4]
        return f"wikimedia/{filename}".lower()
    return f"{host}{parsed.path}".lower()


_DENIED_KEYS = frozenset(image_key(url) for url in DENIED_IMAGE_URLS)


def is_denied_image(url: Any) -> bool:
    """True when *url* is a photo a human audit rejected."""
    if not isinstance(url, str) or not url.strip():
        return False
    return image_key(url) in _DENIED_KEYS
