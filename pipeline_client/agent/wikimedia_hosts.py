"""Which hosts serve Wikimedia Commons files; separate from ``images`` to avoid a circular import."""

from typing import Any
from urllib.parse import urlparse

# Wikipedia's page-summary API also hands out thumb.wikimedia.org files.
WIKIMEDIA_FILE_HOSTS = frozenset({"upload.wikimedia.org", "thumb.wikimedia.org"})


def is_wikimedia_file_host(url: Any) -> bool:
    """True for any Wikimedia file host. ``commons.wikimedia.org`` serves file *pages*, so it is excluded."""
    if not isinstance(url, str) or not url:
        return False
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in WIKIMEDIA_FILE_HOSTS
