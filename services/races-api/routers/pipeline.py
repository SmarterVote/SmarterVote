"""Pipeline and infrastructure cost metrics endpoints."""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import firestore_helpers
import gcp_costs
from auth import verify_token
from fastapi import APIRouter, Depends, HTTPException
from ttl_cache import TTLCache

from shared.config import FIRESTORE_METRICS_COLLECTION, FIRESTORE_RUNS_COLLECTION
from shared.model_catalog import normalize_profile_name
from shared.pipeline_config import PIPELINE_STEP_ORDER
from shared.run_status import coerce_datetime

router = APIRouter()


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _workflow_name(options: Dict[str, Any]) -> str:
    steps = options.get("all_enabled_steps") or options.get("enabled_steps")
    if not isinstance(steps, list) or not steps:
        return "unknown"
    normalized = {str(step) for step in steps}
    if normalized == set(PIPELINE_STEP_ORDER):
        return "full"
    if normalized == {"discovery"}:
        return "discovery"
    if "issues" in normalized:
        return "issues"
    core = {"discovery", "images", "polling", "forecast", "voter_resources"}
    if normalized.issubset(core) and "discovery" in normalized:
        return "refresh_core"
    return "targeted"


def _merge_run_metric(run_record: Dict[str, Any], metric_record: Dict[str, Any]) -> Dict[str, Any]:
    """Prefer metric costs while retaining what only the run knows."""
    merged = {**run_record, **metric_record}
    for field in ("race_id", "enabled_steps", "workflow", "model_profile", "cheap_mode", "candidate_count"):
        value = run_record.get(field)
        if value not in (None, "", [], {}):
            merged[field] = value
    for field in ("serper_calls", "duration_s", "continuation_count", "search_budget_blocked", "token_budget_nudges"):
        if run_record.get(field) and not merged.get(field):
            merged[field] = run_record[field]
    return merged


def _resolved_model_profile(options: Dict[str, Any], agent_metrics: Dict[str, Any]) -> Optional[str]:
    """The profile a run used, under its current name.

    Runs that took the default name it only in ``agent_metrics``, and old records carry retired names.
    """
    raw = options.get("model_profile") or agent_metrics.get("model_profile")
    if not raw:
        return None
    try:
        return normalize_profile_name(str(raw))
    except ValueError:
        return str(raw)


def _normalize_pipeline_run(raw: Dict[str, Any], fallback_run_id: str) -> Dict[str, Any]:
    """Project heterogeneous pipeline_runs docs into a stable dashboard schema."""
    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    if isinstance(raw.get("options"), dict):
        options = raw["options"]
    elif isinstance(payload.get("options"), dict):
        options = payload["options"]
    else:
        options = {}
    if isinstance(raw.get("agent_metrics"), dict):
        agent_metrics = raw["agent_metrics"]
    elif isinstance(payload.get("agent_metrics"), dict):
        agent_metrics = payload["agent_metrics"]
    else:
        agent_metrics = {}

    race_id = raw.get("race_id") or payload.get("race_id") or ""
    run_id = raw.get("run_id") or fallback_run_id
    status = raw.get("status") or "unknown"
    timestamp = raw.get("activity_at") or raw.get("timestamp") or raw.get("completed_at") or raw.get("started_at")

    cheap_mode = raw.get("cheap_mode")
    if cheap_mode is None:
        cheap_mode = options.get("cheap_mode")

    model_breakdown = raw.get("model_breakdown")
    if not isinstance(model_breakdown, dict):
        model_breakdown = agent_metrics.get("model_breakdown")
    if not isinstance(model_breakdown, dict):
        model_breakdown = {}

    model = (
        raw.get("model")
        or agent_metrics.get("model")
        or options.get("research_model")
        or options.get("claude_model")
        or options.get("gemini_model")
        or options.get("grok_model")
        or options.get("minimax_model")
        or ""
    )

    total_tokens = _as_int(raw.get("total_tokens"), _as_int(agent_metrics.get("total_tokens"), 0))
    prompt_tokens = _as_int(raw.get("prompt_tokens"), _as_int(agent_metrics.get("prompt_tokens"), 0))
    completion_tokens = _as_int(raw.get("completion_tokens"), _as_int(agent_metrics.get("completion_tokens"), 0))
    serper_calls = _as_int(raw.get("serper_calls"), _as_int(agent_metrics.get("serper_calls"), 0))
    searlo_calls = _as_int(raw.get("searlo_calls"), _as_int(agent_metrics.get("searlo_calls"), 0))

    estimated_usd = _as_float(
        raw.get("estimated_usd"),
        _as_float(raw.get("cost_usd"), _as_float(agent_metrics.get("estimated_usd"), 0.0)),
    )
    raw_cost_usd = raw.get("cost_usd")
    if raw_cost_usd is None:
        raw_cost_usd = agent_metrics.get("cost_usd")
    cost_usd = _as_float(raw_cost_usd) if raw_cost_usd is not None else None
    raw_llm_cost_usd = raw.get("llm_cost_usd")
    if raw_llm_cost_usd is None:
        raw_llm_cost_usd = agent_metrics.get("llm_cost_usd")
    llm_cost_usd = _as_float(raw_llm_cost_usd) if raw_llm_cost_usd is not None else None
    search_cost_usd = _as_float(
        raw.get("search_cost_usd"),
        _as_float(agent_metrics.get("search_cost_usd"), serper_calls * 0.001),
    )
    cost_source = raw.get("cost_source") or agent_metrics.get("cost_source")
    if cost_source not in {"provider", "estimated"}:
        cost_source = "provider" if cost_usd is not None else "estimated"

    candidate_count = _as_int(raw.get("candidate_count"), 0)
    if candidate_count <= 0 and isinstance(payload.get("candidates"), list):
        candidate_count = len(payload.get("candidates") or [])

    duration_s = _as_float(raw.get("logical_duration_ms"), 0.0) / 1000.0
    if duration_s <= 0:
        duration_s = _as_float(raw.get("duration_s"), 0.0)
    if duration_s <= 0:
        duration_ms = _as_float(raw.get("duration_ms"), 0.0)
        if duration_ms > 0:
            duration_s = round(duration_ms / 1000.0, 2)

    workflow_steps = options.get("all_enabled_steps") or options.get("enabled_steps")

    return {
        "run_id": run_id,
        "race_id": race_id,
        "status": status,
        "timestamp": timestamp,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "estimated_usd": round(estimated_usd, 6),
        "llm_cost_usd": llm_cost_usd,
        "search_cost_usd": search_cost_usd,
        "cost_usd": cost_usd,
        "cost_source": cost_source,
        "model_breakdown": model_breakdown,
        "duration_s": duration_s,
        "segment_duration_s": _as_float(
            raw.get("segment_duration_s"),
            _as_float(agent_metrics.get("segment_duration_s"), 0.0),
        ),
        "continuation_count": _as_int(raw.get("continuation_count"), 0),
        "candidate_count": candidate_count,
        "cheap_mode": cheap_mode,
        "serper_calls": serper_calls,
        "searlo_calls": searlo_calls,
        "search_calls": _as_int(
            raw.get("search_calls"), _as_int(agent_metrics.get("search_calls"), serper_calls + searlo_calls)
        ),
        "search_budget_blocked": _as_int(
            raw.get("search_budget_blocked"),
            _as_int(agent_metrics.get("search_budget_blocked"), 0),
        ),
        "token_budget_nudges": _as_int(
            raw.get("token_budget_nudges"),
            _as_int(agent_metrics.get("token_budget_nudges"), 0),
        ),
        "model_profile": _resolved_model_profile(options, agent_metrics),
        "enabled_steps": workflow_steps if isinstance(workflow_steps, list) else None,
        "workflow": str(raw.get("workflow") or _workflow_name(options)),
    }


def _recorded_at(record: Dict[str, Any]) -> datetime:
    return coerce_datetime(record.get("timestamp")) or datetime.min.replace(tzinfo=timezone.utc)


def _compute_metrics_summary(records: list[Dict[str, Any]]) -> Dict[str, Any]:
    def cost(rows: list[Dict[str, Any]]) -> float:
        return sum(_as_float(row.get("cost_usd"), _as_float(row.get("estimated_usd"))) for row in rows)

    def average(rows: list[Dict[str, Any]]) -> float:
        return cost(rows) / len(rows) if rows else 0.0

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    completed = [row for row in records if row.get("status") == "completed"]
    recent = [row for row in records if _recorded_at(row) > cutoff]
    cheap = [row for row in records if row.get("cheap_mode") is True]
    full = [row for row in records if row.get("cheap_mode") is False]
    # Runs that never recorded a candidate count must not inflate the cost per candidate.
    counted = [row for row in records if _as_int(row.get("candidate_count")) > 0]
    candidates = sum(_as_int(row.get("candidate_count")) for row in counted)
    return {
        "total_runs": len(records),
        "total_usd": round(cost(records), 4),
        "avg_usd": round(average(records), 4),
        "recent_30d_usd": round(cost(recent), 4),
        "success_rate": round(len(completed) / len(records), 4) if records else 0.0,
        "cheap_runs": len(cheap),
        "avg_cheap_usd": round(average(cheap), 4),
        "full_runs": len(full),
        "avg_full_usd": round(average(full), 4),
        "avg_usd_per_candidate": round(cost(counted) / candidates, 6) if candidates else 0.0,
        "runs_with_candidate_count": len(counted),
    }


_MAX_SUMMARY_RECORDS = 5000
_cost_cache = TTLCache(60)


def _read_records(query: Any) -> Dict[str, Dict[str, Any]] | None:
    """Normalized records by run ID, or None when the query fails."""
    try:
        docs = [(firestore_helpers._doc_to_plain(doc), doc.id) for doc in query.stream()]
    except Exception as exc:
        logging.warning("Failed to load pipeline cost records: %s", exc)
        return None
    records = [_normalize_pipeline_run(plain, doc_id) for plain, doc_id in docs if plain is not None]
    return {str(record["run_id"]): record for record in records}


def _load_cost_records(db: Any, newest: int | None = None, since: datetime | None = None) -> list[Dict[str, Any]]:
    """Runs joined with their metric records: the ``newest`` ones, those ``since`` a time, or all."""
    metrics = db.collection(FIRESTORE_METRICS_COLLECTION)
    runs = db.collection(FIRESTORE_RUNS_COLLECTION)
    if since is not None:
        metrics = metrics.where("timestamp", ">=", since.isoformat())
        runs = runs.where("activity_at", ">=", since)
    if newest is not None or since is not None:
        # Skipped for a full read: ordering would drop legacy runs that have no ``activity_at``.
        runs = runs.order_by("activity_at", direction="DESCENDING")
    limit = newest or _MAX_SUMMARY_RECORDS
    metric_records = _read_records(metrics.order_by("timestamp", direction="DESCENDING").limit(limit))
    run_records = _read_records(runs.limit(limit))
    if metric_records is None and run_records is None:
        raise HTTPException(status_code=503, detail="Pipeline metrics storage is temporarily unavailable")
    metric_records, run_records = metric_records or {}, run_records or {}
    return [
        _merge_run_metric(run_records.get(run_id, {}), metric_records.get(run_id, {}))
        for run_id in {**run_records, **metric_records}
    ]


def recent_cost_records(db: Any, hours: int | None = None) -> list[Dict[str, Any]]:
    """Cost records for the last ``hours``, or for all time; cached for a minute."""
    since = datetime.now(timezone.utc) - timedelta(hours=hours) if hours else None
    return _cost_cache.get_or_load(hours, lambda: _load_cost_records(db, since=since))


@router.get("/pipeline/metrics", dependencies=[Depends(verify_token)])
def get_pipeline_metrics(limit: int = 50) -> Dict[str, Any]:
    """Return recent pipeline run records with token usage and cost data, newest first."""
    limit = max(1, min(limit, 500))
    records = _load_cost_records(firestore_helpers._get_fs(), newest=limit)
    records.sort(key=_recorded_at, reverse=True)
    return {"records": records[:limit], "count": len(records[:limit])}


@router.get("/pipeline/metrics/summary", dependencies=[Depends(verify_token)])
def get_pipeline_metrics_summary(hours: Optional[int] = None) -> Dict[str, Any]:
    """Return aggregate pipeline cost stats."""
    window = hours if hours and hours > 0 else None
    return _compute_metrics_summary(recent_cost_records(firestore_helpers._get_fs(), window))


@router.get("/pipeline/gcp-costs", dependencies=[Depends(verify_token)])
def get_gcp_costs(days: int = 30) -> Dict[str, Any]:
    """Return GCP spend by service, or ``{"configured": false, ...}`` before the billing export has data."""
    return gcp_costs.get_gcp_costs(days)
