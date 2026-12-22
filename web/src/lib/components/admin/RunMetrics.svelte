<script lang="ts">
  import type { PipelineMetricsSummary, PipelineRunRecord } from "$lib/types";
  import { formatUsd, shortModel } from "./format";

  export let summary: PipelineMetricsSummary | null;
  export let records: PipelineRunRecord[];
  export let loading: boolean;
  export let error: string;
  export let selectedHours: number;
  /** Reload for the selected range. */
  export let onLoad: () => void;

  const TIME_RANGES = [
    { label: "1h", value: 1 },
    { label: "6h", value: 6 },
    { label: "24h", value: 24 },
    { label: "7d", value: 168 },
    { label: "30d", value: 720 },
  ];
  $: rangeLabel =
    TIME_RANGES.find((r) => r.value === selectedHours)?.label ??
    `${selectedHours}h`;

  $: topModels = (() => {
    const counts: Record<string, number> = {};
    for (const rec of records) {
      if (rec.model) {
        const sm = shortModel(rec.model);
        counts[sm] = (counts[sm] ?? 0) + 1;
      }
    }
    return Object.entries(counts).sort((a, b) => b[1] - a[1]);
  })();

  function handleRangeChange(hours: number) {
    selectedHours = hours;
    onLoad();
  }
</script>

<div class="border-t border-stroke pt-4 space-y-4">
  <div class="flex items-center justify-between">
    <h3
      class="text-xs font-semibold uppercase tracking-wider text-content-muted"
    >
      Pipeline Performance Metrics
    </h3>
    <div class="flex items-center gap-1 bg-surface-alt rounded-lg p-1">
      {#each TIME_RANGES as range}
        <button
          type="button"
          class="px-2 py-0.5 rounded-sm text-xs font-medium transition-colors
            {selectedHours === range.value
            ? 'bg-surface text-content shadow-xs'
            : 'text-content-subtle hover:text-content-muted'}"
          on:click={() => handleRangeChange(range.value)}
        >
          {range.label}
        </button>
      {/each}
    </div>
  </div>

  {#if loading}
    <!-- Skeleton Loaders -->
    <div class="grid grid-cols-2 lg:grid-cols-4 gap-4 animate-pulse">
      {#each Array(4) as _}
        <div class="card p-4 space-y-2">
          <div class="h-3 bg-surface-alt rounded-sm w-2/3"></div>
          <div class="h-6 bg-surface-alt rounded-sm w-1/2"></div>
        </div>
      {/each}
    </div>
  {:else if error}
    <div
      class="card p-4 flex flex-col items-center justify-center text-center space-y-3"
    >
      <p class="text-sm text-red-600">
        Failed to load pipeline analytics: {error}
      </p>
      <button
        type="button"
        class="px-4 py-2 text-sm bg-red-600 text-white rounded-lg hover:bg-red-700 transition-colors font-medium shadow-xs"
        on:click={() => onLoad()}
      >
        Retry
      </button>
    </div>
  {:else}
    <!-- Metrics cards -->
    <div class="grid grid-cols-2 lg:grid-cols-4 gap-4">
      <div class="card p-4">
        <p
          class="text-xs font-medium text-content-subtle uppercase tracking-wide"
        >
          Total Runs ({rangeLabel})
        </p>
        <p class="mt-1 text-2xl font-bold text-content">
          {summary ? summary.total_runs.toLocaleString() : "-"}
        </p>
      </div>
      <div class="card p-4">
        <p
          class="text-xs font-medium text-content-subtle uppercase tracking-wide"
        >
          Avg Cost / Run
        </p>
        {#if summary && (summary.cheap_runs > 0 || summary.full_runs > 0)}
          <div class="space-y-1">
            {#if summary.cheap_runs > 0}
              <div class="flex items-center justify-between">
                <span
                  class="text-xs px-1.5 py-0.5 rounded-sm bg-blue-100 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300"
                >
                  cheap
                </span>
                <span class="text-sm font-bold text-content">
                  {formatUsd(summary.avg_cheap_usd)}
                </span>
              </div>
            {/if}
            {#if summary.full_runs > 0}
              <div class="flex items-center justify-between">
                <span
                  class="text-xs px-1.5 py-0.5 rounded-sm bg-purple-100 dark:bg-purple-900/30 text-purple-700 dark:text-purple-300"
                >
                  full
                </span>
                <span class="text-sm font-bold text-content">
                  {formatUsd(summary.avg_full_usd)}
                </span>
              </div>
            {/if}
          </div>
        {:else}
          <p class="mt-1 text-2xl font-bold text-content">
            {summary ? formatUsd(summary.avg_usd) : "-"}
          </p>
        {/if}
      </div>
      <div class="card p-4">
        <p
          class="text-xs font-medium text-content-subtle uppercase tracking-wide"
        >
          Avg Cost / Candidate
        </p>
        <p class="mt-1 text-2xl font-bold text-content">
          {summary && summary.avg_usd_per_candidate > 0
            ? formatUsd(summary.avg_usd_per_candidate)
            : "-"}
        </p>
        {#if summary && summary.avg_usd_per_candidate > 0}
          <p class="mt-1 text-xs text-content-faint">
            across runs with candidates
          </p>
        {:else}
          <p class="mt-1 text-xs text-content-faint">
            available after next run
          </p>
        {/if}
      </div>
      <div class="card p-4">
        <p
          class="text-xs font-medium text-content-subtle uppercase tracking-wide"
        >
          Success Rate
        </p>
        <p class="mt-1 text-2xl font-bold text-content">
          {summary ? `${(summary.success_rate * 100).toFixed(1)}%` : "-"}
        </p>
      </div>
    </div>

    <!-- Mode run count bar -->
    {#if summary && summary.total_runs > 0 && (summary.cheap_runs > 0 || summary.full_runs > 0)}
      <div class="card p-3 flex items-center gap-4 flex-wrap">
        <span class="text-xs text-content-muted shrink-0">Run modes:</span>
        {#if summary.cheap_runs > 0}
          <div class="flex items-center gap-1.5">
            <span class="w-2.5 h-2.5 rounded-xs bg-blue-500 inline-block"
            ></span>
            <span class="text-xs text-content-muted">
              <strong>{summary.cheap_runs}</strong> cheap ({formatUsd(
                summary.avg_cheap_usd,
              )} avg)
            </span>
          </div>
        {/if}
        {#if summary.full_runs > 0}
          <div class="flex items-center gap-1.5">
            <span class="w-2.5 h-2.5 rounded-xs bg-purple-500 inline-block"
            ></span>
            <span class="text-xs text-content-muted">
              <strong>{summary.full_runs}</strong> full ({formatUsd(
                summary.avg_full_usd,
              )} avg)
            </span>
          </div>
        {/if}
        {#if topModels.length > 0}
          <div class="ml-auto flex items-center gap-2 flex-wrap">
            <span class="text-xs text-content-faint">Models:</span>
            {#each topModels as [model, count]}
              <span
                class="text-xs px-1.5 py-0.5 rounded-sm bg-surface-alt text-content-muted font-mono"
              >
                {model} x{count}
              </span>
            {/each}
          </div>
        {/if}
      </div>
    {/if}
  {/if}
</div>
