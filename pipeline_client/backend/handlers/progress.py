"""Progress, cancellation and hand-off of one agent run."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional

from pipeline_client.backend.leases import lease_lost
from shared.config import FIRESTORE_QUEUE_COLLECTION
from shared.pipeline_config import PIPELINE_STEP_LABELS, PIPELINE_STEP_WEIGHTS

logger = logging.getLogger("pipeline")

# The cancellation read blocks the event loop every concurrent race shares.
CANCEL_CHECK_INTERVAL_SECONDS: float = 10.0


class HandoffTriggered(Exception):
    """The run needs another pass: ``options`` are that pass's options and ``checkpoint_data`` its starting point."""

    def __init__(self, remaining_steps: List[str], options: Dict[str, Any], checkpoint_data: Optional[Dict[str, Any]] = None):
        self.remaining_steps = remaining_steps
        self.options = options
        self.checkpoint_data = checkpoint_data
        super().__init__(f"Work remains: {remaining_steps}")


class AgentCancelled(Exception):
    """The queue item was cancelled, removed or taken over by another worker."""


def _spend_so_far() -> Dict[str, float]:
    from pipeline_client.agent.cost import _cost_ctx, estimate_cost

    acc = _cost_ctx.get() or {}
    return {
        "prompt_tokens": acc.get("prompt_tokens", 0),
        "completion_tokens": acc.get("completion_tokens", 0),
        "estimated_usd": sum(
            estimate_cost(model, counts.get("prompt_tokens", 0), counts.get("completion_tokens", 0))
            for model, counts in acc.get("model_breakdown", {}).items()
        ),
    }


class RunTracker:
    """Receives ``run_agent``'s callbacks, which are also where a run is cancelled or handed off."""

    def __init__(
        self,
        race_id: str,
        options: Dict[str, Any],
        *,
        enabled_steps: List[str],
        all_enabled_steps: List[str],
        deadline_at: float,
        checkpoint: Optional[Dict[str, Any]],
    ):
        from pipeline_client.backend.firestore_logger import FirestoreLogger

        self.race_id = race_id
        self.options = options
        self.run_id: Optional[str] = options.get("run_id")
        self.queue_item_id: Optional[str] = options.get("queue_item_id")
        self.debug = bool(options.get("debug_mode"))
        self.enabled_steps = enabled_steps
        self.all_enabled_steps = all_enabled_steps
        self.deadline_at = deadline_at
        self.checkpoint = checkpoint
        self.started = time.perf_counter()
        self.log_count = 0
        self.current_step: Optional[str] = None
        self.completed_steps = [step for step in options.get("completed_steps", []) if step in all_enabled_steps]
        if options.get("is_continuation"):
            done = [step for step in all_enabled_steps if step not in enabled_steps and step not in self.completed_steps]
            self.completed_steps += done
        self.firestore = FirestoreLogger(self.run_id) if self.run_id else None
        self._last_cancel_check = float("-inf")
        self._handed_off = False
        self._spend_at_start: Dict[str, Dict[str, float]] = {}
        self._debug_buckets: Dict[str, int] = {}

    @property
    def callbacks(self) -> Dict[str, Any]:
        return {"start": self.start, "complete": self.complete, "skip": self.skip, "progress": self.progress}

    @property
    def remaining_steps(self) -> List[str]:
        return [step for step in self.enabled_steps if step not in self.completed_steps]

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)

    def overall_progress(self, step_pct: int = 0) -> int:
        """Weighted over every step of the run, including those done in earlier passes."""
        total = sum(PIPELINE_STEP_WEIGHTS[step] for step in self.all_enabled_steps)
        if not total:
            return 0
        done = 100 * sum(PIPELINE_STEP_WEIGHTS[step] for step in set(self.completed_steps))
        if self.current_step in self.all_enabled_steps and self.current_step not in self.completed_steps:
            done += PIPELINE_STEP_WEIGHTS[self.current_step] * max(0, min(step_pct, 100))
        return min(98, done // total)

    def start(self, step: str, **_kw: Any) -> None:
        self.check_cancelled()
        self.current_step = step
        if self.debug:
            self._spend_at_start[step] = _spend_so_far()
        label = PIPELINE_STEP_LABELS.get(step, step)
        overall = self._report(step, 0, label)
        self._log("info", f"Step started: {label}", step, "step_started", overall_progress=overall)

    def progress(self, step: str, *, pct: int = 0, message: str = "", race_json: Any = None, **_kw: Any) -> None:
        self.check_cancelled()
        self.current_step = step
        self._keep(race_json)
        self.hand_off_if_due()
        label = message or PIPELINE_STEP_LABELS.get(step, step)
        overall = self._report(step, pct, label)
        bucket = max(0, min(10, int(pct) // 10))
        if self.debug and self._debug_buckets.get(step) != bucket:
            self._debug_buckets[step] = bucket
            self._log(
                "debug", f"Step progress {pct}%: {label}", step, "step_progress", step_progress=pct, overall_progress=overall
            )

    def complete(self, step: str, *, duration_ms: int = 0, race_json: Any = None, **_kw: Any) -> None:
        self._keep(race_json)
        if step not in self.completed_steps:
            self.completed_steps.append(step)
        self.hand_off_if_due()
        label = f"{PIPELINE_STEP_LABELS.get(step, step)} complete"
        overall = self._report(step, 100, label)
        spend: Dict[str, float] = {}
        if self.debug:
            before = self._spend_at_start.get(step, {})
            spend = {key: value - before.get(key, 0) for key, value in _spend_so_far().items()}
        self._log(
            "info",
            f"Step completed in {duration_ms}ms: {label}",
            step,
            "step_completed",
            duration_ms=duration_ms,
            overall_progress=overall,
            **spend,
        )
        self._leave(step)

    def skip(self, step: str, **_kw: Any) -> None:
        self._log("info", f"Step skipped: {step}", step, "step_skipped")
        self._leave(step)

    def on_log(self, level: str, message: str) -> None:
        self.hand_off_if_due()
        self.log_count += 1
        self._log(level, message, self.current_step, "agent_log")

    def check_cancelled(self, *, force: bool = False) -> None:
        if not self.queue_item_id:
            return
        if lease_lost(self.queue_item_id):
            raise AgentCancelled(f"Run {self.run_id or ''} for {self.race_id} lost its queue lease")
        now = time.monotonic()
        if not force and now - self._last_cancel_check < CANCEL_CHECK_INTERVAL_SECONDS:
            return
        self._last_cancel_check = now
        from pipeline_client.backend.firestore_logger import _get_db

        try:
            db = _get_db()
            if db is None:
                return
            doc = db.collection(FIRESTORE_QUEUE_COLLECTION).document(self.queue_item_id).get()
            status = (doc.to_dict() or {}).get("status") if doc.exists else "removed from the queue"
        except Exception as exc:
            logger.debug("Cancellation check failed for queue item %s: %s", self.queue_item_id, exc)
            return
        if status in ("cancelled", "removed from the queue"):
            raise AgentCancelled(f"Run {self.run_id or ''} for {self.race_id} was {status}")

    def hand_off_if_due(self) -> None:
        if time.time() > self.deadline_at:
            self.hand_off("the deadline passed")

    def hand_off(self, reason: str) -> None:
        """Raise ``HandoffTriggered`` when steps remain."""
        # Callbacks of tasks still unwinding from the first hand-off must not raise a second one.
        if self._handed_off or not self.run_id:
            return
        self.check_cancelled(force=True)
        remaining = self.remaining_steps
        if not remaining:
            return
        self._handed_off = True
        logger.warning("Handing off run %s during %s: %s. Remaining: %s", self.run_id, self.current_step, reason, remaining)
        if self.firestore:
            self.firestore.mark_handoff(duration_ms=self.elapsed_ms)
        raise HandoffTriggered(remaining, self._next_pass_options(remaining), self.checkpoint)

    def _next_pass_options(self, remaining: List[str]) -> Dict[str, Any]:
        from pipeline_client.agent.cost import _cost_ctx

        options = {
            **self.options,
            "enabled_steps": remaining,
            "all_enabled_steps": self.all_enabled_steps,
            "completed_steps": list(self.completed_steps),
            "is_continuation": True,
            "force_fresh": False,
        }
        options.pop("deadline_at", None)
        spent = _cost_ctx.get()
        if isinstance(spent, dict):
            earlier_s = float((self.options.get("prior_agent_metrics") or {}).get("duration_s", 0.0) or 0.0)
            options["prior_agent_metrics"] = {
                **json.loads(json.dumps(spent, default=str)),
                "duration_s": earlier_s + self.elapsed_ms / 1000,
            }
        return options

    def _keep(self, race_json: Any) -> None:
        if isinstance(race_json, dict):
            self.checkpoint = race_json

    def _leave(self, step: str) -> None:
        if self.current_step == step:
            self.current_step = None

    def _report(self, step: str, pct: int, message: str) -> int:
        overall = self.overall_progress(pct)
        if self.firestore:
            self.firestore.update_progress(
                overall,
                current_step=step,
                current_step_progress=pct,
                progress_message=message,
                remaining_steps=self.remaining_steps,
            )
        return overall

    def _log(self, level: str, message: str, step: Optional[str], event: str, **details: Any) -> None:
        if self.firestore:
            extra = {"event": event, "remaining_steps": self.remaining_steps, **details} if self.debug else None
            self.firestore.log(level, message, step=step, race_id=self.race_id, extra=extra)
