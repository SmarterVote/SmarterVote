"""One member's motions and votes from their council's published minutes.

Search engines rarely index minutes, so research that only searches misses the
split votes that say most about a council member. ``python -m
officials_discovery.minutes`` downloads them once per place. This module reads
the clerk's fixed phrasing and hands the model the acts that name one member.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from shared.config import local_paths
from shared.name_variants import given_name_variants
from shared.official_directory import OfficialRecord, OfficialsDirectory
from shared.state_officials import StateOfficeKind

MEMBERS = (StateOfficeKind.CITY_COUNCIL, StateOfficeKind.SCHOOL_BOARD, StateOfficeKind.COUNTY_LEGISLATOR)
MAX_EXCERPTS = 14


@dataclass(frozen=True)
class Meeting:
    date: str
    url: str
    text: str


@dataclass(frozen=True)
class Act:
    """What one member did on one agenda item, in the clerk's words."""

    date: str
    url: str
    item: str
    what: str
    weight: int


def _path(place_id: str) -> Path:
    return local_paths.data_dir / "officials" / "minutes" / f"{place_id.replace('/', '-')}.json"


@lru_cache(maxsize=4)
def load_meetings(place_id: str) -> List[Meeting]:
    path = _path(place_id)
    return [Meeting(**row) for row in json.loads(path.read_text(encoding="utf-8"))] if path.exists() else []


def save_meetings(place_id: str, meetings: Sequence[Meeting]) -> Path:
    path = _path(place_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(meeting) for meeting in meetings], ensure_ascii=False), encoding="utf-8")
    load_meetings.cache_clear()
    return path


#: How clerks shorten the titles that tell two members with one surname apart.
_TITLES = {"doctor": "Dr.", "minister": "Min.", "reverend": "Rev."}
_ITEM = re.compile(r"\b(?:An [Oo]rdinance|A [Rr]esolution)\s(?:[^.]|\.(?=\d)|(?<=RFQ)\.){20,}\.")
_VOTE = re.compile(
    r"Upon roll call,? the (?P<kind>motion|resolution|ordinance) (?P<outcome>passed|failed) (?P<count>unanimously|\d+-\d+)\."
    r"(?:\s*Council Members? (?P<yes>[^.]*?(?:(?:Dr|Min|Rev)\.[^.]*?)*) voted yes\.)?"
    r"(?:\s*Council Members? (?P<no>[^.]*?(?:(?:Dr|Min|Rev)\.[^.]*?)*) voted no\.)?",
    re.I,
)


#: Decisions about one property. They fill the agenda and say little about a member.
_SINGLE_PROPERTY = re.compile(r"\brezone\b|rezoning petition|conditional use permit|planned zoning|\bvacate\b|\bannex", re.I)
_LED = (
    r"(?:sponsored|sponsoring|(?:had |s?he )?brought (?:the|this) (?:item|ordinance|resolution|proposal)|"
    r"(?:s?he|they) (?:had )?brought it forward|introduced (?:the|this) (?:item|ordinance|resolution)|moved to amend)"
)


def _full_name(record: OfficialRecord) -> str:
    given = "|".join(sorted(re.escape(form) for form in given_name_variants(record.first_name)))
    return rf"(?i:{given})(?: \w\.)? {re.escape(record.last_name)}\b"


def _title(record: OfficialRecord, meetings: Sequence[Meeting]) -> Optional[str]:
    for meeting in meetings:
        for word in re.findall(rf"(\w+) {_full_name(record)}", meeting.text):
            if word.lower() in _TITLES:
                return _TITLES[word.lower()]
    return None


def _member_acts(meeting: Meeting, name: str) -> Iterable[Act]:
    label = re.compile(rf"{name}\b")
    led = re.compile(rf"(?:^ ?|(?<=\. ))Council Member {name} [^.]*?\b{_LED}\b[^.]*\.")
    items = list(_ITEM.finditer(meeting.text))
    for item, following in zip(items, [*items[1:], None]):
        body = meeting.text[item.end() : following.start() if following else len(meeting.text)]
        found = [
            (2 if "moved to" in match[0] else 4, f'the minutes say "{match[0].strip()[:300]}"') for match in led.finditer(body)
        ]
        votes = list(_VOTE.finditer(body))
        for vote in votes:
            side = next((side for side in ("yes", "no") if vote[side] and label.search(vote[side])), None)
            if side is None:
                continue
            weight = 1
            if (side == "no") == (vote["outcome"].lower() == "passed"):  # on the losing side
                alone = not re.search(r",| and ", vote[side])
                weight = 2 if vote["kind"].lower() == "motion" else 4 if alone else 3
            found.append((weight, f"voted {side}: {_result(vote)}"))
        if not found:
            continue
        found.sort(key=lambda act: -act[0])
        what = list(dict.fromkeys(text for _, text in found))[:3]
        if votes and not any(_result(votes[-1]) in text for text in what):
            what.append(f"final vote: {_result(votes[-1])}")
        weight = found[0][0] - (2 if _SINGLE_PROPERTY.search(item[0]) else 0)
        yield Act(meeting.date, meeting.url, item[0][:300], "; ".join(what), weight)


def _result(vote: re.Match[str]) -> str:
    return f"the {vote['kind'].lower()} {vote['outcome'].lower()} {vote['count']}"


def member_acts(record: OfficialRecord) -> List[Act]:
    """Every act of this member in the downloaded minutes, most telling first."""
    if record.kind not in MEMBERS or not record.place_id:
        return []
    meetings = load_meetings(record.place_id)
    if not meetings:
        return []
    colleagues = [other for other in OfficialsDirectory.load().records.values() if other.place_id == record.place_id]
    namesakes = [other for other in colleagues if other.slug != record.slug and other.last_name == record.last_name]
    title = _title(record, meetings) if namesakes else None
    surname = re.escape(record.last_name)
    acts: List[Act] = []
    for meeting in meetings:
        if not re.search(_full_name(record), meeting.text):
            continue
        if not any(re.search(_full_name(other), meeting.text) for other in namesakes):
            name = rf"(?:\w+\. )?{surname}"
        elif title:
            name = rf"{re.escape(title)} {surname}"
        else:
            continue  # two members, one surname, and nothing in the minutes to tell them apart
        acts += _member_acts(meeting, name)
    return sorted(acts, key=lambda act: (act.weight, act.date), reverse=True)


def excerpts(acts: Sequence[Act], keywords: Sequence[str] = ()) -> str:
    """The acts as prompt lines; with keywords, only the items that mention one."""
    if keywords:
        wanted = re.compile("|".join(rf"\b{re.escape(word)}" for word in keywords), re.I)
        acts = [act for act in acts if wanted.search(act.item)]
    else:
        acts = [act for act in acts if act.weight > 1]
    return "\n".join(f"- {act.date}: {act.item} -> {act.what} [{act.url}]" for act in acts[:MAX_EXCERPTS])
