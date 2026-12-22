"""Runs the research agent for one race and saves the result as a draft."""

import json
import logging
import math
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Set

from pipeline_client.backend.handlers.progress import AgentCancelled, HandoffTriggered, RunTracker
from shared.config import GCS_DRAFTS_PREFIX, GCS_RACES_PREFIX, GCS_RETIRED_PREFIX, local_paths
from shared.pipeline_config import DEFAULT_UPDATE_PIPELINE_STEPS, FULL_PIPELINE_STEPS, PIPELINE_STEP_IDS, REVIEW_PROVIDERS

__all__ = ["AgentCancelled", "AgentHandler", "HandoffTriggered"]

logger = logging.getLogger("pipeline")

_PLACEHOLDER_CANDIDATE_NAMES = {"", "unknown", "tbd", "to be determined", "n/a", "na", "none"}


def _candidate_name(candidate: Any) -> str:
    if not isinstance(candidate, dict):
        return ""
    return str(candidate.get("name") or "").strip()


def _is_placeholder_candidate_name(name: str) -> bool:
    return name.strip().lower() in _PLACEHOLDER_CANDIDATE_NAMES


def _known_steps(steps: List[str]) -> List[str]:
    return [step for step in steps if step in PIPELINE_STEP_IDS]


class AgentHandler:
    def _get_storage_client(self):
        from pipeline_client.backend.gcs_client import get_gcs_client

        return get_gcs_client()

    async def handle(self, payload: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
        """Research ``payload["race_id"]`` and save the draft.

        Raises ``HandoffTriggered`` when steps remain for another pass. Choices that later passes must repeat, such as
        the resolved steps, are written back to ``options``.
        """
        from pipeline_client.agent.agent import run_agent
        from pipeline_client.agent.cost import TokenBudgetExceeded, record_retry_metric
        from pipeline_client.agent.phases import PipelineWorkRemaining
        from pipeline_client.agent.run_budget import RunBudget, RunBudgetExceeded

        race_id = payload.get("race_id")
        if not race_id:
            raise ValueError("AgentHandler: Missing 'race_id' in payload")
        cheap_mode = options.get("cheap_mode", True)
        logger.info("Agent: researching race %s (cheap_mode=%s)", race_id, cheap_mode)

        # A checkpoint wins over force_fresh, or a fresh run would start over after every hand-off.
        if isinstance(payload.get("existing_data"), dict):
            existing_data = payload["existing_data"]
        elif options.get("force_fresh"):
            existing_data = {}
        else:
            existing_data = await self._load_baseline(race_id, baseline_source=options.get("baseline_source", "latest"))

        if options.get("enabled_steps"):
            enabled_steps = _known_steps(options["enabled_steps"])
        elif existing_data:
            enabled_steps = options["enabled_steps"] = list(DEFAULT_UPDATE_PIPELINE_STEPS)
        else:
            enabled_steps = list(FULL_PIPELINE_STEPS)
        all_enabled_steps = _known_steps(options.get("all_enabled_steps") or [])
        if not all_enabled_steps:
            all_enabled_steps = list(FULL_PIPELINE_STEPS if options.get("is_continuation") else enabled_steps)

        baseline_names = options.get("verified_baseline_candidate_names")
        if not isinstance(baseline_names, list):
            baseline_names = [_candidate_name(candidate) for candidate in existing_data.get("candidates", [])]
        baseline_names = {str(name).strip().casefold() for name in baseline_names if str(name).strip()}
        options["verified_baseline_candidate_names"] = sorted(baseline_names)

        deadline_at = options.get("deadline_at", math.inf)
        tracker = RunTracker(
            race_id,
            options,
            enabled_steps=enabled_steps,
            all_enabled_steps=all_enabled_steps,
            deadline_at=deadline_at,
            checkpoint=existing_data,
        )
        try:
            race_json = await run_agent(
                race_id,
                on_log=tracker.on_log,
                cheap_mode=cheap_mode,
                existing_data=existing_data,
                research_model=options.get("research_model"),
                review_models={provider: options.get(f"{provider}_model") for provider in REVIEW_PROVIDERS},
                model_profile=options.get("model_profile"),
                model_overrides=options.get("model_overrides"),
                review_providers=options.get("review_providers"),
                enabled_steps=enabled_steps,
                step_tracker=tracker.callbacks,
                max_candidates=options.get("max_candidates"),
                target_no_info=options.get("target_no_info", False),
                candidate_names=options.get("candidate_names"),
                goal=options.get("goal"),
                allow_fast_no_change=bool(options.get("allow_fast_no_change")),
                resume_partial=bool(options.get("is_continuation") or options.get("resume_partial")),
                continue_incomplete_work=True,
                reject_empty_candidates=True,
                prior_agent_metrics=options.get("prior_agent_metrics"),
                run_budget=RunBudget(
                    deadline_at=deadline_at,
                    checkpoint_buffer_seconds=float(options.get("checkpoint_buffer_seconds", 15.0)),
                ),
            )
        except TokenBudgetExceeded:
            raise  # another pass would start with the same totals and fail again
        except RunBudgetExceeded as exc:
            record_retry_metric("deadline_exits")
            tracker.hand_off(str(exc))
            raise
        except PipelineWorkRemaining as exc:
            tracker.hand_off(str(exc))
            raise

        try:
            draft_path = await self._save_draft(race_id, race_json, verified_baseline_candidate_names=baseline_names)
        except Exception as exc:
            # ``run_agent`` has closed its cost context, so the spend travels on the exception.
            if isinstance(race_json.get("agent_metrics"), dict):
                exc.pipeline_agent_metrics = dict(race_json["agent_metrics"])
            raise
        duration_ms = tracker.elapsed_ms
        logger.info("Agent: saved draft %s to %s in %dms", race_id, draft_path, duration_ms)

        await self._record_metrics(tracker.run_id or f"{race_id}-{int(tracker.started)}", race_id, race_json, cheap_mode)
        run_health = race_json.get("run_health")
        if tracker.firestore:
            # Recorded as soon as the draft is safe: a worker that dies after this is not paid to run it again.
            tracker.firestore.mark_completed(duration_ms=duration_ms, run_health=run_health)
        return {
            "race_id": race_id,
            "race_json": race_json,
            "draft_path": str(draft_path),
            "duration_ms": duration_ms,
            "agent_log_count": tracker.log_count,
            "status": "draft",
            "run_health": run_health,
        }

    async def _record_metrics(self, run_id: str, race_id: str, race_json: Dict[str, Any], cheap_mode: Any) -> None:
        from pipeline_client.backend.pipeline_metrics import get_pipeline_metrics_store

        metrics = race_json.get("agent_metrics")
        try:
            await get_pipeline_metrics_store().record_run(
                run_id,
                race_id,
                metrics,
                "completed",
                candidate_count=len(race_json.get("candidates") or []),
                cheap_mode=bool(cheap_mode),
                serper_calls=metrics.get("serper_calls", 0) if isinstance(metrics, dict) else 0,
            )
        except Exception:
            logger.warning("Failed to record pipeline metrics", exc_info=True)

    async def _save_draft(
        self,
        race_id: str,
        race_json: Dict[str, Any],
        *,
        verified_baseline_candidate_names: Set[str] | None = None,
    ) -> Path:
        """Write RaceJSON to drafts/, retiring the previous active draft if present."""
        drafts_dir = local_paths.drafts_dir
        drafts_dir.mkdir(parents=True, exist_ok=True)

        output_path = drafts_dir / f"{race_id}.json"

        candidates = race_json.get("candidates")
        if not isinstance(candidates, list) or len(candidates) == 0:
            raise ValueError(
                f"Refusing to save draft '{race_id}': 'candidates' is missing or empty. "
                f"Top-level keys present: {list(race_json.keys())}. "
                "This usually means the LLM returned a partial object. Re-queue the race."
            )
        candidate_names = [_candidate_name(candidate) for candidate in candidates]
        if all(_is_placeholder_candidate_name(name) for name in candidate_names):
            raise ValueError(
                f"Refusing to save draft '{race_id}': all candidate names are placeholders: {candidate_names}. "
                "Re-queue the race with candidate_names or inspect discovery output."
            )
        from pipeline_client.agent.handlers import _qualifying_candidate_addition_sources, _roster_source_rejection_summary
        from shared.run_health import RunFailureReason, compute_run_health_verdict, record_step_failure

        baseline_names = {name.casefold() for name in (verified_baseline_candidate_names or set())}
        unsupported_additions: List[str] = []
        for candidate in candidates:
            name = _candidate_name(candidate)
            if not name or name.casefold() in baseline_names:
                continue
            raw_sources = candidate.get("roster_sources") if isinstance(candidate, dict) else None
            sources = _qualifying_candidate_addition_sources(
                raw_sources,
                candidate_name=name,
                race_id=race_id,
            )
            if not sources:
                detail = _roster_source_rejection_summary(raw_sources, candidate_name=name, race_id=race_id)
                unsupported_additions.append(f"{name} ({detail})")
            elif isinstance(candidate, dict):
                candidate["roster_sources"] = sources
        if unsupported_additions:
            # Refusing the save would throw away every other paid step; the recorded failure marks the run unhealthy.
            dropped = {name.split(" (")[0] for name in unsupported_additions}
            kept = [candidate for candidate in candidates if _candidate_name(candidate) not in dropped]
            detail = f"dropped unevidenced new candidate(s): {'; '.join(unsupported_additions)}"
            if not kept:
                raise ValueError(
                    f"Refusing to save draft '{race_id}': new candidate(s) lack qualifying current-cycle "
                    f"exact-contest evidence: {'; '.join(unsupported_additions)}."
                )
            race_json["candidates"] = kept
            candidates = kept
            logger.warning("Draft '%s': %s", race_id, detail)
            record_step_failure(race_json, "discovery", RunFailureReason.ROSTER_VERIFICATION_FAILED, detail)
            validation = race_json.get("validation_grade")
            verdict = compute_run_health_verdict(
                race_json,
                should_review=isinstance(validation, dict),
                validation_grade=validation if isinstance(validation, dict) else None,
            )
            race_json["run_health"] = verdict.model_dump(mode="json")

        json_str = json.dumps(race_json, indent=2, default=str)

        tmp_path = output_path.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            f.write(json_str)

        if output_path.exists():
            self._archive_local_version(output_path, race_id, source="draft")
        tmp_path.replace(output_path)

        await self._archive_gcs_version(race_id, src_prefix=GCS_DRAFTS_PREFIX, source="draft")
        await self._upload_to_gcs(race_id, json_str, prefix=GCS_DRAFTS_PREFIX)

        return output_path

    def _retired_blob_name(self, race_id: str, source: str) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return f"{GCS_RETIRED_PREFIX}/{race_id}/{stamp}-{source}.json"

    def _archive_local_version(self, source_path: Path, race_id: str, *, source: str) -> Path:
        retired_dir = local_paths.retired_dir / race_id
        retired_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        retired_path = retired_dir / f"{stamp}-{source}.json"
        shutil.copy2(source_path, retired_path)
        return retired_path

    async def _archive_gcs_version(self, race_id: str, *, src_prefix: str, source: str) -> bool:
        """Copy an active GCS object into retired/ if it exists."""
        from pipeline_client.backend.settings import settings

        gcs_bucket = settings.gcs_bucket
        if not gcs_bucket:
            return False

        try:
            client = self._get_storage_client()
            if client is None:
                return False
            bucket = client.bucket(gcs_bucket)
            src_blob = bucket.blob(f"{src_prefix}/{race_id}.json")
            if not src_blob.exists():
                return False

            retired_blob = bucket.blob(self._retired_blob_name(race_id, source))
            bucket.copy_blob(src_blob, bucket, retired_blob.name)
            logger.info(
                "Archived %s from GCS %s/ to gs://%s/%s",
                race_id,
                src_prefix,
                gcs_bucket,
                retired_blob.name,
            )
            return True
        except Exception as e:
            logger.warning("Failed to archive %s from GCS %s/: %s", race_id, src_prefix, e)
        return False

    async def _upload_to_gcs(self, race_id: str, json_str: str, prefix: str = "drafts") -> None:
        """Upload when a bucket is configured. Failure raises: a draft that never reached GCS is not a success."""
        from pipeline_client.backend.settings import settings

        gcs_bucket = settings.gcs_bucket
        if not gcs_bucket:
            return

        client = self._get_storage_client()
        if client is None:
            raise RuntimeError(
                f"GCS bucket '{gcs_bucket}' is configured but no storage client is available; draft not uploaded"
            )
        try:
            bucket = client.bucket(gcs_bucket)
            blob = bucket.blob(f"{prefix}/{race_id}.json")
            blob.upload_from_string(json_str, content_type="application/json")
        except Exception as e:
            raise RuntimeError(f"Failed to upload {race_id} to GCS {prefix}/: {e}") from e
        logger.info(f"Uploaded {race_id} to GCS: gs://{gcs_bucket}/{prefix}/{race_id}.json")

    async def _load_existing_from_gcs(self, race_id: str, *, baseline_source: str = "latest") -> Dict[str, Any] | None:
        """Load the draft, then the published race (``latest``), or only the published race (``published``).

        None when no bucket is configured or the race does not exist. Storage errors raise: read as "not found" they
        would turn an update into a full fresh run.
        """
        from pipeline_client.backend.settings import settings

        gcs_bucket = settings.gcs_bucket
        if not gcs_bucket:
            return None

        client = self._get_storage_client()
        if client is None:
            raise RuntimeError(f"GCS bucket '{gcs_bucket}' is configured but no storage client is available")
        try:
            bucket = client.bucket(gcs_bucket)

            prefixes = (GCS_RACES_PREFIX,) if baseline_source == "published" else (GCS_DRAFTS_PREFIX, GCS_RACES_PREFIX)
            for prefix in prefixes:
                blob = bucket.blob(f"{prefix}/{race_id}.json")
                if not blob.exists():
                    continue
                data = json.loads(blob.download_as_text())
                if not isinstance(data, dict) or not isinstance(data.get("candidates"), list) or len(data["candidates"]) == 0:
                    keys = list(data.keys()) if isinstance(data, dict) else type(data).__name__
                    logger.warning(f"Existing GCS file {prefix}/{race_id} has no candidates (keys: {keys}) — skipping")
                    continue
                logger.info(f"Loaded existing {race_id} from GCS {prefix}/ for update mode")
                return data

            return None
        except Exception as e:
            raise RuntimeError(f"Failed to load existing {race_id} from GCS: {e}") from e

    async def _load_baseline(self, race_id: str, *, baseline_source: str = "latest") -> Dict[str, Any]:
        """The race to update, or an empty dict for a fresh run.

        Local files count only without a bucket: beside one they may be stale. Never None, which would make
        ``run_agent`` read them itself.
        """
        from pipeline_client.backend.settings import settings

        data = await self._load_existing_from_gcs(race_id, baseline_source=baseline_source)
        if data is not None or settings.gcs_bucket:
            return data or {}

        from pipeline_client.agent.agent import _load_existing

        return _load_existing(race_id, baseline_source=baseline_source) or {}
