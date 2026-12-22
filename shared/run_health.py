"""Structured failure taxonomy and health-verdict computation for pipeline runs.

A pipeline run's Firestore ``status`` (``pending``/``running``/``completed``/...)
and a race's ``pipeline_state.complete`` flag both answer "did the run finish
without raising" — neither answers "did the run actually produce trustworthy
data". A run can finish with ``status == "completed"`` and
``pipeline_state.complete == True`` while:

  * review/validation actually failed (``validation_grade.passed`` is False),
  * a step (e.g. ``finance``) silently populated nothing for every candidate,
  * an LLM provider call 403'd on an exhausted/invalid API key,
  * a candidate's stance is literal placeholder junk like ``"DRAFT"``.

This module defines a small, dependency-free taxonomy of failure reasons plus
pure helper functions that classify exceptions and detect the silent-failure
patterns above, and aggregates them into a single :class:`RunHealthVerdict` —
the "did this actually succeed" field referenced throughout the pipeline.

Deliberately has no dependency on ``pipeline_client`` so it can be imported
from ``shared/``, ``services/races-api/``, and ``pipeline_client/`` alike
without introducing a layering cycle. Exception classification is duck-typed
(``getattr(exc, "code", None)`` / ``getattr(exc, "retryable", None)`` /
``exc.__class__.__name__``) rather than importing pipeline_client's error
types directly.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Iterable, List, Optional

from pydantic import BaseModel, Field


class RunFailureReason(str, Enum):
    """Canonical machine-readable reasons a run or step can register a failure."""

    PROVIDER_AUTH_FAILURE = "provider_auth_failure"
    PROVIDER_RATE_LIMIT = "provider_rate_limit"
    PROVIDER_TIMEOUT = "provider_timeout"
    STEP_NO_DATA = "step_no_data"
    VALIDATION_FAILED = "validation_failed"
    PLACEHOLDER_CONTENT = "placeholder_content"
    ROSTER_VERIFICATION_FAILED = "roster_verification_failed"
    #: The roster we hold is plausible and evidenced per candidate, but no
    #: authoritative source proved it is the COMPLETE field. Distinct from
    #: ROSTER_VERIFICATION_FAILED, which means verification itself broke. This
    #: is an honest "we don't know yet" — common before a primary, when no
    #: qualified-candidate list has been published — so it degrades a run
    #: rather than failing it, and the rest of the pipeline still runs.
    ROSTER_COMPLETENESS_UNPROVEN = "roster_completeness_unproven"
    #: The forecast was written, but its fact-check still found a problem in the
    #: prose after one revision (often a quibble like a poll's field dates versus
    #: its release date). The numbers come from the panel and are sound, so this
    #: degrades a run for a human to read rather than failing it.
    FORECAST_TEXT_UNVERIFIED = "forecast_text_unverified"
    BUDGET_EXHAUSTED = "budget_exhausted"
    STALE_WORKER_VERSION = "stale_worker_version"
    CANCELLED = "cancelled"
    UNKNOWN_ERROR = "unknown_error"


class RunHealthStatus(str, Enum):
    """Overall machine-readable health verdict — distinct from run ``status``."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAILED = "failed"
    UNKNOWN = "unknown"


# Reasons whose mere presence makes the run FAILED rather than merely DEGRADED.
_HARD_FAILURE_REASONS = frozenset(
    {
        RunFailureReason.VALIDATION_FAILED,
        RunFailureReason.ROSTER_VERIFICATION_FAILED,
        RunFailureReason.PROVIDER_AUTH_FAILURE,
        RunFailureReason.BUDGET_EXHAUSTED,
        RunFailureReason.CANCELLED,
        RunFailureReason.UNKNOWN_ERROR,
    }
)


class StepFailure(BaseModel):
    """A single failure registered against one pipeline step."""

    step: str
    reason: RunFailureReason
    detail: Optional[str] = None


class RunHealthVerdict(BaseModel):
    """Definitive machine-readable answer to "did this run actually work".

    This is intentionally a different field from ``status == "completed"`` and
    ``pipeline_state.complete`` — both of those can be true even when this
    verdict is FAILED or DEGRADED.
    """

    status: RunHealthStatus = RunHealthStatus.UNKNOWN
    reasons: List[RunFailureReason] = Field(default_factory=list)
    step_failures: List[StepFailure] = Field(default_factory=list)
    summary: Optional[str] = None

    @property
    def passed(self) -> bool:
        return self.status == RunHealthStatus.HEALTHY


# ---------------------------------------------------------------------------
# Placeholder-junk stance detection
# ---------------------------------------------------------------------------

# Deliberately narrower than the pipeline's broader "missing stance" marker
# set (which also matches legitimate deliberate conclusions like "no public
# position found"). This set only matches literal junk artifacts an LLM
# sometimes leaves behind — e.g. a stance that is just the word "DRAFT" —
# which should register as a failure rather than pass through silently.
PLACEHOLDER_JUNK_MARKERS = frozenset(
    {
        "draft",
        "tbd",
        "todo",
        "fixme",
        "wip",
        "n/a",
        "na",
        "none",
        "test",
        "placeholder",
        "xxx",
        "lorem ipsum",
        "sample",
        "example",
        "dummy",
        "tba",
        "to be updated",
        "to be added",
        "to be determined",
        "to be announced",
        "coming soon",
    }
)


def is_placeholder_junk_stance(stance: Any) -> bool:
    """True if *stance* is nothing but a literal placeholder artifact.

    Exact-match only (after trim/casefold) so genuine stances that merely
    contain a marker word (e.g. a real policy position mentioning "testing")
    are never misclassified.
    """
    if not isinstance(stance, str):
        return False
    # Brackets and stray punctuation around a marker do not make it a stance:
    # CA-50 published "(to be updated)" as an Election Policy position.
    normalized = stance.strip().strip(" .()[]{}<>*-_:;!?\"'").strip().lower()
    return normalized in PLACEHOLDER_JUNK_MARKERS


# ---------------------------------------------------------------------------
# Per-step failure bookkeeping (persisted on race_json.pipeline_state)
# ---------------------------------------------------------------------------

#: Ceiling on a step-failure detail that has accumulated several merged causes.
_MERGED_DETAIL_MAX_CHARS = 1000


def record_step_failure(
    race_json: Dict[str, Any],
    step: str,
    reason: RunFailureReason,
    detail: str = "",
    *,
    merge_detail: bool = False,
) -> None:
    """Append a deduplicated failure record to ``race_json.pipeline_state.step_failures``.

    Storing this directly on the race document (rather than only on the
    ephemeral run record) means the failure survives checkpointing, drafts,
    and eventual publish — the same durability guarantee the rest of
    ``pipeline_state`` already relies on.

    With *merge_detail*, a second failure for the same step and reason whose
    detail is not already recorded is appended to the existing entry's detail
    (bounded), so distinct causes — e.g. two reviewer seats — stay visible.
    """
    if not isinstance(race_json, dict):
        return
    pipeline_state = race_json.setdefault("pipeline_state", {})
    if not isinstance(pipeline_state, dict):
        return
    failures = pipeline_state.setdefault("step_failures", [])
    if not isinstance(failures, list):
        failures = []
        pipeline_state["step_failures"] = failures
    reason_value = reason.value if isinstance(reason, RunFailureReason) else str(reason)
    entry = {"step": step, "reason": reason_value, "detail": detail or None}
    for existing in failures:
        if isinstance(existing, dict) and existing.get("step") == step and existing.get("reason") == reason_value:
            current = str(existing.get("detail") or "")
            if merge_detail and detail and detail not in current:
                existing["detail"] = (f"{current}; {detail}" if current else detail)[:_MERGED_DETAIL_MAX_CHARS]
            return  # already recorded; avoid unbounded growth across retries/normalization passes
    failures.append(entry)


def clear_step_failures(race_json: Dict[str, Any], steps: Iterable[str]) -> None:
    """Clear stale failure and remaining-work markers for steps being rerun.

    A rerun starts a fresh health assessment for its enabled steps. Any failure
    encountered again is recorded by that step, while unrelated failures remain.
    """
    if not isinstance(race_json, dict):
        return
    pipeline_state = race_json.get("pipeline_state")
    if not isinstance(pipeline_state, dict):
        return
    selected = {str(step) for step in steps}
    failures = pipeline_state.get("step_failures")
    if isinstance(failures, list):
        pipeline_state["step_failures"] = [
            entry for entry in failures if not isinstance(entry, dict) or str(entry.get("step")) not in selected
        ]
    remaining = pipeline_state.get("remaining_steps")
    if isinstance(remaining, list):
        pipeline_state["remaining_steps"] = [step for step in remaining if str(step) not in selected]


def get_step_failures(race_json: Dict[str, Any]) -> List[StepFailure]:
    """Parse the raw step-failure dicts back into typed models, tolerating garbage entries."""
    if not isinstance(race_json, dict):
        return []
    pipeline_state = race_json.get("pipeline_state")
    if not isinstance(pipeline_state, dict):
        return []
    raw = pipeline_state.get("step_failures")
    if not isinstance(raw, list):
        return []
    parsed: List[StepFailure] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            parsed.append(StepFailure.model_validate(entry))
        except Exception:
            continue
    return parsed


# ---------------------------------------------------------------------------
# Silent-failure detectors
# ---------------------------------------------------------------------------


def is_substantive_text(value: Any) -> bool:
    """True for a non-blank string that is not a literal placeholder like ``"DRAFT"``."""
    return isinstance(value, str) and bool(value.strip()) and not is_placeholder_junk_stance(value)


def _has_finance_data(candidate: Dict[str, Any]) -> bool:
    # Any truthy value used to count: a stray dict, a list, whitespace or the
    # word "DRAFT" all read as "finance populated" and hid the silent failure.
    return is_substantive_text(candidate.get("donor_summary")) or is_substantive_text(candidate.get("voting_summary"))


def find_finance_gaps(race_json: Dict[str, Any], candidate_names: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Report per-candidate finance gaps after a finance step.

    Returns ``{"missing": [...], "unmatched": [...], "targeted": int}``:

    * ``missing`` — targeted roster candidates that still have neither a
      ``donor_summary`` nor a ``voting_summary``. Data carried over from a
      baseline counts as present, so a rerun that keeps prior finance data is
      not flagged.
    * ``unmatched`` — target names that match no roster candidate (a name
      mismatch means the finance step researched nobody it could write to).

    An empty roster yields no gaps: that is a discovery/roster failure, not a
    finance-specific one.
    """
    gaps: Dict[str, Any] = {"missing": [], "unmatched": [], "targeted": 0}
    if not isinstance(race_json, dict):
        return gaps
    candidates = race_json.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return gaps
    roster = {str(c.get("name") or "").strip().casefold(): c for c in candidates if isinstance(c, dict)}
    roster.pop("", None)
    if candidate_names is None:
        targets = [str(c.get("name") or "").strip() for c in candidates if isinstance(c, dict)]
        targets = [name for name in targets if name]
    else:
        targets = [str(name or "").strip() for name in candidate_names]
        targets = [name for name in targets if name]
    gaps["targeted"] = len(targets)
    for name in targets:
        candidate = roster.get(name.casefold())
        if candidate is None:
            gaps["unmatched"].append(name)
        elif not _has_finance_data(candidate):
            gaps["missing"].append(name)
    return gaps


def detect_empty_finance_output(race_json: Dict[str, Any], candidate_names: Optional[Iterable[str]] = None) -> bool:
    """True if the finance step produced no donor/voting data for any target candidate.

    Also true when target names were given but none of them matches a roster
    candidate — the finance step then had nobody to write to. Only fires when
    there is at least one candidate to check — an empty roster is a different
    failure (STEP_NO_DATA at the discovery/roster level), not a
    finance-specific silent failure. Partial gaps are reported by
    :func:`find_finance_gaps`.
    """
    gaps = find_finance_gaps(race_json, candidate_names)
    missing, unmatched = gaps["missing"], gaps["unmatched"]
    if not missing and not unmatched:
        return False
    # Every target either matched no roster candidate or matched one with no data.
    return len(missing) + len(unmatched) == gaps["targeted"]


# ---------------------------------------------------------------------------
# Exception classification
# ---------------------------------------------------------------------------

_AUTH_CODES = {"auth_failure", "quota_exceeded", "unauthorized", "forbidden"}
_RATE_LIMIT_CODES = {"rate_limited", "rate_limit"}
_TIMEOUT_CODES = {"provider_unavailable", "connection_failed", "timeout", "request_timeout"}

#: Control-flow exceptions matched by class name, because this module must not
#: import pipeline_client (see the module docstring).
#:
#: Named rather than inlined so a test can hold them against the real classes.
#: A rename on the pipeline side would otherwise be invisible here: the match
#: simply stops hitting and the run is filed as UNKNOWN_ERROR, which is exactly
#: the verdict the taxonomy exists to avoid.
BUDGET_EXCEPTION_NAMES = frozenset({"RunBudgetExceeded", "TokenBudgetExceeded", "SpendCapExceeded"})
CANCELLED_EXCEPTION_NAMES = frozenset({"AgentCancelled"})


def classify_exception(exc: BaseException) -> RunFailureReason:
    """Map an arbitrary exception to a taxonomy reason.

    Duck-typed against pipeline_client's ``ProviderError`` family (``.code``,
    ``.retryable``) and a handful of well-known control-flow exception class
    names, so this module never needs to import pipeline_client directly.
    """
    class_name = exc.__class__.__name__
    if class_name in BUDGET_EXCEPTION_NAMES:
        return RunFailureReason.BUDGET_EXHAUSTED
    if class_name in CANCELLED_EXCEPTION_NAMES:
        return RunFailureReason.CANCELLED

    code = getattr(exc, "code", None)
    if isinstance(code, str):
        if code in _AUTH_CODES:
            return RunFailureReason.PROVIDER_AUTH_FAILURE
        if code in _RATE_LIMIT_CODES:
            return RunFailureReason.PROVIDER_RATE_LIMIT
        if code in _TIMEOUT_CODES:
            return RunFailureReason.PROVIDER_TIMEOUT

    message = str(exc).lower()
    if "qualifying" in message and "evidence" in message:
        # e.g. "new candidate(s) lack qualifying current-cycle exact-contest evidence"
        # (see pipeline_client/backend/handlers/agent.py _save_draft)
        return RunFailureReason.ROSTER_VERIFICATION_FAILED
    if "roster" in message and ("evidence" in message or "verif" in message):
        return RunFailureReason.ROSTER_VERIFICATION_FAILED
    if (
        "no candidates" in message
        or "placeholder candidate" in message
        or "no 'candidates'" in message
        or ("'candidates'" in message and ("missing" in message or "empty" in message))
        or "only contains placeholder candidate names" in message
    ):
        return RunFailureReason.STEP_NO_DATA

    if getattr(exc, "retryable", None) is True:
        return RunFailureReason.PROVIDER_TIMEOUT

    return RunFailureReason.UNKNOWN_ERROR


# ---------------------------------------------------------------------------
# Aggregate verdict
# ---------------------------------------------------------------------------


def compute_run_health_verdict(
    race_json: Dict[str, Any],
    *,
    should_review: bool,
    validation_grade: Optional[Dict[str, Any]] = None,
) -> RunHealthVerdict:
    """Aggregate per-step failures plus review/validation outcome into one verdict.

    ``should_review`` mirrors the caller's decision of whether review actually
    ran this pass (see ``run_agent``'s own ``should_review`` gating) — when
    review didn't run there is nothing to validate yet, so a missing/failed
    grade is not (by itself) evidence of failure.
    """
    step_failures = get_step_failures(race_json)
    reasons: List[RunFailureReason] = []
    for failure in step_failures:
        if failure.reason not in reasons:
            reasons.append(failure.reason)

    if should_review:
        passed = isinstance(validation_grade, dict) and validation_grade.get("passed") is True
        if not passed and RunFailureReason.VALIDATION_FAILED not in reasons:
            reasons.append(RunFailureReason.VALIDATION_FAILED)

    if not reasons:
        return RunHealthVerdict(status=RunHealthStatus.HEALTHY, reasons=[], step_failures=step_failures)

    status = RunHealthStatus.FAILED if any(r in _HARD_FAILURE_REASONS for r in reasons) else RunHealthStatus.DEGRADED
    summary = "; ".join(f"{f.step}: {f.reason.value}" + (f" ({f.detail})" if f.detail else "") for f in step_failures)
    if (
        should_review
        and RunFailureReason.VALIDATION_FAILED in reasons
        and not any(f.reason == RunFailureReason.VALIDATION_FAILED for f in step_failures)
    ):
        grade = validation_grade.get("grade") if isinstance(validation_grade, dict) else None
        extra = f"review/validation did not pass (grade={grade})"
        summary = f"{summary}; {extra}" if summary else extra

    return RunHealthVerdict(status=status, reasons=reasons, step_failures=step_failures, summary=summary or None)


def _same_commit(a: str, b: str) -> bool:
    """Compare commit SHAs, allowing one side to be an abbreviated (>=7 char) prefix."""
    a, b = a.strip().lower(), b.strip().lower()
    if len(a) < 7 or len(b) < 7:
        return a == b
    return a.startswith(b) or b.startswith(a)


def check_worker_version_staleness(
    runner: str = "local",
    worker_commit: Optional[str] = None,
    repo_commit: Optional[str] = None,
) -> Dict[str, Any]:
    """Check if a local worker image/process is running stale code compared to repo HEAD."""
    if runner != "local":
        return {"is_stale": False, "runner": runner}

    import os
    import subprocess

    w_commit = worker_commit or os.getenv("WORKER_GIT_COMMIT") or os.getenv("GIT_COMMIT")
    r_commit = repo_commit or os.getenv("REPO_GIT_COMMIT")

    if not r_commit:
        try:
            r_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, text=True).strip()
        except Exception:
            r_commit = None

    if not w_commit:
        # Never assume an unknown build matches HEAD. That default made this
        # check unable to fire at all: nothing stamped WORKER_GIT_COMMIT into the
        # image, so every worker looked current and a container built before
        # several merged fixes ran for hours, silently writing bad data.
        return {
            "is_stale": None,
            "runner": "local",
            "worker_commit": None,
            "repo_commit": r_commit[:7] if r_commit else None,
            "warning": (
                "Worker runner='local' did not report the commit it was built from, so it cannot be "
                "checked against the repo. Rebuild with 'docker compose -f docker-compose.worker.yml "
                "up -d --build' to stamp it; until then assume the image may predate recent fixes."
            ),
        }

    if not r_commit:
        # The container has no .git (or git binary), so HEAD is unknowable here.
        # Unknown is not "current": report it so callers can surface it.
        return {
            "is_stale": None,
            "runner": "local",
            "worker_commit": w_commit[:7],
            "repo_commit": None,
            "warning": (
                f"Worker runner='local' is built from commit {w_commit[:7]}, but the latest repo commit could "
                "not be determined, so staleness is unknown."
            ),
        }

    if not _same_commit(w_commit, r_commit):
        warning_msg = (
            f"Worker runner='local' is running git commit {w_commit[:7]}, "
            f"which differs from the latest repo commit {r_commit[:7]}. "
            "Please run 'docker compose -f docker-compose.worker.yml up -d --build'."
        )
        return {
            "is_stale": True,
            "runner": "local",
            "worker_commit": w_commit[:7],
            "repo_commit": r_commit[:7],
            "warning": warning_msg,
        }

    return {
        "is_stale": False,
        "runner": "local",
        "worker_commit": w_commit[:7] if w_commit else None,
        "repo_commit": r_commit[:7] if r_commit else None,
    }
