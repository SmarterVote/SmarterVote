"""Certified results from the Tally ENR sites several secretaries of state use.

The public page offers every election as one "full data" file. Elections since
2026 use another layout without candidate names, which this does not read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from officials_discovery.fetch import parse_json
from officials_discovery.model import SourceProblem
from officials_discovery.text import clean_name, words

FILE = "https://results.tally-enr.com/results/{client}/{election}/FullDataFile.json"
PAGE = "https://{client}.tally-enr.com/#election={election}"

#: Candidate names are cut at this length, so a longer one may end mid-word.
NAME_LIMIT = 36
_PREFIX = {"REP": "Republican", "DEM": "Democratic", "LIB": "Libertarian", "GRN": "Green", "IND": "Independent", "NOP": None}
_TITLES = re.compile(
    r"^(?:former |retired )?(?:state (?:representative|senator|treasurer)|lieutenant governor|governor|attorney general|"
    r"secretary of state|auditor of state|treasurer of state|commissioner of state lands|land commissioner|"
    r"justice of (?:the )?peace|jp|(?:deputy )?prosecuting attorney|prosecutor|(?:county |circuit |district )?(?:judge|clerk)|"
    r"council ?(?:member|man|woman|person)|alderman|alderwoman|city (?:director|clerk|attorney|treasurer)|vice mayor|mayor|"
    r"(?:clerk|recorder)/treasurer|recorder|treasurer|assessor|collector|coroner|(?:chief )?(?:deputy )?sheriff|"
    r"representative|senator|constable|trustee|rep|sen|dr|rev)\b[.,]?\s+",
    re.I,
)


@dataclass(frozen=True)
class Candidate:
    name: str
    party: Optional[str]
    votes: int
    #: True when the site cut the name short.
    cut: bool = False


@dataclass(frozen=True)
class Contest:
    title: str
    #: County name in capitals -> candidates there. One title can cover separate contests in several counties.
    counties: Dict[str, Tuple[Candidate, ...]]


def candidate(raw: str, party: str, votes: int) -> Candidate:
    name = re.sub(r"\s+", " ", raw).strip()
    cut = len(name) >= NAME_LIMIT
    label = {"Republican Party": "Republican", "Democratic Party": "Democratic"}.get(party)
    match = re.match(r"([A-Z]{3}) (?=\S)", name)
    if match and match[1] in _PREFIX:
        label = label or _PREFIX[match[1]]
        name = name[4:]
    # The site drops the opening quote of a nickname: Paul Blue" Keller"
    name = re.sub(r'(\S+)" (.+?)"$', r'"\1" \2', name)
    name = re.sub(r"(?i),?\s*\(?\b(?:incumbent|I)\)?$", "", name) if re.search(r"(?i)incumbent$|\(I\)$", name) else name
    while _TITLES.match(name):
        name = _TITLES.sub("", name, count=1)
    return Candidate(clean_name(name) if name else "", label, votes, cut)


def parse(text: str) -> List[Contest]:
    data: Any = parse_json(text, "Tally ENR results")
    if not isinstance(data, dict) or "ContestData" not in data:
        raise SourceProblem("Tally ENR: unexpected file layout")
    contests = []
    for item in data["ContestData"]:
        votes: Dict[str, Dict[Tuple[str, str], int]] = {}
        for location in item["Counties"]:
            here = votes.setdefault(location["CountyName"].strip().upper(), {})
            for person in location["Candidates"]:
                key = (person["Name"], person["PartyName"])
                here[key] = here.get(key, 0) + person["TotalVotes"]
        contests.append(
            Contest(
                re.sub(r"\s+", " ", item["ContestName"]).strip(),
                {county: tuple(candidate(*key, n) for key, n in people.items()) for county, people in votes.items()},
            )
        )
    return contests


def winner(people: Tuple[Candidate, ...]) -> Optional[Candidate]:
    """Who won outright. None when Arkansas-style runoff rules could have changed the result."""
    ranked = sorted(people, key=lambda person: -person.votes)
    total = sum(person.votes for person in ranked)
    if not total or not words(ranked[0].name):
        return None
    return ranked[0] if ranked[0].votes * 2 > total else None
