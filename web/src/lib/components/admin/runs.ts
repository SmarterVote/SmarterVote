import type { QueueItem } from "$lib/services/pipelineApiService";
import type { PipelineRunRecord, RunHistoryItem, RunInfo } from "$lib/types";

/** Totals the server adds when it collapses a continuation chain into one row. */
export type RunMetricFields = RunHistoryItem & {
  estimated_usd?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  invocation_run_ids?: string[];
};

export function isActiveStatus(status: string | undefined): boolean {
  return status === "running" || status === "pending";
}

export function runRaceId(run: RunHistoryItem | QueueItem): string {
  if ("payload" in run)
    return (run.payload?.race_id as string) ?? run.run_id ?? "—";
  return run.race_id ?? "—";
}

export function modelLabel(run: RunHistoryItem): string {
  if (run.options?.research_model) return String(run.options.research_model);
  if (run.options?.cheap_mode === false) return "full";
  return "mini";
}

export function matchesRunSearch(run: RunHistoryItem, search: string): boolean {
  const query = search.toLowerCase();
  return [run.race_id, run.payload?.race_id as string, run.run_id].some(
    (value) => value?.toLowerCase().includes(query),
  );
}

function sumStepTokens(run: RunHistoryItem | RunInfo): {
  prompt: number;
  completion: number;
  total: number;
  cost: number;
} {
  let prompt = 0;
  let completion = 0;
  let cost = 0;
  if (run.steps) {
    for (const step of run.steps) {
      prompt += step.prompt_tokens ?? 0;
      completion += step.completion_tokens ?? 0;
      cost += step.estimated_usd ?? 0;
    }
  }
  return { prompt, completion, total: prompt + completion, cost };
}

/** Cost and usage for a run: the recorded metrics first, then its own step sums. */
export function getRunMetrics(
  run: RunHistoryItem | RunInfo,
  recordsByRunId: Map<string, PipelineRunRecord>,
) {
  const record = recordsByRunId.get(run.run_id);
  const stepSum = sumStepTokens(run);
  const runMetrics = run as RunMetricFields;

  const cost = record
    ? (record.cost_usd ?? record.estimated_usd)
    : stepSum.cost || runMetrics.estimated_usd || 0;
  const prompt = record
    ? record.prompt_tokens
    : stepSum.prompt || runMetrics.prompt_tokens || 0;
  const completion = record
    ? record.completion_tokens
    : stepSum.completion || runMetrics.completion_tokens || 0;
  const total = record
    ? record.total_tokens
    : stepSum.total || runMetrics.total_tokens || 0;
  const searches = record
    ? (record.search_calls ??
      (record.serper_calls ?? 0) + (record.searlo_calls ?? 0))
    : (run.search_calls ?? (run.serper_calls ?? 0) + (run.searlo_calls ?? 0));

  return { cost, prompt, completion, total, searches };
}
