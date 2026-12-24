<script lang="ts">
  import { getStatusClass } from "$lib/utils/pipelineUtils";
  import type { PipelineRunRecord, RunHistoryItem } from "$lib/types";
  import {
    formatMs,
    formatTokens,
    formatUsd,
    shortModel,
    timeAgo,
  } from "./format";
  import {
    getRunMetrics,
    matchesRunSearch,
    modelLabel,
    runRaceId,
  } from "./runs";

  /** Finished runs, newest first. */
  export let runs: RunHistoryItem[];
  /** Every loaded run; the model filter lists models from active ones too. */
  export let allRuns: RunHistoryItem[];
  export let metricsByRunId: Map<string, PipelineRunRecord>;
  export let onOpen: (
    runId: string,
    raceId: string,
    opener: EventTarget | null,
  ) => void;
  /** Bound out: the search also narrows the active list. */
  export let searchQuery = "";
  /** Bound out: the parent loads more history while a filter is on. */
  export let filtersActive = false;

  let statusFilter = "all";
  let modeFilter: "all" | "cheap" | "full" = "all";
  let modelFilter = "all";

  $: filtersActive =
    searchQuery.trim() !== "" ||
    statusFilter !== "all" ||
    modeFilter !== "all" ||
    modelFilter !== "all";

  $: uniqueModels = (() => {
    const models = new Set<string>();
    for (const r of allRuns) {
      const model = r.options?.research_model;
      if (model) models.add(model);
    }
    return Array.from(models).sort();
  })();

  $: filteredRuns = runs.filter((r) => {
    if (!matchesRunSearch(r, searchQuery)) return false;
    if (statusFilter !== "all" && r.status !== statusFilter) {
      return false;
    }
    if (modeFilter !== "all") {
      const isCheap = r.options?.cheap_mode !== false;
      if (modeFilter === "cheap" && !isCheap) return false;
      if (modeFilter === "full" && isCheap) return false;
    }
    if (modelFilter !== "all") {
      if (r.options?.research_model !== modelFilter) return false;
    }
    return true;
  });

  $: aggregations = (() => {
    let totalCost = 0;
    let totalDurationMs = 0;
    let durationCount = 0;
    let totalTokens = 0;
    let totalSearches = 0;

    for (const r of filteredRuns) {
      const m = getRunMetrics(r, metricsByRunId);
      totalCost += m.cost;
      totalTokens += m.total;
      totalSearches += m.searches;
      if (r.duration_ms) {
        totalDurationMs += r.duration_ms;
        durationCount++;
      }
    }

    return {
      cost: totalCost,
      avgDurationMs: durationCount > 0 ? totalDurationMs / durationCount : 0,
      tokens: totalTokens,
      searches: totalSearches,
    };
  })();
</script>

<section class="space-y-4">
  <div class="flex items-center justify-between">
    <h3
      class="text-xs font-semibold uppercase tracking-wider text-content-muted"
    >
      History ({filteredRuns.length})
    </h3>
  </div>

  <!-- Runs Filters -->
  <div
    class="flex items-center gap-3 flex-wrap bg-surface-alt p-3 rounded-lg border border-stroke text-sm"
  >
    <div class="flex-1 min-w-[200px]">
      <input
        type="search"
        aria-label="Filter run history by race ID or run ID"
        bind:value={searchQuery}
        placeholder="Filter history by Race ID or Run ID..."
        class="w-full px-3 py-1.5 text-xs border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500"
      />
    </div>

    <!-- Status Dropdown -->
    <select
      aria-label="Filter run history by status"
      bind:value={statusFilter}
      class="px-2.5 py-1.5 text-xs border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500"
    >
      <option value="all">All Statuses</option>
      <option value="completed">Completed</option>
      <option value="failed">Failed</option>
      <option value="cancelled">Cancelled</option>
    </select>

    <!-- Mode Dropdown -->
    <select
      aria-label="Filter run history by mode"
      bind:value={modeFilter}
      class="px-2.5 py-1.5 text-xs border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500"
    >
      <option value="all">All Modes</option>
      <option value="cheap">Cheap Mode (Mini)</option>
      <option value="full">Full Mode (Quality)</option>
    </select>

    <!-- Model Name Dropdown -->
    {#if uniqueModels.length > 0}
      <select
        aria-label="Filter run history by model"
        bind:value={modelFilter}
        class="px-2.5 py-1.5 text-xs border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500 font-mono"
      >
        <option value="all">All Models</option>
        {#each uniqueModels as model}
          <option value={model}>{shortModel(model)}</option>
        {/each}
      </select>
    {/if}
  </div>

  <!-- Aggregations Bar -->
  {#if filteredRuns.length > 0}
    <div
      class="grid grid-cols-2 md:grid-cols-4 gap-4 p-3 bg-surface border border-stroke rounded-lg text-xs"
    >
      <div>
        <span class="text-content-faint block">Matched Cost:</span>
        <span class="font-bold text-content text-sm">
          {formatUsd(aggregations.cost)}
        </span>
      </div>
      <div>
        <span class="text-content-faint block">Avg Duration:</span>
        <span class="font-bold text-content text-sm">
          {aggregations.avgDurationMs
            ? formatMs(aggregations.avgDurationMs)
            : "—"}
        </span>
      </div>
      <div>
        <span class="text-content-faint block">Total Tokens:</span>
        <span class="font-bold text-content text-sm">
          {formatTokens(aggregations.tokens)}
        </span>
      </div>
      <div>
        <span class="text-content-faint block">Total Searches:</span>
        <span class="font-bold text-content text-sm">
          {aggregations.searches}
        </span>
      </div>
    </div>
  {/if}

  {#if filteredRuns.length === 0}
    <div class="card p-8 text-center text-content-muted text-sm">
      No matching historical runs found.
    </div>
  {:else}
    <div class="card p-0 divide-y divide-stroke">
      {#each filteredRuns as run}
        {@const metrics = getRunMetrics(run, metricsByRunId)}
        <button
          type="button"
          class="block w-full text-left px-4 py-3 hover:bg-surface-alt transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-blue-500"
          on:click={(e) => onOpen(run.run_id, runRaceId(run), e.currentTarget)}
        >
          <span class="flex items-center gap-3">
            <span
              class="font-mono text-sm font-medium text-content flex-1 truncate"
            >
              {runRaceId(run)}
            </span>
            <span
              class="text-xs px-2 py-0.5 rounded-full border {getStatusClass(
                run.status,
              )}"
            >
              {run.status}
            </span>
          </span>
          <span
            class="mt-1 flex items-center gap-3 text-xs text-content-faint flex-wrap"
          >
            <span>{timeAgo(run.started_at)}</span>
            {#if run.duration_ms}<span>
                · {formatMs(run.duration_ms)}
              </span>{/if}
            <span>· {modelLabel(run)}</span>
            {#if metrics.total > 0}
              <span>
                · {formatTokens(metrics.prompt)} / {formatTokens(
                  metrics.completion,
                )} tokens
              </span>
            {/if}
            {#if metrics.cost > 0}
              <span class="font-semibold text-content-muted">
                · {formatUsd(metrics.cost)}
              </span>
            {/if}
            {#if metrics.searches > 0}
              <span>
                · {metrics.searches} search{metrics.searches === 1 ? "" : "es"}
              </span>
            {/if}
            {#if run.options?.goal}<span class="text-content-subtle truncate">
                · {run.options.goal}
              </span>{/if}
          </span>
        </button>
      {/each}
    </div>
  {/if}
</section>
