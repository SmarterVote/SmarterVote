"""Editing tool handlers for tools-mode agent phases.

Each handler closes over *race_json*, edits it in place, and returns the short text the model sees as the result.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

# backend/handlers/agent.py applies the same evidence rules when it saves a draft.
from ..roster_evidence import _qualifying_candidate_addition_sources, _roster_source_rejection_summary  # noqa: F401
from .candidate import make_candidate_handlers
from .common import Handler
from .forecast import make_forecast_handlers
from .polls import make_poll_handlers
from .race import make_race_handlers
from .results import _make_results_handlers  # noqa: F401
from .roster import make_roster_handlers

#: Tools that change one existing candidate, mapped to the argument naming it. Race-wide tools and add_candidate
#: have no target to mismatch.
_CANDIDATE_TARGET_ARGS = {
    "remove_candidate": "name",
    "rename_candidate": "old_name",
    **dict.fromkeys(
        (
            "set_candidate_roster_sources",
            "set_candidate_field",
            "set_candidate_summary",
            "set_issue_stance",
            "set_donor_summary",
            "set_voting_summary",
            "add_candidate_link",
            "remove_candidate_source_url",
            "add_career_entry",
            "remove_career_entry",
            "update_career_entry",
            "add_education_entry",
            "update_education_entry",
            "set_social_media",
            "clear_career_history",
            "clear_education",
        ),
        "candidate_name",
    ),
}


def _make_editing_handlers(
    race_json: Dict[str, Any],
    log: Callable,
    *,
    restrict_to_candidate: str | None = None,
    poll_removals: Optional[list] = None,
) -> Dict[str, Handler]:
    """Build the ``{tool_name: handler}`` dict that ``_agent_loop`` takes as ``extra_tool_handlers``.

    *restrict_to_candidate* rejects any edit of a different existing candidate, for per-candidate turns.

    When *poll_removals* is a list, remove_poll appends ``{"poll", "reason", "validity"}`` for each entry it removes,
    so ``restore_dropped_baseline_polls`` can tell a removal for invalidity from a lost poll.
    """
    handlers = {
        **make_roster_handlers(race_json, log),
        **make_candidate_handlers(race_json, log),
        **make_poll_handlers(race_json, log, removals=poll_removals),
        **make_race_handlers(race_json, log),
        **make_forecast_handlers(race_json, log),
    }
    if restrict_to_candidate:
        _restrict_to_candidate(handlers, restrict_to_candidate, log)
    return handlers


def _restrict_to_candidate(handlers: Dict[str, Handler], scope: str, log: Callable) -> None:
    def guard(tool_name: str, target_arg: str, handler: Handler) -> Handler:
        def guarded(args: Dict[str, Any]) -> str:
            nonlocal scope
            target = args.get(target_arg)
            if target and target != scope:
                log(
                    "warning",
                    f"    {tool_name}({target_arg}={target!r}) BLOCKED — this turn is scoped to {scope!r} only",
                )
                return (
                    f"ERROR: This turn may only edit '{scope}'. "
                    f"Call {tool_name} with {target_arg}={scope!r}, or skip this edit."
                )
            result = handler(args)
            if tool_name == "rename_candidate" and result.startswith("Renamed"):
                scope = args["new_name"]
            return result

        return guarded

    for tool_name, target_arg in _CANDIDATE_TARGET_ARGS.items():
        handlers[tool_name] = guard(tool_name, target_arg, handlers[tool_name])
