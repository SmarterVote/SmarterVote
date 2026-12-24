"""Pipeline runs and what they cost."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any, Dict, List

from shared.run_status import ACTIVE_STATUSES
from smartervote_mcp import app
from smartervote_mcp.app import mcp, path_id


@mcp.tool(structured_output=False)
async def list_runs(limit: int = 50) -> Dict[str, Any]:
    """List recent pipeline runs."""
    return await app.races_api().get("/runs", params={"limit": limit})


@mcp.tool(structured_output=False)
async def list_active_runs() -> Dict[str, Any]:
    """List currently pending or running pipeline runs."""
    return await app.races_api().get("/runs/active")


@mcp.tool(structured_output=False)
async def get_run(run_id: str) -> Dict[str, Any]:
    """Fetch a pipeline run record."""
    return await app.races_api().get(f"/runs/{path_id(run_id, 'run_id')}")


@mcp.tool(structured_output=False)
async def get_run_logs(
    run_id: str,
    cursor: str | None = None,
    limit: int = 1000,
    since: int | None = None,
) -> Dict[str, Any]:
    """Fetch a bounded page of logs using the prior response's opaque cursor.

    ``since`` remains available for legacy callers, but cursor polling avoids
    repeatedly reading and billing the complete Firestore log collection.
    """
    params: Dict[str, Any] = {"limit": max(1, min(limit, 5000))}
    if cursor is not None:
        params["cursor"] = cursor
    elif since is not None:
        params["since"] = max(0, since)
    return await app.races_api().get(f"/runs/{path_id(run_id, 'run_id')}/logs", params=params)


@mcp.tool(structured_output=False)
async def get_run_diagnostics(run_id: str) -> Dict[str, Any]:
    """Return normalized diagnostics and health evidence for one pipeline run."""
    return await app.races_api().get(f"/runs/{path_id(run_id, 'run_id')}/diagnostics")


@mcp.tool(structured_output=False)
async def list_race_runs(race_id: str) -> Dict[str, Any]:
    """List stored run history for one race."""
    return await app.races_api().get(f"/api/races/{path_id(race_id)}/runs")


@mcp.tool(structured_output=False)
async def get_race_run(race_id: str, run_id: str) -> Dict[str, Any]:
    """Return one race-scoped run record."""
    return await app.races_api().get(f"/api/races/{path_id(race_id)}/runs/{path_id(run_id, 'run_id')}")


@mcp.tool(structured_output=False)
async def cancel_run(run_id: str) -> Dict[str, Any]:
    """Cancel an active pipeline run. Never deletes anything.

    Uses POST /runs/{run_id}/cancel, which returns 409 when the run already
    finished, so a stale cancel can never destroy a completed run's history.
    """
    return await app.races_api().post(f"/runs/{path_id(run_id, 'run_id')}/cancel")


@mcp.tool(structured_output=False)
async def delete_finished_run(run_id: str) -> Dict[str, Any]:
    """Permanently delete a FINISHED run record and its logs (destructive).

    Refuses active runs; use `cancel_run` for those. Deleted run history and
    logs cannot be recovered.
    """
    run = await app.races_api().get(f"/runs/{path_id(run_id, 'run_id')}")
    status = str((run or {}).get("status") or "")
    if status in ACTIVE_STATUSES:
        raise ValueError(f"Run {run_id} is still {status}; use cancel_run instead of deleting it")
    return await app.races_api().delete(f"/runs/{path_id(run_id, 'run_id')}")


@mcp.tool(structured_output=False)
async def get_pipeline_metrics(limit: int = 50) -> Dict[str, Any]:
    """Return recent pipeline cost/token records."""
    return await app.races_api().get("/pipeline/metrics", params={"limit": limit})


@mcp.tool(structured_output=False)
async def get_pipeline_metrics_summary() -> Dict[str, Any]:
    """Return aggregate pipeline cost stats."""
    return await app.races_api().get("/pipeline/metrics/summary")


@mcp.tool(structured_output=False)
async def get_gcp_pipeline_costs(days: int = 30) -> Dict[str, Any]:
    """Return infrastructure-side GCP pipeline costs for the requested lookback."""
    return await app.races_api().get("/pipeline/gcp-costs", params={"days": days})


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _run_cost_row(run_id: str, raw: Dict[str, Any], metric: Dict[str, Any]) -> Dict[str, Any]:
    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    agent_metrics = next(
        (m for m in (raw.get("agent_metrics"), payload.get("agent_metrics")) if m and isinstance(m, dict)), {}
    )
    sources = (metric, raw, agent_metrics)

    def first(field: str) -> Any:
        return next((source[field] for source in sources if source.get(field) is not None), None)

    def first_nonzero(*fields: str) -> Any:
        return next((source[field] for field in fields for source in sources if source.get(field)), None)

    model_breakdown = next((s["model_breakdown"] for s in sources if isinstance(s.get("model_breakdown"), dict)), {})

    def tokens(field: str) -> int:
        value = first(field)
        if value is not None:
            return int(_number(value))
        return sum(int(_number(stats.get(field))) for stats in model_breakdown.values() if isinstance(stats, dict))

    exact_cost = first("cost_usd")
    cost = _number(first("estimated_usd") if exact_cost is None else exact_cost)
    return {
        "run_id": run_id,
        "race_id": raw.get("race_id") or payload.get("race_id") or metric.get("race_id") or "",
        "status": raw.get("status") or "unknown",
        "cost": cost,
        "has_cost": cost > 0,
        "cost_source": first_nonzero("cost_source") or ("estimated" if exact_cost is None else "provider"),
        "model_breakdown": model_breakdown,
        "prompt_tokens": tokens("prompt_tokens"),
        "completion_tokens": tokens("completion_tokens"),
        "duration_s": first_nonzero("duration_s"),
        "continuation_count": raw.get("continuation_count") or 0,
        "search_calls": first_nonzero("search_calls", "serper_calls") or 0,
        "search_budget_blocked": first_nonzero("search_budget_blocked") or 0,
        "token_budget_nudges": first_nonzero("token_budget_nudges") or 0,
    }


@mcp.tool(structured_output=False)
async def summarize_run_costs(run_ids: List[str]) -> Dict[str, Any]:
    """Aggregate cost, token, and status data across many pipeline run IDs in one call.

    Prefers normalized provider-backed pipeline metric records, then falls back
    to raw run fields or nested payload.agent_metrics estimates. Returns one row
    per run plus rolled-up status counts, failed/active IDs, and batch totals.

    Useful for auditing a batch of pipeline runs (e.g. tracking progress and spend across a
    multi-race repair effort) without manually calling get_run once per run and hand-
    aggregating the JSON into a scratch file. A run ID that no longer exists is reported
    with status "missing" rather than raising, so one bad ID doesn't abort the whole batch.
    """
    client = app.races_api()
    rows: List[Dict[str, Any]] = []
    metric_records: Dict[str, Dict[str, Any]] = {}
    try:
        metrics_response = await client.get("/pipeline/metrics", params={"limit": 500})
        if isinstance(metrics_response, dict):
            metric_records = {
                str(record.get("run_id")): record
                for record in metrics_response.get("records", [])
                if isinstance(record, dict) and record.get("run_id")
            }
    except Exception:
        metric_records = {}

    for run_id in run_ids:
        try:
            raw = await client.get(f"/runs/{path_id(run_id, 'run_id')}")
        except Exception:
            raw = None
        if isinstance(raw, dict):
            rows.append(_run_cost_row(run_id, raw, metric_records.get(run_id, {})))
        else:
            rows.append({"run_id": run_id, "status": "missing"})

    return {
        "rows": rows,
        "status_counts": dict(Counter(row["status"] for row in rows)),
        "failed_run_ids": [row["run_id"] for row in rows if row["status"] == "failed"],
        "active_run_ids": [row["run_id"] for row in rows if row["status"] in ACTIVE_STATUSES],
        "totals": {
            "cost": sum(row.get("cost", 0.0) for row in rows),
            "prompt_tokens": sum(row.get("prompt_tokens", 0) for row in rows),
            "completion_tokens": sum(row.get("completion_tokens", 0) for row in rows),
            "run_count": len(run_ids),
        },
    }


@mcp.tool(structured_output=False)
async def sleep(seconds: float) -> Dict[str, Any]:
    """Pause execution for the given number of seconds (max 300).

    Useful for waiting between polling operations, rate-limiting retries, or giving the pipeline
    time to process before checking results.
    """
    clamped = min(max(0, seconds), 300)
    await asyncio.sleep(clamped)
    return {"slept_seconds": clamped}
