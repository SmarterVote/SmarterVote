"""Research sitting officials from the command line.

    python -m pipeline_client.officials research --state AR --county benton-county
    python -m pipeline_client.officials research --slug tom-cotton --execute --max-usd 0.50
    python -m pipeline_client.officials review --draft tom-cotton
    python -m pipeline_client.officials ledger

Without ``--execute`` nothing is spent: the command prints who would be
researched, the steps, the models and an estimated cost. All it reads from the
network is OpenRouter's public price list.
Drafts go to a local folder and are never published from here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from pipeline_client.officials_store import LocalResearchStore, default_output_dir
from shared.live_prices import LivePriceError, LivePrices, fetch_live_prices, try_live_prices
from shared.model_catalog import MODEL_PROFILES
from shared.official_directory import LEVELS, OfficialRecord, OfficialsDirectory, Selection, by_priority
from shared.official_estimate import (
    LOCAL_CAP_USD,
    RESEARCH_ROLES,
    STATE_CAP_USD,
    default_cap_usd,
    estimate_batch,
    models_used,
    official_models,
)
from shared.official_research import OFFICIAL_STEPS, normalize_official_steps, office_kind
from shared.spend_ledger import (
    DEFAULT_TOTAL_CAP_USD,
    FileSpendLedger,
    FirestoreSpendLedger,
    LedgerError,
    SpendLedger,
    cap_micros,
    new_batch_id,
    validate_batch_id,
)

FULL_STEPS = [step for step in OFFICIAL_STEPS if step != "identity"]
MAX_CONCURRENCY = 4
DRY_RUN = "Dry run: nothing was spent. Add --execute --max-usd N to run it."
REQUIRED_KEYS = ("OPENROUTER_API_KEY", "SEARLO_API_KEY")


async def run_batch(
    records: Sequence[OfficialRecord],
    *,
    steps: Sequence[str],
    store: Any,
    ledger: SpendLedger,
    prices: LivePrices,
    batch_id: str,
    max_usd: float,
    max_usd_per_official: Optional[float] = None,
    baselines: Optional[Dict[str, Dict[str, Any]]] = None,
    fresh: bool = False,
    models: Optional[Mapping[str, str]] = None,
    concurrency: int = 1,
    on_log: Any = None,
) -> List[Any]:
    """Research *records* under one batch cap. Stops starting new ones once money or the provider runs out."""
    from pipeline_client.agent.errors import PermanentProviderError
    from pipeline_client.agent.officials.engine import research_official
    from pipeline_client.agent.spend_guard import SpendCapExceeded, SpendGuard

    semaphore = asyncio.Semaphore(max(1, min(concurrency, MAX_CONCURRENCY)))
    stopped = False
    results: List[Any] = []

    async def one(record: OfficialRecord) -> None:
        nonlocal stopped
        async with semaphore:
            if stopped:
                return
            guard = SpendGuard(
                ledger,
                prices=prices,
                batch_id=batch_id,
                slug=record.slug,
                batch_cap_usd=max_usd,
                official_cap_usd=max_usd_per_official or default_cap_usd(record),
            )
            result = await research_official(
                record,
                steps=steps,
                store=store,
                guard=guard,
                baseline_race=(baselines or {}).get(record.slug),
                fresh=fresh,
                models=models,
                on_log=on_log,
            )
            results.append(result)
            if isinstance(result.error, SpendCapExceeded) and result.error.scope != "official":
                stopped = True
            if isinstance(result.error, (PermanentProviderError, LedgerError)):
                stopped = True

    await asyncio.gather(*(one(record) for record in records))
    return results


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m pipeline_client.officials", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    research = commands.add_parser("research", help="plan or run research (a dry run unless --execute is given)")
    _selection_arguments(research)
    what = research.add_argument_group("what")
    what.add_argument("--steps", nargs="+", default=FULL_STEPS, metavar="STEP", help=f"default: {' '.join(FULL_STEPS)}")
    what.add_argument("--fresh", action="store_true", help="ignore checkpoints and earlier drafts")
    what.add_argument("--races", type=Path, help="folder of published race JSON; research on the same person is reused")
    what.add_argument("--skip-reusable", action="store_true", help="with --races: leave out people it already covers")
    what.add_argument("--model-profile", choices=sorted(MODEL_PROFILES), default="default", help="research models only")
    what.add_argument(
        "--model",
        action="append",
        default=[],
        metavar="ROLE=MODEL",
        help=f"override one research role ({', '.join(RESEARCH_ROLES)}); reviewers never change",
    )
    what.add_argument("--run-label", help="keep this run's drafts apart, in runs/<label>, to compare models")
    money = _money_arguments(research)
    money.add_argument(
        "--max-usd-per-official",
        type=float,
        help=f"default ${LOCAL_CAP_USD} for local offices and trial judges, ${STATE_CAP_USD} for others",
    )
    money.add_argument("--concurrency", type=int, default=1, help=f"officials at a time, at most {MAX_CONCURRENCY}")
    research.add_argument("--output", type=Path, help=f"draft folder (default {default_output_dir()})")
    research.add_argument("--json", action="store_true", help="print the plan as JSON")

    review = commands.add_parser("review", help="review one existing document without changing its research")
    review.add_argument("--draft", required=True, help="a JSON file, or the slug of a draft in the draft folder")
    review.add_argument("--run-label", help="read a slug's draft from, and save to, runs/<label>")
    review.add_argument("--output", type=Path, help=f"draft folder (default {default_output_dir()})")
    review.add_argument("--data-dir", type=Path, help="officials data folder")
    _money_arguments(review)

    ledger = commands.add_parser("ledger", help="show the spend ledger, or change its total cap")
    ledger.add_argument(
        "--set-total-cap", type=float, metavar="USD", help=f"new total cap (starts at {DEFAULT_TOTAL_CAP_USD})"
    )
    _ledger_argument(ledger)
    return parser


def _selection_arguments(parser: argparse.ArgumentParser) -> None:
    who = parser.add_argument_group("who (every filter given must match)")
    who.add_argument("--slug", action="append", default=[], help="one official; repeat for more")
    who.add_argument("--state", help="two-letter code")
    who.add_argument("--county", help="everyone who represents this county, by name, slug or id")
    who.add_argument("--city", help="everyone who represents this city or town")
    who.add_argument("--us-house-district", type=int, help="with --county or --city: which U.S. House member to include")
    who.add_argument(
        "--district", action="append", default=[], help="with --county or --city: a district id known to cover it"
    )
    who.add_argument(
        "--include-possible", action="store_true", help="also take people whose district may not cover the place asked for"
    )
    who.add_argument("--place", help="only officials of this jurisdiction id, e.g. ar/bentonville")
    who.add_argument("--level", choices=LEVELS)
    who.add_argument("--office", help="office kind, e.g. sheriff")
    who.add_argument("--data-dir", type=Path, help="officials data folder")


def _money_arguments(parser: argparse.ArgumentParser) -> Any:
    money = parser.add_argument_group("money")
    mode = money.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="plan only; this is the default")
    mode.add_argument("--execute", action="store_true", help="spend money; needs --max-usd")
    money.add_argument("--max-usd", type=float, help="most this batch may spend")
    money.add_argument("--batch", help="continue an earlier batch, under its original cap")
    _ledger_argument(parser)
    return money


def _ledger_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--ledger",
        choices=("local", "firestore"),
        default="firestore" if os.getenv("FIRESTORE_PROJECT") else "local",
        help="firestore shares one total with the production worker (default when FIRESTORE_PROJECT is set)",
    )


def _open_ledger(kind: str) -> SpendLedger:
    if kind == "local":
        return FileSpendLedger()
    from google.cloud import firestore  # type: ignore

    return FirestoreSpendLedger(firestore.Client(project=os.getenv("FIRESTORE_PROJECT") or os.getenv("PROJECT_ID")))


def find_baselines(folder: Path, records: Sequence[OfficialRecord]) -> Dict[str, Dict[str, Any]]:
    """slug -> the race in *folder* with the most reusable research on that person."""
    from pipeline_client.agent.officials.engine import reusable_issues

    if not folder.is_dir():
        raise FileNotFoundError(f"{folder} is not a folder")
    best: Dict[str, Dict[str, Any]] = {}
    most: Dict[str, int] = {}
    for path in sorted(folder.glob("*.json")):
        race = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(race, dict) or not isinstance(race.get("candidates"), list):
            continue
        for record in records:
            try:
                count = len(reusable_issues(record, race))
            except ValueError:  # this person is not in this race
                continue
            if count > most.get(record.slug, 0):
                best[record.slug], most[record.slug] = race, count
    return best


def _select(args: argparse.Namespace) -> Selection:
    """The people asked for, in spending order."""
    if args.office:
        office_kind(args.office)
    selection = OfficialsDirectory.load(args.data_dir).select(
        slugs=args.slug,
        state=args.state,
        county=args.county,
        municipality=args.city,
        place_id=args.place,
        level=args.level,
        office=args.office,
        us_house_district=args.us_house_district,
        districts=args.district,
    )
    if args.include_possible:
        selection.records, selection.possible = selection.records + selection.possible, []
    selection.records = by_priority(selection.records)
    return selection


def _print_uncertain(selection: Selection) -> None:
    if selection.possible:
        print("May represent this place, not included (--district ID or --include-possible adds them):")
        for record in selection.possible:
            print(f"  - {record.name}, {record.office_label} [{record.place_id or record.slug}]")
    if selection.notes:
        print("Not certain from the data:")
        for note in selection.notes:
            print(f"  - {note}")


def print_plan(selection: Selection, plan: Dict[str, Any], prices: Optional[LivePrices]) -> None:
    print(f"{len(plan['officials'])} official(s), in spending order")
    for number, row in enumerate(plan["officials"], 1):
        issues = f"{len(row['issues'])} issues" if row["issues"] else "no issues"
        if row["reused_issues"]:
            issues += f" ({row['reused_issues']} from race research)"
        print(f"{number:>4}. {row['name']}, {row['office_label']} [{row['slug']}]")
        cost = f"${row['expected_usd']:.3f} expected, ${row['high_usd']:.3f} high, ${row['cap_usd']:.2f} cap"
        print(f"      {row['level']}, {issues}: {cost}")
    _print_uncertain(selection)
    print(f"Steps:  {' -> '.join(plan['steps'])}")
    _print_models(plan["models"], prices)
    short = sum(row["expected_usd"] > row["cap_usd"] for row in plan["officials"])
    if short:
        print(f"Warning: {short} official(s) are expected to cost more than their own cap; raise --max-usd-per-official.")
    print(
        f"Cost:   ${plan['expected_usd']:.2f} expected, ${plan['high_usd']:.2f} high, "
        f"${plan['worst_usd']:.2f} if everyone used their whole cap"
    )
    print(
        f"Under ${plan['budget_usd']:.2f}, in this order: {plan['fit']['expected']} at the expected cost, "
        f"{plan['fit']['high']} at the high cost, {plan['fit']['cap']} at the caps"
    )
    print(plan["note"])


def _store(args: argparse.Namespace) -> LocalResearchStore:
    root = args.output or default_output_dir()
    if args.run_label:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,59}", args.run_label):
            raise ValueError("--run-label takes lower-case letters, digits, '-' and '_'")
        root = root / "runs" / args.run_label
    return LocalResearchStore(root)


def _model_overrides(values: Sequence[str]) -> Dict[str, str]:
    overrides = {}
    for value in values:
        role, _, model = value.partition("=")
        if not model:
            raise ValueError(f"--model {value!r}: use ROLE=MODEL")
        overrides[role] = model
    return overrides


def _start_spending(args: argparse.Namespace, keys: Sequence[str]) -> Tuple[SpendLedger, str]:
    from dotenv import load_dotenv

    batch_id = validate_batch_id(args.batch) if args.batch else new_batch_id()
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    missing = [key for key in keys if not os.getenv(key)]
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")
    ledger = _open_ledger(args.ledger)
    before = ledger.summary()
    print(f"Ledger {before['ledger']}: ${before['left_usd']:.2f} of ${before['total_cap_usd']:.2f} left", file=sys.stderr)
    print(f"Batch {batch_id}: at most ${args.max_usd:.2f}", file=sys.stderr)
    return ledger, batch_id


def _prices(args: argparse.Namespace, models: Mapping[str, str]) -> Optional[LivePrices]:
    """Live prices, checked for every model. Only a dry run may go on without them."""
    if args.execute:
        prices, problem = fetch_live_prices(), ""
        prices.require(models.values())
        return prices
    prices, problem = try_live_prices()
    try:
        if prices:
            prices.require(models.values())
    except LivePriceError as exc:
        prices, problem = None, str(exc)
    if problem:
        print(f"Warning: {problem}. Using catalog prices; --execute would refuse to run.", file=sys.stderr)
    return prices


def _print_models(models: Mapping[str, str], prices: Optional[LivePrices]) -> None:
    print("Models: " + ", ".join(f"{role}={model}" for role, model in models.items()))
    for line in prices.changed(dict.fromkeys(models.values())) if prices else []:
        print(f"  price changed: {line}")


def _log(level: str, message: str) -> None:
    print(f"[{level}] {message}", file=sys.stderr)


def _print_result(result: Any) -> None:
    grade = result.draft.get("validation_grade")
    verdict = (
        f"{grade['grade']} {grade['score']}/100, {'passed' if grade['passed'] else 'not passed'}" if grade else "not graded"
    )
    print(
        f"{result.slug}: {result.status}, ${result.spent_usd:.4f}, {verdict}{f' ({result.detail})' if result.detail else ''}"
    )
    for step, row in result.draft["agent_metrics"].get("steps", {}).items():
        if row["models"] or row["searches"]:
            tokens = f"{row['prompt_tokens']} in / {row['completion_tokens']} out"
            print(f"  {step:<10} ${row['cost_usd']:.4f}  {tokens}, {row['searches']} searches, {', '.join(row['models'])}")


def _review(args: argparse.Namespace) -> int:
    from pipeline_client.agent.officials.engine import review_document
    from pipeline_client.agent.spend_guard import SpendGuard

    if args.max_usd is not None:
        cap_micros(args.max_usd)
    store = _store(args)
    document = json.loads(Path(args.draft).read_text(encoding="utf-8")) if args.draft.endswith(".json") else None
    if document is None:
        document = store.load_draft(args.draft)
    if not isinstance(document, dict):
        raise ValueError(f"no draft for {args.draft}")
    record = OfficialsDirectory.load(args.data_dir).records.get(document.get("slug"))
    if record is None:
        raise ValueError(f"{document.get('slug')!r} is not a sitting official in the data")
    models = models_used([record], ["review"])
    prices = _prices(args, models)
    plan = estimate_batch([record], ["review"], prices=prices)
    print(f"Review only: {record.name}, {record.office_label}")
    _print_models(models, prices)
    row = plan["officials"][0]
    print(f"Cost:   ${row['expected_usd']:.3f} expected, ${row['high_usd']:.3f} high. {plan['note']}")
    if not args.execute:
        print(DRY_RUN, file=sys.stderr)
        return 0
    if args.max_usd is None:
        raise ValueError("--execute needs --max-usd")
    ledger, batch_id = _start_spending(args, ("OPENROUTER_API_KEY",))
    guard = SpendGuard(
        ledger, prices=prices, batch_id=batch_id, slug=record.slug, batch_cap_usd=args.max_usd, official_cap_usd=args.max_usd
    )
    result = asyncio.run(review_document(record, document, store=store, guard=guard, on_log=_log))
    _print_result(result)
    for review in result.draft["reviews"]:
        print(f"  {review['model']}: {review['score']}, {review['verdict']}")
        for flag in review["flags"]:
            print(f"    [{flag['severity']}] {flag['field']}: {flag['concern']}")
    print(f"Saved in {store.root}")
    return 0 if result.status == "completed" else 1


def _research(args: argparse.Namespace) -> int:
    steps = normalize_official_steps(args.steps)
    store = _store(args)
    selection = _select(args)
    records = selection.records
    if args.skip_reusable and not args.races:
        raise ValueError("--skip-reusable needs --races")
    baselines = find_baselines(args.races, records) if args.races else {}
    if args.skip_reusable:
        for record in records:
            if record.slug in baselines:
                selection.notes.append(f"{record.name}: skipped, race {baselines[record.slug]['id']} already covers them.")
        records = [record for record in records if record.slug not in baselines]
        baselines = {}
    from pipeline_client.agent.officials.engine import reusable_issues

    for cap in (args.max_usd, args.max_usd_per_official):
        if cap is not None:
            cap_micros(cap)
    models = official_models(args.model_profile, _model_overrides(args.model))
    prices = _prices(args, models_used(records, steps, models))
    plan = estimate_batch(
        records,
        steps,
        models=models,
        prices=prices,
        reused_issues={r.slug: len(reusable_issues(r, baselines[r.slug])) for r in records if r.slug in baselines},
        cap_usd=args.max_usd_per_official,
        budget_usd=args.max_usd or DEFAULT_TOTAL_CAP_USD,
    )
    if args.json:
        possible = [record.slug for record in selection.possible]
        print(
            json.dumps({**plan, "possible": possible, "not_certain": selection.notes, "dry_run": not args.execute}, indent=2)
        )
    else:
        print_plan(selection, plan, prices)
    if not args.execute:
        print(DRY_RUN, file=sys.stderr)
        return 0

    if args.max_usd is None:
        raise ValueError("--execute needs --max-usd")
    if not records:
        raise ValueError("nobody matches")
    ledger, batch_id = _start_spending(args, REQUIRED_KEYS)
    results = asyncio.run(
        run_batch(
            records,
            steps=steps,
            store=store,
            ledger=ledger,
            prices=prices,
            batch_id=batch_id,
            max_usd=args.max_usd,
            max_usd_per_official=args.max_usd_per_official,
            baselines=baselines,
            fresh=args.fresh,
            models=models,
            concurrency=args.concurrency,
            on_log=_log,
        )
    )
    for result in results:
        _print_result(result)
    unstarted = len(records) - len(results)
    if unstarted:
        print(f"{unstarted} official(s) not started")
    print(f"Batch {batch_id} spent ${ledger.spent_usd(batch_id):.4f}. Drafts: {store.root / 'drafts'}")
    return 0 if not unstarted and all(result.status == "completed" for result in results) else 1


def _ledger(args: argparse.Namespace) -> int:
    ledger = _open_ledger(args.ledger)
    if args.set_total_cap is not None:
        ledger.set_total_cap(args.set_total_cap)
    print(json.dumps(ledger.summary(), indent=2))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return {"research": _research, "review": _review, "ledger": _ledger}[args.command](args)
    except (ValueError, FileNotFoundError, LedgerError, LivePriceError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
