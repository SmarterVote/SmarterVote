"""Tools that add and remove polls."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional

from ..polling_quality import (
    is_duplicate_removal_reason,
    is_near_date_duplicate,
    is_recency_removal_reason,
    is_relabeled_same_survey,
    is_same_poll,
    is_sponsor_label,
    merge_relabeled_survey,
    normalize_pollster_name,
    poll_population_rank,
    polling_semantic_problem,
    same_survey_key,
)
from .common import Handler


def make_poll_handlers(race_json: Dict[str, Any], log: Callable, *, removals: Optional[list] = None) -> Dict[str, Handler]:
    def add_poll(args: Dict[str, Any]) -> str:
        roster_names = {
            str(candidate.get("name") or "").strip()
            for candidate in race_json.get("candidates", [])
            if isinstance(candidate, dict) and str(candidate.get("name") or "").strip()
        }
        matchups = args.get("matchups")
        if not isinstance(matchups, list):
            return "ERROR: Poll matchups must be a list. Use an empty list only when the source does not publish numbers."

        matchup_names = set()
        for index, matchup in enumerate(matchups):
            if not isinstance(matchup, dict):
                return f"ERROR: Poll matchup {index + 1} must be an object with candidates and percentages."
            candidates = matchup.get("candidates")
            percentages = matchup.get("percentages")
            if not isinstance(candidates, list) or not candidates:
                return f"ERROR: Poll matchup {index + 1} must include candidate names."
            if not isinstance(percentages, list) or not percentages:
                return f"ERROR: Poll matchup {index + 1} must include numeric percentages."
            if len(candidates) != len(percentages):
                return f"ERROR: Poll matchup {index + 1} candidates and percentages must have the same length."
            for percentage in percentages:
                if not isinstance(percentage, (int, float)) or not 0 <= percentage <= 100:
                    return f"ERROR: Poll matchup {index + 1} has an invalid percentage value: {percentage!r}."
            matchup_names.update(str(name).strip() for name in candidates if str(name).strip())

        unknown_names = sorted(matchup_names - roster_names)
        if unknown_names:
            return (
                "ERROR: Poll matchup candidate names must exactly match the current roster. "
                f"Unknown names: {', '.join(unknown_names)}. Valid names: {', '.join(sorted(roster_names))}."
            )
        poll = {
            "pollster": normalize_pollster_name(args["pollster"]) or args["pollster"],
            "date": args["date"],
            "matchups": matchups,
            "source_url": args["source_url"],
        }
        if args.get("sample_size"):
            poll["sample_size"] = args["sample_size"]
        semantic_problem = polling_semantic_problem(poll, race_json.get("polling_note"))
        if semantic_problem:
            return f"ERROR: {semantic_problem}"
        # Dedup: same survey (pollster without population label + end date). A likely-voter
        # release replaces a stored registered-voter or unlabeled variant; anything else is skipped.
        survey_key = same_survey_key({"pollster": args["pollster"], "date": args["date"]})
        for existing in race_json.get("polling", []):
            if existing.get("pollster") == args["pollster"] and existing.get("date") == args["date"]:
                return f"Poll from {args['pollster']} ({args['date']}) already exists — skipping duplicate."
            if survey_key is not None and same_survey_key(existing) == survey_key:
                if poll_population_rank(args["pollster"]) < poll_population_rank(existing.get("pollster")):
                    existing.clear()
                    existing.update(poll)
                    log(
                        "info", f"    Replaced same-survey variant with likely-voter poll: {poll['pollster']} ({args['date']})"
                    )
                    return (
                        f"Replaced the same survey's other voter-population variant with {args['pollster']} ({args['date']})."
                    )
                return (
                    f"Poll from {poll['pollster']} ({args['date']}) already exists for another voter population — "
                    "skipping duplicate. Store one entry per survey, preferring likely voters."
                )
        for existing in race_json.get("polling", []):
            if isinstance(existing, dict) and is_relabeled_same_survey(existing, poll):
                # Field end date vs release date under another spelling of the pollster: one survey.
                merged = merge_relabeled_survey(existing, poll)
                existing.clear()
                existing.update(merged)
                return (
                    f"Poll from {args['pollster']} ({args['date']}) is the same survey as the stored "
                    f"{merged.get('pollster')} ({merged.get('date')}) entry (identical topline) - merged, not duplicated."
                )
        for existing in race_json.get("polling", []):
            if isinstance(existing, dict) and is_near_date_duplicate(existing, poll):
                if is_sponsor_label(existing.get("pollster")) and not is_sponsor_label(args["pollster"]):
                    existing.update(poll)
                    if re.search(r"\bno public poll(?:ing|s)?\b", str(race_json.get("polling_note") or ""), re.I):
                        race_json["polling_note"] = None
                    return f"Replaced sponsor-labeled duplicate with pollster {args['pollster']} ({args['date']})."
                return f"Equivalent poll topline already exists near {args['date']} - skipping duplicate."
        race_json.setdefault("polling", []).insert(0, poll)
        if re.search(r"\bno public poll(?:ing|s)?\b", str(race_json.get("polling_note") or ""), re.IGNORECASE):
            race_json["polling_note"] = None
        log("info", f"    📊 Added poll: {args['pollster']} ({args['date']})")
        return f"Added poll from {args['pollster']} ({args['date']})."

    def remove_poll(args: Dict[str, Any]) -> str:
        pollster = args["pollster"]
        date = args.get("date")
        reason = args.get("reason", "")
        if re.search(
            r"\b(?:roster alignment|roster mismatch|did not include|does not include|missing from (?:the )?matchup|"
            r"subset of (?:the )?(?:full )?roster)\b",
            str(reason),
            re.IGNORECASE,
        ):
            return (
                "ERROR: Poll removal blocked. A primary or partial-matchup poll is valid when every named person "
                "belongs to the roster; it must not include every candidate or the other party. Remove only a "
                "duplicate, malformed record, non-poll result, or poll proven to concern a different contest."
            )
        if not str(reason).strip():
            return "ERROR: remove_poll requires a reason naming why the entry is invalid or a duplicate."
        if is_recency_removal_reason(reason):
            # ks-senate-2026 lost InsiderAdvantage 2026-10-10 to its 2026-10-14 release this way.
            return (
                "ERROR: Poll removal blocked. A newer poll does not replace an older one: every distinct survey "
                "(different end date or release) stays, and the forecast weights recency itself. Remove only a "
                "duplicate of the same survey, a malformed record, a non-poll result, or a poll proven to concern "
                "a different contest."
            )
        polling = [p for p in race_json.get("polling") or [] if isinstance(p, dict)]

        def _name_key(name: Any) -> Any:
            key = same_survey_key({"pollster": name, "date": "-"})
            return key[0] if key else None

        if date:
            survey_key = same_survey_key({"pollster": pollster, "date": date})
            targets = [
                p
                for p in polling
                if (p.get("pollster") == pollster and p.get("date") == date)
                or (survey_key is not None and same_survey_key(p) == survey_key)
            ]
            label = f"{pollster} ({date})"
            if not targets:
                return f"No poll found matching {pollster} / {date} — no action taken."
        else:
            name_key = _name_key(pollster)
            targets = [
                p for p in polling if p.get("pollster") == pollster or (name_key and _name_key(p.get("pollster")) == name_key)
            ]
            label = pollster
            if not targets:
                return f"No polls found for pollster '{pollster}' — no action taken."
            dates = sorted({str(p.get("date") or "") for p in targets})
            if len(dates) > 1:
                return (
                    f"ERROR: {pollster} has {len(dates)} stored surveys ({', '.join(dates)}). Each distinct survey "
                    "stays; call remove_poll with the date of the one entry that is invalid."
                )

        to_remove = list(targets)
        if is_duplicate_removal_reason(reason):
            others = [p for p in polling if not any(p is t for t in targets)]
            if not all(any(is_same_poll(t, other) for other in others) for t in targets):
                if len(targets) > 1 and all(is_same_poll(targets[0], t) for t in targets[1:]):
                    # Copies of one survey: keep the most complete copy, drop the rest.
                    def _completeness(p: Dict[str, Any]) -> tuple:
                        numeric = sum(1 for m in p.get("matchups") or [] if isinstance(m, dict) and m.get("percentages"))
                        return (numeric, bool(p.get("sample_size")), bool(p.get("source_url")))

                    keep = max(targets, key=_completeness)
                    to_remove = [t for t in targets if t is not keep]
                else:
                    return (
                        f"ERROR: Poll removal blocked. {label} is not a duplicate: no other stored entry records the "
                        "same survey (same pollster and end date, or the identical topline within a few days). "
                        "Polls with different end dates are distinct surveys and all stay."
                    )

        race_json["polling"] = [p for p in race_json.get("polling") or [] if not any(p is t for t in to_remove)]
        if removals is not None:
            validity = not is_duplicate_removal_reason(reason)
            removals.extend({"poll": dict(p), "reason": reason, "validity": validity} for p in to_remove)
        log("info", f"    🗑️ Removed {len(to_remove)} poll(s): {label} — {reason}")
        return f"Removed {len(to_remove)} poll(s) from {label}."

    return {
        "add_poll": add_poll,
        "remove_poll": remove_poll,
    }
