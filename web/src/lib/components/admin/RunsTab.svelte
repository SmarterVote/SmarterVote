<script lang="ts">
  import { createEventDispatcher, onMount, onDestroy, tick } from "svelte";
  import type { ComponentProps } from "svelte";
  import { getStatusClass } from "$lib/utils/pipelineUtils";
  import type {
    RunHistoryItem,
    PipelineMetricsSummary,
    PipelineRunRecord,
  } from "$lib/types";
  import {
    ApiError,
    RUN_HISTORY_MAX_LIMIT,
    type PipelineApiService,
    type QueueItem,
  } from "$lib/services/pipelineApiService";
  import { analyticsService } from "$lib/services/analyticsService";
  import RunDrawer from "./RunDrawer.svelte";
  import RunHistory from "./RunHistory.svelte";
  import RunMetrics from "./RunMetrics.svelte";
  import Spinner from "./Spinner.svelte";
  import { errorMessage, formatTokens, formatUsd, timeAgo } from "./format";
  import {
    getRunMetrics,
    isActiveStatus,
    matchesRunSearch,
    modelLabel,
    runRaceId,
    type RunMetricFields,
  } from "./runs";

  export let runs: RunHistoryItem[] = [];
  export let queueItems: QueueItem[] = [];
  export let isRefreshing = false;
  export let isClearingQueue = false;
  /** True when the server returned a full page and older runs were omitted. */
  export let historyTruncated = false;
  export let historyLimit = 0;
  export let runsError = "";
  export let apiService: PipelineApiService | undefined = undefined;

  const dispatch = createEventDispatcher<{
    refresh: void;
    "clear-queue": void;
    "load-more": void;
  }>();

  let selectedHours = 24;
  let pipelineSummary: PipelineMetricsSummary | null = null;
  let pipelineRecords: PipelineRunRecord[] = [];
  $: metricsByRunId = new Map(
    pipelineRecords.map((record) => [record.run_id, record]),
  );
  let loadingMetrics = true;
  let metricsError = "";

  let selectedRun: { runId: string; raceId: string | null } | null = null;
  let drawer: RunDrawer | null = null;
  let drawerLogLevel: ComponentProps<RunDrawer>["logLevel"] = "all";
  let drawerLogSearch = "";
  let drawerOpener: HTMLElement | null = null;
  let destroyed = false;

  let runSearchQuery = "";
  let historyFiltersActive = false;

  $: canLoadMore = historyTruncated && historyLimit < RUN_HISTORY_MAX_LIMIT;
  // Filters over a truncated page would silently miss older matches, so the
  // first filter use widens the window once (one larger read, not per poll).
  let autoLoadedForFilters = false;
  $: if (historyFiltersActive && canLoadMore && !autoLoadedForFilters) {
    autoLoadedForFilters = true;
    dispatch("load-more");
  }

  /** Runs with a cancel request in flight (several can be cancelled at once). */
  let cancellingRunIds = new Set<string>();
  /**
   * Runs the server confirmed cancelled, shown as cancelled immediately while
   * the follow-up refresh catches up.
   */
  let locallyCancelledRunIds = new Set<string>();
  let followUpRefreshTimer: ReturnType<typeof setTimeout> | null = null;
  const CANCEL_FOLLOW_UP_MS = 3000;
  let actionError = "";
  let actionNotice = "";

  export async function fetchMetrics(hours = selectedHours) {
    loadingMetrics = true;
    metricsError = "";
    try {
      const [summary, recs] = await Promise.all([
        analyticsService.getPipelineMetricsSummary(hours),
        analyticsService.getPipelineMetrics(Math.max(50, runs.length)),
      ]);
      pipelineSummary = summary;
      pipelineRecords = recs.records || [];
    } catch (err) {
      console.error("Failed to load pipeline metrics:", err);
      metricsError = String(err);
    } finally {
      loadingMetrics = false;
    }
  }

  function openRunDrawer(
    runId: string,
    raceId: string | null,
    opener?: EventTarget | null,
  ) {
    // Following a lineage link keeps the row that first opened the drawer.
    if (!selectedRun)
      drawerOpener = opener instanceof HTMLElement ? opener : null;
    selectedRun = { runId, raceId };
  }

  function closeRunDrawer() {
    selectedRun = null;
    const opener = drawerOpener;
    drawerOpener = null;
    if (opener?.isConnected) void tick().then(() => opener.focus());
  }

  function handleClearQueue() {
    const ids = pendingQueue.map((q) => q.race_id || q.id);
    if (
      !confirm(
        `Remove all ${pendingQueue.length} pending item${
          pendingQueue.length !== 1 ? "s" : ""
        } from the queue?\n\n${ids.join("\n")}`,
      )
    )
      return;
    dispatch("clear-queue");
  }

  /**
   * Active queue item backing a row: the row's own run, or (for a collapsed
   * continuation chain) any invocation in that chain or its continuation.
   */
  function queueItemForRun(runId: string): QueueItem | undefined {
    const run = runs.find((r) => r.run_id === runId) as
      RunMetricFields | undefined;
    const chain = new Set<string>([runId, ...(run?.invocation_run_ids ?? [])]);
    const active = queueItems.filter((q) => isActiveStatus(q.status));
    return (
      active.find((q) => q.run_id === runId) ??
      active.find(
        (q) =>
          (q.run_id && chain.has(q.run_id)) ||
          (q.parent_run_id && chain.has(q.parent_run_id)),
      )
    );
  }

  function scheduleFollowUpRefresh() {
    if (followUpRefreshTimer) clearTimeout(followUpRefreshTimer);
    followUpRefreshTimer = setTimeout(() => {
      followUpRefreshTimer = null;
      if (!destroyed) dispatch("refresh");
    }, CANCEL_FOLLOW_UP_MS);
  }

  function markCancelledLocally(runId: string) {
    locallyCancelledRunIds = new Set(locallyCancelledRunIds).add(runId);
    if (selectedRun?.runId === runId) drawer?.markCancelled();
  }

  /**
   * Cancel only, never delete. A run with no run doc yet answers 404, so it is
   * cancelled through its queue item.
   */
  async function handleCancelRun(runId: string) {
    if (!runId || cancellingRunIds.has(runId)) return;
    const label = raceIdForRunId(runId);
    if (!confirm(`Cancel run ${runId}${label ? ` (${label})` : ""}?`)) return;
    cancellingRunIds = new Set(cancellingRunIds).add(runId);
    actionError = "";
    actionNotice = "";
    try {
      if (!apiService) throw new Error("API service not available");
      const hasRunDoc = runs.some((r) => r.run_id === runId);
      const queueItem = queueItemForRun(runId);
      if (!hasRunDoc && queueItem) {
        await apiService.removeQueueItem(queueItem.id);
      } else {
        try {
          await apiService.cancelRun(runId);
        } catch (err) {
          const missing = err instanceof ApiError && err.status === 404;
          if (!missing || !queueItem) throw err;
          await apiService.removeQueueItem(queueItem.id);
        }
      }
      markCancelledLocally(runId);
      actionNotice = `Cancelled run ${runId}.`;
      dispatch("refresh");
      scheduleFollowUpRefresh();
      void fetchMetrics();
    } catch (err) {
      const status = err instanceof ApiError ? err.status : null;
      const detail = err instanceof ApiError ? err.detail : errorMessage(err);
      actionError =
        status === 409
          ? `Run ${runId} was not cancelled: ${detail}`
          : status === 404
            ? `Run ${runId} was not found and has no active queue item to cancel.`
            : `Failed to cancel run: ${detail}`;
      dispatch("refresh");
    } finally {
      const next = new Set(cancellingRunIds);
      next.delete(runId);
      cancellingRunIds = next;
    }
  }

  function raceIdForRunId(runId: string): string {
    const run = runs.find((r) => r.run_id === runId);
    if (run) return runRaceId(run);
    return queueItems.find((q) => q.run_id === runId)?.race_id ?? "";
  }

  function runProgress(run: RunHistoryItem): number {
    return Math.max(0, Math.min(100, Number(run.progress ?? 0)));
  }

  function currentStepLabel(run: RunHistoryItem): string {
    if (run.progress_message) return run.progress_message;
    const step = run.current_step ?? run.last_step;
    return step ? String(step).replaceAll("_", " ") : run.status;
  }

  // Server rows that are no longer active retire the local override.
  $: if (locallyCancelledRunIds.size) {
    const stillActive = new Set(
      runs.filter((r) => isActiveStatus(r.status)).map((r) => r.run_id),
    );
    for (const q of queueItems) {
      if (isActiveStatus(q.status) && q.run_id) stillActive.add(q.run_id);
    }
    const kept = [...locallyCancelledRunIds].filter((id) =>
      stillActive.has(id),
    );
    if (kept.length !== locallyCancelledRunIds.size)
      locallyCancelledRunIds = new Set(kept);
  }
  $: displayRuns = locallyCancelledRunIds.size
    ? runs.map((r) =>
        locallyCancelledRunIds.has(r.run_id) && isActiveStatus(r.status)
          ? ({ ...r, status: "cancelled" } as RunHistoryItem)
          : r,
      )
    : runs;
  $: liveRunIds = new Set(
    queueItems
      .filter((q) => isActiveStatus(q.status))
      .map((q) => q.run_id)
      .filter((id): id is string => !!id && !locallyCancelledRunIds.has(id)),
  );
  $: continuationParentRunIds = new Set(
    queueItems.map((q) => q.parent_run_id).filter(Boolean),
  );
  $: activeQueueItems = queueItems.filter(
    (q) =>
      isActiveStatus(q.status) &&
      !continuationParentRunIds.has(q.run_id) &&
      !(q.run_id && locallyCancelledRunIds.has(q.run_id)),
  );

  $: activeQueueRuns = activeQueueItems
    .filter((q) => q.run_id && !displayRuns.some((r) => r.run_id === q.run_id))
    .map(
      (q, idx) =>
        ({
          run_id: q.run_id!,
          race_id: q.race_id,
          status: q.status,
          progress: 0,
          progress_message: q.is_continuation
            ? "Waiting for continuation"
            : undefined,
          current_step: q.status,
          payload: { race_id: q.race_id },
          options: q.options ?? {},
          started_at: q.started_at ?? q.created_at,
          updated_at: q.started_at ?? q.created_at,
          display_id: -(idx + 1),
          steps: [],
        }) as RunHistoryItem,
    );

  $: activeRuns = [
    ...displayRuns.filter(
      (r) =>
        (isActiveStatus(r.status) || liveRunIds.has(r.run_id)) &&
        !continuationParentRunIds.has(r.run_id),
    ),
    ...activeQueueRuns,
  ];
  $: pendingQueue = activeQueueItems.filter((q) => q.status === "pending");
  $: historicalRuns = displayRuns.filter(
    (r) => !isActiveStatus(r.status) && !liveRunIds.has(r.run_id),
  );

  $: filteredActiveRuns = activeRuns.filter((r) =>
    matchesRunSearch(r, runSearchQuery),
  );

  onMount(() => {
    void fetchMetrics();
  });

  onDestroy(() => {
    destroyed = true;
    if (followUpRefreshTimer) clearTimeout(followUpRefreshTimer);
  });
</script>

<div class="space-y-6">
  <!-- Header -->
  <div class="flex items-center justify-between">
    <div>
      <h2 class="text-lg font-semibold text-content">All Runs</h2>
      {#if activeRuns.length > 1}
        <p class="text-xs font-medium text-blue-700 dark:text-blue-300 mt-0.5">
          {activeRuns.length} active runs processing
        </p>
      {/if}
      <p class="text-xs text-content-muted mt-0.5">
        {runs.length} run{runs.length !== 1 ? "s" : ""}{pendingQueue.length > 0
          ? ` · ${pendingQueue.length} queued`
          : ""}
      </p>
    </div>
    <div class="flex items-center gap-2">
      {#if pendingQueue.length > 0}
        <button
          on:click={handleClearQueue}
          disabled={isClearingQueue}
          class="flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-lg border border-red-300 dark:border-red-700 text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-900/20 disabled:opacity-50 transition-colors"
        >
          {#if isClearingQueue}
            <Spinner class="h-4 w-4" />
          {:else}
            <svg
              class="h-4 w-4"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="2"
                d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"
              />
            </svg>
          {/if}
          Clear Queue ({pendingQueue.length})
        </button>
      {/if}
      <button
        on:click={() => dispatch("refresh")}
        disabled={isRefreshing}
        class="flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-lg border border-stroke text-content-muted hover:text-content hover:bg-surface-alt disabled:opacity-50 transition-colors"
      >
        {#if isRefreshing}
          <Spinner class="h-4 w-4" />
        {:else}
          <svg
            class="h-4 w-4"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="2"
              d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
            />
          </svg>
        {/if}
        Refresh
      </button>
    </div>
  </div>

  {#if runsError}
    <div
      class="flex items-start justify-between gap-4 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-800 dark:bg-red-950/30 dark:text-red-200"
      role="alert"
    >
      <div>
        <p class="font-semibold">Run history could not be loaded</p>
        <p class="mt-1 text-xs">{runsError}</p>
      </div>
      <button
        type="button"
        class="shrink-0 rounded-sm border border-red-300 px-3 py-1.5 text-xs font-semibold hover:bg-red-100 dark:border-red-700 dark:hover:bg-red-900/40"
        on:click={() => dispatch("refresh")}
        disabled={isRefreshing}
      >
        Retry
      </button>
    </div>
  {/if}

  {#if actionError}
    <div
      class="flex items-start justify-between gap-4 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-800 dark:bg-red-950/30 dark:text-red-200"
      role="alert"
    >
      <p>{actionError}</p>
      <button
        type="button"
        class="shrink-0 text-xs underline"
        on:click={() => (actionError = "")}
      >
        Dismiss
      </button>
    </div>
  {:else if actionNotice}
    <div
      class="flex items-start justify-between gap-4 rounded-lg border border-green-300 bg-green-50 px-4 py-3 text-sm text-green-800 dark:border-green-800 dark:bg-green-950/30 dark:text-green-200"
      role="status"
    >
      <p>{actionNotice}</p>
      <button
        type="button"
        class="shrink-0 text-xs underline"
        on:click={() => (actionNotice = "")}
      >
        Dismiss
      </button>
    </div>
  {/if}

  {#if historyTruncated}
    <div
      class="alert-warn flex flex-wrap items-center justify-between gap-3 text-xs"
      role="status"
    >
      <p>
        Showing the {historyLimit || runs.length} most recent runs; older runs are
        not loaded, so history filters and totals below cover only these.
        {#if !canLoadMore}
          This is the server's maximum page ({RUN_HISTORY_MAX_LIMIT}).
        {/if}
      </p>
      {#if canLoadMore}
        <button
          type="button"
          class="btn-secondary min-h-0 px-3 py-1.5 text-xs"
          disabled={isRefreshing}
          on:click={() => dispatch("load-more")}
        >
          Load up to {RUN_HISTORY_MAX_LIMIT} runs
        </button>
      {/if}
    </div>
  {/if}

  <RunMetrics
    summary={pipelineSummary}
    records={pipelineRecords}
    loading={loadingMetrics}
    error={metricsError}
    bind:selectedHours
    onLoad={() => void fetchMetrics()}
  />

  <!-- Active / running runs -->
  {#if filteredActiveRuns.length > 0}
    <section>
      <h3
        class="text-xs font-semibold uppercase tracking-wider text-content-muted mb-2"
      >
        Active
      </h3>
      <div class="card p-0 divide-y divide-stroke">
        {#each filteredActiveRuns as run (run.run_id)}
          {@const m = getRunMetrics(run, metricsByRunId)}
          <div
            class="px-4 py-3 hover:bg-surface-alt transition-colors flex items-center justify-between gap-4"
          >
            <!-- The row's open action and Cancel are sibling buttons so neither
                 swallows the other's keyboard activation. -->
            <button
              type="button"
              class="block flex-1 min-w-0 text-left rounded-sm focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-blue-500"
              aria-label="Open run details for {runRaceId(run)}"
              on:click={(e) =>
                openRunDrawer(run.run_id, runRaceId(run), e.currentTarget)}
            >
              <span class="flex items-center gap-3">
                {#if run.status === "running"}
                  <Spinner class="h-4 w-4 text-blue-500 shrink-0" />
                {/if}
                <span
                  class="font-mono text-sm font-medium text-content flex-1 truncate"
                >
                  {runRaceId(run)}
                </span>
                <span
                  class="text-xs text-content-subtle capitalize truncate max-w-40"
                >
                  {currentStepLabel(run)}
                </span>
                <span
                  class="text-xs font-mono text-content-muted w-10 text-right"
                >
                  {runProgress(run)}%
                </span>
                <span
                  class="text-xs px-2 py-0.5 rounded-full border {getStatusClass(
                    run.status,
                  )}"
                >
                  {run.status}
                </span>
              </span>
              <span class="mt-2 grid grid-cols-[1fr_auto] items-center gap-3">
                <span
                  class="block h-1.5 rounded-full bg-surface-alt overflow-hidden"
                >
                  <span
                    class="block h-full rounded-full bg-blue-500 transition-all duration-500"
                    style="width: {runProgress(run)}%"
                  ></span>
                </span>
                <span
                  class="text-xs text-content-faint whitespace-nowrap font-mono"
                >
                  {modelLabel(run)}
                  {#if m.total > 0}
                    · {formatTokens(m.prompt)}/{formatTokens(m.completion)} tokens{/if}
                  {#if m.cost > 0}
                    · <span class="font-semibold text-content-muted">
                      {formatUsd(m.cost)}
                    </span>{/if}
                </span>
              </span>
            </button>
            <button
              type="button"
              class="px-2.5 py-1 text-xs border border-red-200 dark:border-red-800 text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-900/10 rounded-sm transition-colors font-medium whitespace-nowrap flex items-center gap-1"
              disabled={cancellingRunIds.has(run.run_id)}
              aria-label="Cancel run for {runRaceId(run)}"
              on:click={() => handleCancelRun(run.run_id)}
            >
              {#if cancellingRunIds.has(run.run_id)}
                <Spinner class="h-3 w-3" />
              {/if}
              Cancel
            </button>
          </div>
        {/each}
      </div>
    </section>
  {/if}

  <!-- Queued (pending without a run_id yet) -->
  {#if pendingQueue.length > 0}
    <section>
      <h3
        class="text-xs font-semibold uppercase tracking-wider text-content-muted mb-2"
      >
        Queued ({pendingQueue.length})
      </h3>
      <div class="card p-0 divide-y divide-stroke">
        {#each pendingQueue as item}
          <div
            class="px-4 py-3 flex items-center gap-3 hover:bg-surface-alt transition-colors"
          >
            <svg
              class="h-4 w-4 text-content-faint shrink-0"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="2"
                d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"
              />
            </svg>
            <span
              class="font-mono text-sm font-medium text-content flex-1 truncate"
            >
              {item.race_id}
            </span>
            <span
              class="text-xs px-2 py-0.5 rounded-full border {getStatusClass(
                'pending',
              )}"
            >
              pending
            </span>
            <span class="text-xs text-content-faint">
              {timeAgo(item.created_at)}
            </span>
          </div>
        {/each}
      </div>
    </section>
  {/if}

  <RunHistory
    runs={historicalRuns}
    allRuns={runs}
    {metricsByRunId}
    bind:searchQuery={runSearchQuery}
    bind:filtersActive={historyFiltersActive}
    onOpen={openRunDrawer}
  />
</div>

{#if selectedRun}
  {#key selectedRun}
    <RunDrawer
      bind:this={drawer}
      {...selectedRun}
      {runs}
      {metricsByRunId}
      {apiService}
      isCancelling={cancellingRunIds.has(selectedRun.runId)}
      onCancel={handleCancelRun}
      onOpen={openRunDrawer}
      onClose={closeRunDrawer}
      bind:logLevel={drawerLogLevel}
      bind:logSearch={drawerLogSearch}
    />
  {/key}
{/if}
