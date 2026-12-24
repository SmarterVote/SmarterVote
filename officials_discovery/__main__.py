"""``python -m officials_discovery ar``: find a state's sitting officials and write its data file."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

from officials_discovery.build import MAX_DROP, discover, local_today
from officials_discovery.fetch import USER_AGENT, Fetcher
from officials_discovery.model import Context, Report, SourceProblem, State
from officials_discovery.output import WEB, prettier_json
from shared.state_officials import StateOfficialsFile

DATA = WEB / "src" / "lib" / "officials"


def target(code: str) -> Path:
    return DATA / "states" / f"{code}.json"


def load_state(code: str) -> State:
    try:
        return importlib.import_module(f"officials_discovery.states.{code}").STATE
    except ModuleNotFoundError as exc:
        raise SourceProblem(f"no state module for {code!r} in officials_discovery/states") from exc


def federal_slugs() -> Set[str]:
    """Slugs of the officials in officials.json, whose pages share one address space with these."""
    data = json.loads((DATA / "officials.json").read_text(encoding="utf-8"))
    return {person["slug"] for person in data["officials"]}


def check_file(code: str, path: Optional[Path] = None) -> StateOfficialsFile:
    path = path or target(code)
    text = path.read_text(encoding="utf-8")
    data = StateOfficialsFile.model_validate(json.loads(text))
    shared = federal_slugs() & {person.slug for person in data.officials}
    if shared:
        raise SourceProblem(f"slugs also in officials.json: {', '.join(sorted(shared)[:5])}")
    if prettier_json(data.model_dump(mode="json"), path) != text:
        raise SourceProblem(f"{path.name} is not formatted as this command writes it")
    return data


def coverage_table(data: StateOfficialsFile) -> str:
    """One line per office: seats expected, found and vacant, and how many places are complete."""
    rows: Dict[str, List[Any]] = defaultdict(list)
    confirmed: Dict[str, int] = defaultdict(int)
    for row in data.coverage:
        rows[row.office.value].append(row)
    for person in data.officials:
        confirmed[person.office.value] += person.confidence == "confirmed"
    order = [office.value for office in type(data.coverage[0].office)]
    lines = [f"{'office':24}{'expected':>9}{'found':>7}{'vacant':>7}{'confirmed':>10}  places complete/partial/none"]
    for office in sorted(rows, key=order.index):
        found = rows[office]
        # "+": the seats known of, in an office where some places' number of seats is not published.
        unknown = any(row.expected is None for row in found)
        expected = f"{sum(row.expected or 0 for row in found)}{'+' if unknown else ''}"
        states = [sum(row.status == name for row in found) for name in ("complete", "partial")]
        lines.append(
            f"{office:24}{expected:>9}{sum(r.found for r in found):>7}{sum(r.vacant for r in found):>7}"
            f"{confirmed[office]:>10}  {states[0]}/{states[1]}/{len(found) - sum(states)}"
        )
    lines.append(f"{len(data.officials)} officials, {len(data.jurisdictions)} places, as of {data.as_of}")
    return "\n".join(lines)


async def run(state: State, cache: Optional[Path], allow_drop: bool) -> int:
    import httpx

    code = state.code.lower()
    path = target(code)
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    report = Report()
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=httpx.Timeout(60)
    ) as client:
        context = Context(Fetcher(client, cache), report, local_today())
        data, dead, shrunk = await discover(state, context, old, federal_slugs())
    for heading, lines in (
        ("Notes", report.notes),
        ("Disagreements", report.disagreements),
        ("Problems", report.problems),
    ):
        if lines:
            print(f"{heading} ({len(lines)}):")
            print("\n".join(f"  {line}" for line in sorted(set(lines))))
    print("Private or unclear contacts left out:", dict(sorted(report.withheld.items())))
    print(coverage_table(data))
    if shrunk and not allow_drop:
        print(f"Not written: more than {MAX_DROP:.0%} fewer people. Pass --allow-drop if that is right.", file=sys.stderr)
        print("\n".join(f"  {line}" for line in shrunk), file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(prettier_json(data.model_dump(mode="json"), path), encoding="utf-8", newline="\n")
    print(f"Wrote {path}")
    if dead:
        print(f"Incomplete: {len(dead)} source(s) could not be read: {', '.join(sorted(dead))}", file=sys.stderr)
    return 1 if report.problems else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m officials_discovery", description=__doc__)
    parser.add_argument("state", help="two-letter state code, such as ar")
    parser.add_argument("--check", action="store_true", help="validate the committed file; no network")
    parser.add_argument("--report", action="store_true", help="print the committed file's coverage; no network")
    parser.add_argument("--cache", type=Path, metavar="DIR", help="keep fetched pages here, outside the repository")
    parser.add_argument("--allow-drop", action="store_true", help="write even if an office lost many people")
    args = parser.parse_args(argv)
    code = args.state.lower()
    try:
        state = load_state(code)
        if args.check or args.report:
            data = check_file(code)
            print(coverage_table(data) if args.report else f"{target(code).name}: {len(data.officials)} officials, valid")
            return 0
        if args.cache and WEB.parent in args.cache.resolve().parents:
            parser.error("--cache must be outside the repository")
        return asyncio.run(run(state, args.cache, args.allow_drop))
    except (SourceProblem, OSError, ValueError) as exc:
        print(f"{args.state}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
