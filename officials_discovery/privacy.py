"""Which contact details may be published: a public office's, never a person's.

Directories of small places often give a home address, a mobile phone or a
personal mailbox. Anything not shown to belong to an office is dropped.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

from officials_discovery.model import Report
from officials_discovery.text import dash_phone

_GOVERNMENT_DOMAIN = re.compile(r"(?:^|\.)(?:gov|mil|state\.[a-z]{2}\.us|k12\.[a-z]{2}\.us)$")
_BUILDING = re.compile(
    r"\b(?:court\s?house|courts? (?:building|center|complex|square)|city hall|town hall|municipal (?:building|complex|center)|"
    r"justice (?:building|center|complex)|state capitol|annex|administration building|government (?:center|plaza)|"
    r"(?:county|public safety|law enforcement|detention|judicial) (?:building|center|complex))\b",
    re.I,
)
_BOX = re.compile(r"\bP\.?\s*O\.?\s*(?:Box|Drawer)\b|^\s*(?:Box|Drawer)\s+\d+", re.I)


def office_email(value: Optional[str], report: Report, bodies: Iterable[str] = ()) -> Optional[str]:
    """Keep a mailbox on a government domain or on one of the ``bodies``' own domains."""
    if not value:
        return None
    value = value.strip().lower()
    match = re.fullmatch(r"[^@\s]+@([^@\s]+\.[^@\s]+)", value)
    if match and (_GOVERNMENT_DOMAIN.search(match[1]) or match[1] in set(bodies)):
        return value
    report.withhold("email")
    return None


def office_phone(value: Optional[str], report: Report, *, is_office: bool) -> Optional[str]:
    if not value or not re.search(r"\d", value):
        return None
    if is_office:
        return dash_phone(re.sub(r"(?i)\s*(?:x|ext).*$", "", value))
    report.withhold("phone")
    return None


def names_public_building(address: str) -> bool:
    return bool(_BUILDING.search(address))


def is_box(address: str) -> bool:
    return bool(_BOX.search(address))


def office_address(value: Optional[str], report: Report, *, is_office: bool = False) -> Optional[str]:
    """Keep a street address the caller knows to be an office, or one that names a public building."""
    if not value or not value.strip():
        return None
    if (is_office or names_public_building(value)) and not is_box(value):
        return re.sub(r"\s+", " ", value).strip(" ,")
    report.withhold("address")
    return None
