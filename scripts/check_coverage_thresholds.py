"""Enforce risk-based per-file coverage floors from a coverage.py JSON report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_THRESHOLDS = {
    "pipeline_client/worker.py": 37.0,
    "smartervote_mcp/app.py": 90.0,
    "smartervote_mcp/tools/catalog.py": 55.0,
    "smartervote_mcp/tools/planning.py": 80.0,
    "smartervote_mcp/tools/publish.py": 70.0,
    "smartervote_mcp/tools/queue.py": 85.0,
    "smartervote_mcp/tools/readiness.py": 90.0,
    "smartervote_mcp/tools/runs.py": 78.0,
    # Research agent: the largest modules, which the global --cov-fail-under can
    # otherwise let erode while smaller files stay green. Floors are the levels
    # measured on 2026-10-04 minus ~5 points of headroom for platform/branch
    # noise and concurrent work; ratchet them up as coverage grows.
    "pipeline_client/agent/agent.py": 92.0,
    "pipeline_client/agent/ballotpedia.py": 68.0,
    "pipeline_client/agent/context.py": 81.0,
    "pipeline_client/agent/cost.py": 94.0,
    "pipeline_client/agent/handlers/candidate.py": 76.0,
    "pipeline_client/agent/handlers/polls.py": 82.0,
    "pipeline_client/agent/handlers/race.py": 75.0,
    "pipeline_client/agent/handlers/roster.py": 86.0,
    "pipeline_client/agent/handlers/sources.py": 84.0,
    "pipeline_client/agent/images.py": 86.0,
    "pipeline_client/agent/llm.py": 91.0,
    "pipeline_client/agent/normalize.py": 87.0,
    "pipeline_client/agent/phases/discovery.py": 72.0,
    "pipeline_client/agent/phases/forecast.py": 81.0,
    "pipeline_client/agent/phases/forecast_facts.py": 88.0,
    "pipeline_client/agent/phases/forecast_guard.py": 86.0,
    "pipeline_client/agent/phases/forecast_panel.py": 85.0,
    "pipeline_client/agent/phases/issues.py": 54.0,
    "pipeline_client/agent/phases/update_run.py": 80.0,
    "pipeline_client/agent/review.py": 91.0,
    "pipeline_client/agent/review_cycle.py": 95.0,
    "pipeline_client/agent/review_grading.py": 91.0,
    "pipeline_client/agent/review_links.py": 90.0,
    "pipeline_client/agent/review_packet.py": 86.0,
    "pipeline_client/agent/review_quality.py": 85.0,
    "pipeline_client/agent/roster_adjudicator.py": 91.0,
    "pipeline_client/agent/roster_evidence.py": 78.0,
    "pipeline_client/agent/run_audit.py": 91.0,
    "pipeline_client/agent/search_cache.py": 91.0,
    "pipeline_client/agent/web_tools.py": 78.0,
}


def _normalized_files(report: dict) -> dict[str, dict]:
    return {name.replace("\\", "/"): data for name, data in report.get("files", {}).items()}


def check_report(report_path: Path, thresholds: dict[str, float]) -> list[str]:
    files = _normalized_files(json.loads(report_path.read_text(encoding="utf-8")))
    failures: list[str] = []
    for filename, minimum in thresholds.items():
        data = files.get(filename)
        if data is None:
            failures.append(f"{filename}: missing from coverage report")
            continue
        actual = float(data.get("summary", {}).get("percent_covered", 0.0))
        if actual < minimum:
            failures.append(f"{filename}: {actual:.1f}% is below {minimum:.1f}%")
        else:
            print(f"ok    {filename}: {actual:.1f}% >= {minimum:.1f}%")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("report", nargs="?", default="coverage.json", type=Path)
    args = parser.parse_args()
    failures = check_report(args.report, DEFAULT_THRESHOLDS)
    if failures:
        for failure in failures:
            print(f"FAIL  {failure}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
