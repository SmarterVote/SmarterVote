"""Merge what the sources said into one file that meets ``shared.state_officials``."""

from __future__ import annotations

import asyncio
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from officials_discovery.model import Context, Entry, Place, Report, Roster, SeatKey, Source, SourceProblem, State
from officials_discovery.text import candidate_slug, same_person, split_name, words
from shared.state_officials import GovernmentLevel, StateOfficeKind, StateOfficialsFile

#: Refuse to write when an office loses more than this share of its people.
MAX_DROP = 0.10
_LEVELS = [level.value for level in GovernmentLevel]
_OFFICES = [office.value for office in StateOfficeKind]
#: What a second source may add to a person. The roster's own value always wins.
_FILLABLE = (
    "seat",
    "party",
    "elected",
    "term_start",
    "term_end",
    "in_office_since",
    "image_url",
    "website",
    "contact_url",
    "email",
    "phone",
    "address",
)

Record = Dict[str, Any]


def local_today() -> str:
    """The date in the United States, where these offices are."""
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date().isoformat()


async def read_sources(state: State, context: Context) -> Tuple[Dict[str, Roster], Dict[str, str]]:
    """Every source's roster, and what went wrong with the others."""

    async def read(source: Source) -> Any:
        try:
            return await source.load(context)
        except SourceProblem as exc:
            return exc

    results = await asyncio.gather(*(read(source) for source in state.sources))
    rosters, dead = {}, {}
    for source, result in zip(state.sources, results):
        if isinstance(result, Roster):
            rosters[source.id] = result
        else:
            dead[source.id] = str(result)
            context.report.problems.append(f"{source.title}: {result}")
    return rosters, dead


def _apply_resolutions(state: State, rosters: Mapping[str, Roster], report: Report) -> None:
    for item in state.resolutions:
        key = (item.place, item.office)
        for source in state.sources:
            roster = rosters.get(source.id)
            if roster is None or source.historical:
                continue
            kept: List[Entry] = []
            for entry in roster.entries:
                if (entry.place, entry.office) != key or not same_person(entry.name, item.outdated):
                    kept.append(entry)
                    continue
                report.used.add(item)
                if item.holder is None:
                    roster.vacant(key)
                    roster.remarks[key] = f"Vacant: {item.outdated} left office."
                elif source.role == "roster":
                    kept.append(
                        entry.but(name=item.holder, elected=item.elected, party=None, image_url=None, source=item.source)
                    )
            roster.entries = kept
        if item not in report.used:
            report.notes.append(f"No longer needed: the resolution for {item.outdated}, {item.place} {item.office.value}")


def _seats_differ(left: Optional[str], right: Optional[str]) -> bool:
    return bool(left and right) and set(re.findall(r"\d+", left or "")) != set(re.findall(r"\d+", right or ""))


def _record(state: State, entry: Entry) -> Record:
    office = state.offices[entry.office]
    first, last = split_name(entry.name)
    return {
        "slug": "",
        "name": entry.name,
        "first_name": first,
        "last_name": last,
        "aliases": [],
        "level": office.level.value,
        "branch": office.branch.value,
        "office": entry.office.value,
        "title": entry.title or office.title,
        "seat": entry.seat,
        "jurisdiction_id": entry.place,
        "party": entry.party,
        "nonpartisan": office.nonpartisan,
        "in_office_since": entry.in_office_since,
        "term_start": entry.term_start,
        "term_end": entry.term_end,
        "term_end_basis": "source" if entry.term_end else None,
        "elected": entry.elected,
        "image_url": entry.image_url,
        "website": entry.website,
        "contact_url": entry.contact_url,
        "email": entry.email,
        "phone": entry.phone,
        "address": entry.address,
        "confidence": "single_source",
        "links": [entry.link] if entry.link else [],
        "sources": [entry.source],
    }


def _confirm(record: Record, entry: Entry, source: Source, report: Report) -> None:
    """Merge a second listing of the same person into the record."""
    where = f"{record['jurisdiction_id']} {record['office']}"
    if record["party"] and entry.party and record["party"] != entry.party:
        report.disagreements.append(
            f"{where}: {record['name']} is {record['party']} in the first source, {entry.party} in {source.title}; first kept"
        )
    for name in _FILLABLE:
        if record[name] is None:
            record[name] = getattr(entry, name)
    if record["term_end"] and not record["term_end_basis"]:
        record["term_end_basis"] = "source"
    if entry.source not in record["sources"]:
        record["sources"].append(entry.source)
    if entry.link and entry.link not in record["links"]:
        record["links"].append(entry.link)
    # An old election's candidate list does not say who sits now, but its winner does.
    if not source.historical or entry.elected:
        record["confidence"] = "confirmed"
    if not source.historical:
        record["aliases"] = [*record["aliases"], entry.name, *entry.aliases]
        if words(entry.name)[-1] != words(record["name"])[-1]:
            report.notes.append(f"{where}: {record['name']} is {entry.name} in {source.title}")


def merge(
    state: State, rosters: Mapping[str, Roster], report: Report
) -> Tuple[List[Record], Dict[SeatKey, Dict[str, Any]], Set[SeatKey]]:
    """People in office, a coverage row per place and office, and the seats some roster settled."""
    _apply_resolutions(state, rosters, report)
    by_id = {source.id: source for source in state.sources}
    owner: Dict[SeatKey, str] = {}
    people: Dict[SeatKey, List[Entry]] = defaultdict(list)
    for source in state.sources:
        if source.role != "roster" or source.id not in rosters:
            continue
        roster = rosters[source.id]
        named = {(entry.place, entry.office) for entry in roster.entries}
        for key in named | set(roster.vacancies):
            owner.setdefault(key, source.id)
        for entry in roster.entries:
            if owner[entry.place, entry.office] == source.id:
                people[entry.place, entry.office].append(entry)

    listings: Dict[SeatKey, List[Tuple[Source, Entry]]] = defaultdict(list)
    for source in state.sources:
        for entry in rosters[source.id].entries if source.id in rosters else []:
            if owner.get((entry.place, entry.office)) not in (None, source.id):
                listings[entry.place, entry.office].append((source, entry))

    records: List[Record] = []
    for key, entries in people.items():
        matched: Dict[str, Set[int]] = defaultdict(set)
        for entry in entries:
            record = _record(state, entry)
            record["aliases"] = list(entry.aliases)
            if by_id[owner[key]].official:
                record["confidence"] = "confirmed"
            seen_in: Set[str] = set()
            for index, (source, other) in enumerate(listings[key]):
                if not same_person(entry.name, other.name) or _seats_differ(record["seat"], other.seat):
                    continue
                if source.historical and other.elected and other.source["title"] in seen_in:
                    continue
                seen_in.add(other.source["title"])
                matched[source.id].add(index)
                _confirm(record, other, source, report)
            _finish(state, entry.office, record)
            records.append(record)
        _note_strangers(key, entries, listings[key], matched, report)

    coverage: Dict[SeatKey, Dict[str, Any]] = {}
    keys = set(owner)
    for source in state.sources:
        if source.role == "roster" and source.id in rosters:
            keys |= set(rosters[source.id].expected) | set(rosters[source.id].remarks)
    for key in keys:
        coverage[key] = _coverage(state, key, owner.get(key), rosters, len(people.get(key, [])), report)
    for gap in state.gaps:
        coverage.setdefault((gap.place, gap.office), _row(gap.place, gap.office, None, 0, 0, gap.status, gap.note))
    return records, coverage, set(owner)


def _finish(state: State, office: StateOfficeKind, record: Record) -> None:
    rule = state.offices[office]
    if record["term_end"] is None and rule.law_term_end and rule.law:
        record["term_end"], record["term_end_basis"] = rule.law_term_end, "law"
        record["sources"].append(rule.law)
    aliases = {alias for alias in record["aliases"] if alias and alias != record["name"]}
    record["aliases"] = sorted(aliases)


def _note_strangers(
    key: SeatKey,
    entries: Sequence[Entry],
    others: Sequence[Tuple[Source, Entry]],
    matched: Mapping[str, Set[int]],
    report: Report,
) -> None:
    """Report people another current directory lists here and the roster does not."""
    for index, (source, other) in enumerate(others):
        if source.historical or index in matched[source.id]:
            continue
        listed = ", ".join(entry.name for entry in entries[:9])
        report.disagreements.append(
            f"{key[0]} {key[1].value}: {source.title} lists {other.name}{f' ({other.seat})' if other.seat else ''}; "
            f"kept the first source: {listed}"
        )


def _row(
    place: str, office: StateOfficeKind, expected: Optional[int], found: int, vacant: int, status: str, note: Optional[str]
) -> Dict[str, Any]:
    return {
        "jurisdiction_id": place,
        "office": office.value,
        "expected": expected,
        "found": found,
        "vacant": vacant,
        "status": status,
        "note": note,
    }


def _coverage(
    state: State, key: SeatKey, owner: Optional[str], rosters: Mapping[str, Roster], found: int, report: Report
) -> Dict[str, Any]:
    lists = [rosters[s.id] for s in state.sources if s.role == "roster" and s.id in rosters]
    if owner:
        lists = [rosters[owner]] + [roster for roster in lists if roster is not rosters[owner]]
    expected = next((roster.expected[key] for roster in lists if key in roster.expected), None)
    note = next((roster.remarks[key] for roster in lists[: 1 if owner else None] if key in roster.remarks), None)
    vacant = rosters[owner].vacancies.get(key, 0) if owner else 0
    if expected is not None and found + vacant > expected:
        report.disagreements.append(
            f"{key[0]} {key[1].value}: {found} found and {vacant} vacant, but {expected} seats expected"
        )
        note = f"The source lists {found} people; {expected} seats were expected. Not settled."
        expected = None
    if expected is not None and found + vacant == expected:
        return _row(*key, expected, found, vacant, "complete", note)
    if expected is not None and not note:
        note = f"The source names {found} of {expected}."
    return _row(*key, expected, found, vacant, "partial" if found or vacant else "not_found", note)


# --------------------------------------------------------------------------
# What an earlier run knew
# --------------------------------------------------------------------------


def _carry_over(
    state: State,
    dead: Mapping[str, str],
    old: Optional[Dict[str, Any]],
    records: List[Record],
    coverage: Dict[SeatKey, Dict[str, Any]],
    settled: Set[SeatKey],
    today: str,
    report: Report,
) -> None:
    """Keep the committed people and details of sources that could not be read."""
    if not old or not dead:
        return
    lost = {office for source in state.sources if source.id in dead and source.role == "roster" for office in source.offices}
    refreshed = set(settled)
    for row in old["coverage"]:
        key = (row["jurisdiction_id"], StateOfficeKind(row["office"]))
        if key[1] not in lost or key in refreshed:
            continue
        people = [
            dict(person)
            for person in old["officials"]
            if (person["jurisdiction_id"], person["office"]) == (row["jurisdiction_id"], row["office"])
        ]
        current = [person for person in people if not person["term_end"] or person["term_end"] >= today]
        for person in people:
            if person not in current:
                report.problems.append(f"{person['slug']}: term ended {person['term_end']} and its source is down; left out")
        records += current
        kept = {
            **row,
            "found": len(current),
            "note": "Not refreshed: the source could not be read, so this is the last known list.",
        }
        kept["status"] = "partial" if len(current) or kept["vacant"] else "not_found"
        coverage[key] = kept

    checks = {office for source in state.sources if source.id in dead and source.role == "check" for office in source.offices}
    before = {(p["jurisdiction_id"], p["office"], p["name"]): p for p in old["officials"]}
    for record in records:
        known = before.get((record["jurisdiction_id"], record["office"], record["name"]))
        if known is None or known is record or StateOfficeKind(record["office"]) not in checks:
            continue
        for name in _FILLABLE:
            if record[name] is None and name != "term_end":
                record[name] = known[name]
        record["confidence"] = "confirmed" if known["confidence"] == "confirmed" else record["confidence"]
        for name in ("sources", "links"):
            record[name] += [item for item in known[name] if item not in record[name]]
        record["aliases"] = sorted({*record["aliases"], *known["aliases"]} - {record["name"]})


def drops(old: Optional[Dict[str, Any]], records: Iterable[Record]) -> List[str]:
    """Offices that lost more than ``MAX_DROP`` of their people."""
    if not old:
        return []
    before = Counter(person["office"] for person in old["officials"])
    after = Counter(record["office"] for record in records)
    return [
        f"{office}: {count} people before, {after[office]} now"
        for office, count in before.items()
        if after[office] < count * (1 - MAX_DROP)
    ]


# --------------------------------------------------------------------------
# Order and slugs
# --------------------------------------------------------------------------


def _numbers(seat: Optional[str]) -> Tuple[Any, ...]:
    parts = re.split(r"(\d+)", seat or "")
    return tuple((1, int(part), "") if part.isdigit() else (0, 0, part) for part in parts if part)


def _place_order(place: str) -> Tuple[Any, ...]:
    return tuple((1, int(part), "") if part.isdigit() else (0, 0, part) for part in re.split(r"(\d+)", place) if part)


def _order(record: Record) -> Tuple[Any, ...]:
    return (
        _LEVELS.index(record["level"]),
        _place_order(record["jurisdiction_id"]),
        _OFFICES.index(record["office"]),
        _numbers(record["seat"]),
        record["last_name"],
        record["name"],
    )


def assign_slugs(records: Sequence[Record], state: str, taken: Set[str], old: Optional[Dict[str, Any]] = None) -> None:
    """``<name>-<place>-ar``, or ``<name>-ar`` for statewide and district offices.

    Everyone who shares a slug gets the office added, then the seat, so the
    result does not depend on order. A slug already published for the same person
    in the same office stays, so a page does not move when a namesake appears.
    """
    published: Dict[Tuple[str, str, str], str] = {}
    for person in old["officials"] if old else []:
        published[person["jurisdiction_id"], person["office"], person["name"]] = person["slug"]

    def options(record: Record) -> List[str]:
        place = record["jurisdiction_id"].partition("/")[2]
        local = place if record["level"] in ("county", "municipal", "school") else ""
        stem = "-".join(filter(None, (candidate_slug(record["name"]), local)))
        office = record["office"].replace("_", "-")
        seat = candidate_slug(record["seat"]) if record["seat"] else ""
        return [
            f"{stem}-{state}",
            f"{stem}-{office}-{state}",
            f"{stem}-{office}-{'-'.join(filter(None, (seat, '' if local else place)))}".rstrip("-") + f"-{state}",
        ]

    choices = {id(record): options(record) for record in records}
    level = {id(record): 0 for record in records}
    for record in records:
        kept = published.get((record["jurisdiction_id"], record["office"], record["name"]))
        if kept in choices[id(record)]:
            level[id(record)] = choices[id(record)].index(kept)
    for _ in range(3):
        counts = Counter(choices[key][step] for key, step in level.items())
        for record in records:
            step = level[id(record)]
            slug = choices[id(record)][step]
            fixed = published.get((record["jurisdiction_id"], record["office"], record["name"])) == slug
            if (counts[slug] > 1 and not fixed or slug in taken) and step < 2:
                level[id(record)] = step + 1
    for record in records:
        record["slug"] = choices[id(record)][level[id(record)]]


def _places(
    state: State, rosters: Mapping[str, Roster], old: Optional[Dict[str, Any]], needed: Set[str]
) -> List[Dict[str, Any]]:
    code = state.code.lower()
    found: Dict[str, Place] = {code: Place(code, state.name, "state", f"ocd-division/country:us/state:{code}")}
    for source in state.sources:
        for place in rosters[source.id].places if source.id in rosters else []:
            have = found.get(place.id)
            if have is None or (place.county_ids and not have.county_ids):
                found[place.id] = place
    places = {
        place.id: {
            "id": place.id,
            "slug": place.id.split("/")[-1],
            "name": place.name,
            "kind": place.kind,
            "ocd_id": place.ocd_id,
            "county_ids": sorted(place.county_ids),
            "population": place.population,
            "website": place.website,
        }
        for place in found.values()
    }
    for place in old["jurisdictions"] if old else []:
        if place["id"] in needed:
            places.setdefault(place["id"], place)
            for county in place["county_ids"]:
                places.setdefault(county, next(p for p in old["jurisdictions"] if p["id"] == county))
    return sorted(places.values(), key=lambda place: (place["kind"] != "state", place["kind"], _place_order(place["id"])))


async def discover(
    state: State, context: Context, old: Optional[Dict[str, Any]], taken: Set[str]
) -> Tuple[StateOfficialsFile, Dict[str, str], List[str]]:
    """The new file, the sources that failed, and offices that shrank too much."""
    rosters, dead = await read_sources(state, context)
    records, coverage, settled = merge(state, rosters, context.report)
    _carry_over(state, dead, old, records, coverage, settled, context.today, context.report)
    records.sort(key=_order)
    assign_slugs(records, state.code.lower(), taken, old)
    rows = sorted(coverage.values(), key=lambda row: (_place_order(row["jurisdiction_id"]), _OFFICES.index(row["office"])))
    data = StateOfficialsFile.model_validate(
        {
            "schema_version": "state_officials.v1",
            "state": state.code,
            "as_of": context.today,
            "jurisdictions": _places(state, rosters, old, {row["jurisdiction_id"] for row in rows}),
            "officials": records,
            "coverage": rows,
        }
    )
    return data, dead, drops(old, records)
