"""Which Arkansas seats were on which ballot, for working out when each is next elected.

    python -m officials_discovery.states.ar.ballots

Reads the same certified results as ``elections`` and writes
``web/src/lib/officials/ballots/ar.json``. Unopposed council candidates are
missing from the results, so only mayors, clerks and state senators are taken.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, Mapping, Sequence, Set

import httpx

from officials_discovery.__main__ import DATA, target
from officials_discovery.adapters import tally
from officials_discovery.fetch import USER_AGENT, Fetcher
from officials_discovery.output import prettier_json
from officials_discovery.states.ar.elections import _CITY_OFFICES, CLIENT, _town
from shared.state_officials import StateOfficeKind as K

YEARS = {2022: "1844", 2024: "1846"}
#: Only these larger cities elect mayors in presidential years (Ark. Code 14-43-303). In a smaller
#: place a 2024 contest may have filled a vacancy, which says nothing about the regular year.
LARGE = 50_000


def ballot_years(contests: Mapping[int, Sequence[tally.Contest]], places: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """``places``: jurisdictions of the state file."""
    by_id = {place["id"]: place for place in places}
    towns: Dict[str, Dict[str, str]] = defaultdict(dict)
    for place in by_id.values():
        if place["kind"] == "municipality":
            for county in place["county_ids"]:
                name = re.sub(r" County$", "", by_id[county]["name"]).upper().replace(".", "")
                towns[name][place["name"].upper()] = place["id"]
    seen: Dict[K, Dict[str, Set[int]]] = {K.MAYOR: defaultdict(set), K.CITY_CLERK: defaultdict(set)}
    senate: Set[int] = set()
    for year, items in contests.items():
        for contest in items:
            district = re.fullmatch(r"State Senate District 0*(\d+)", contest.title)
            if district and year == 2024:
                senate.add(int(district[1]))
            town = _town(contest.title, contest, towns)
            office = next((kind for pattern, kind in _CITY_OFFICES if re.search(pattern, contest.title, re.I)), None)
            if town and office in seen:
                seen[office][town].add(year)

    def regular(office: K) -> Dict[str, int]:
        return {
            town: next(iter(years))
            for town, years in sorted(seen[office].items())
            if len(years) == 1 and (years == {2022} or (by_id[town]["population"] or 0) >= LARGE)
        }

    return {"mayor": regular(K.MAYOR), "city_clerk": regular(K.CITY_CLERK), "state_senate_2024": sorted(senate)}


async def main() -> None:
    places = json.loads(target("ar").read_text(encoding="utf-8"))["jurisdictions"]
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(60)) as client:
        fetch = Fetcher(client)
        contests = {
            year: tally.parse(await fetch.get(tally.FILE.format(client=CLIENT, election=election)))
            for year, election in YEARS.items()
        }
    path = DATA / "ballots" / "ar.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(prettier_json(ballot_years(contests, places), path), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
