<!--
  One open of the run drawer. The parent remounts it for every run, so a late
  response belongs to a destroyed instance and can be dropped.
-->
<script lang="ts">
  import { onDestroy, onMount } from "svelte";
  import { getLogClass, getStatusClass } from "$lib/utils/pipelineUtils";
  import { MAX_LOG_ENTRIES } from "$lib/config/constants";
  import type { PipelineApiService } from "$lib/services/pipelineApiService";
  import type {
    LogEntry,
    PipelineRunRecord,
    RunHistoryItem,
    RunInfo,
  } from "$lib/types";
  import Spinner from "./Spinner.svelte";
  import {
    formatDate,
    formatExactUsd,
    formatMs,
    formatTokens,
    formatUsd,
  } from "./format";
  import { getRunMetrics, isActiveStatus, type RunMetricFields } from "./runs";

  export let runId: string;
  export let raceId: string | null;
  export let runs: RunHistoryItem[];
  export let metricsByRunId: Map<string, PipelineRunRecord>;
  export let apiService: PipelineApiService | undefined;
  export let isCancelling: boolean;
  export let onCancel: (runId: string) => void;
  export let onOpen: (runId: string, raceId: string | null) => void;
  export let onClose: () => void;
  export let logLevel: "all" | "debug" | "info" | "warning" | "error" = "all";
  export let logSearch = "";

  const LOG_POLL_MS = 5000;

  let detail: RunInfo | null = null;
  let logs: LogEntry[] = [];
  let logsTruncated = false;
  let loading = true;
  let error = "";
  let exporting = false;

  let drawerEl: HTMLDivElement;
  let logContainer: HTMLDivElement;
  let lastRenderedLogCount = 0;
  let shouldAutoScrollLogs = true;

  let destroyed = false;
  let cursor: string | null = null;
  let seenLogKeys = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | undefined;

  $: metricsRecord = metricsByRunId.get(runId);

  $: lineageRunIds =
    (runs as RunMetricFields[]).find(
      (r) => r.run_id === runId || r.invocation_run_ids?.includes(runId),
    )?.invocation_run_ids ?? [];

  $: filteredLogs = logs.filter(
    (log) =>
      (logLevel === "all" || log.level === logLevel) &&
      log.message.toLowerCase().includes(logSearch.toLowerCase()),
  );

  // Follow live logs only while the viewer is already near the bottom.
  $: if (filteredLogs.length !== lastRenderedLogCount) {
    if (logContainer && shouldAutoScrollLogs) {
      setTimeout(() => {
        if (logContainer) logContainer.scrollTop = logContainer.scrollHeight;
      }, 50);
    }
    lastRenderedLogCount = filteredLogs.length;
  }

  /** Show the confirmed cancel at once; the next poll reads the real status. */
  export function markCancelled() {
    if (detail) detail = { ...detail, status: "cancelled" };
  }

  function logKey(log: LogEntry): string {
    return log.id
      ? `id:${log.id}`
      : `${log.timestamp}|${log.level}|${log.message}`;
  }

  function appendLogs(incoming: LogEntry[]) {
    const fresh = incoming.filter((log) => {
      const key = logKey(log);
      if (seenLogKeys.has(key)) return false;
      seenLogKeys.add(key);
      return true;
    });
    if (!fresh.length) return;
    logs = [...logs, ...fresh];
    // A long run polls for hours: cap both the list and its dedupe set.
    if (logs.length > MAX_LOG_ENTRIES) {
      logsTruncated = true;
      logs = logs.slice(-MAX_LOG_ENTRIES);
      seenLogKeys = new Set(logs.map(logKey));
    }
  }

  function schedulePoll(delay = LOG_POLL_MS) {
    if (!destroyed) timer = setTimeout(() => void poll(), delay);
  }

  async function poll() {
    if (!apiService) return;
    try {
      const latest = await apiService.getRunDetails(runId);
      if (destroyed) return;
      detail = latest;
      const page = await apiService.getRunLogs(runId, cursor);
      if (destroyed) return;
      cursor = page.next_cursor ?? cursor;
      appendLogs(page.logs || []);
      // Drain a backlog at once instead of waiting a full interval.
      if (page.has_more && page.logs?.length) schedulePoll(0);
      else if (isActiveStatus(latest.status)) schedulePoll();
    } catch (err) {
      console.error("Error polling logs/details:", err);
      schedulePoll();
    }
  }

  async function load() {
    try {
      if (!apiService) {
        error = "API service not available";
        return;
      }
      const loaded = await apiService.getRunDetails(runId);
      if (destroyed) return;
      detail = loaded;
      const tail = await apiService.getRunLogsTail(runId, MAX_LOG_ENTRIES);
      if (destroyed) return;
      cursor = tail.next_cursor;
      logsTruncated = tail.truncated;
      appendLogs(tail.logs);
      if (isActiveStatus(detail.status)) schedulePoll();
    } catch (err) {
      error = String(err);
    } finally {
      loading = false;
    }
  }

  async function exportDiagnostics() {
    if (!apiService) return;
    exporting = true;
    try {
      const bundle = await apiService.getRunDiagnostics(runId);
      const blob = new Blob([JSON.stringify(bundle, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `pipeline-diagnostics-${runId}.json`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      alert(`Failed to export diagnostics: ${err}`);
    } finally {
      exporting = false;
    }
  }

  function focusableIn(root: HTMLElement): HTMLElement[] {
    return Array.from(
      root.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => !el.hasAttribute("inert"));
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const items = focusableIn(drawerEl);
    if (!items.length) {
      event.preventDefault();
      drawerEl.focus();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === drawerEl)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function handleLogScroll() {
    const { scrollHeight, scrollTop, clientHeight } = logContainer;
    shouldAutoScrollLogs = scrollHeight - scrollTop - clientHeight < 48;
  }

  onMount(() => {
    drawerEl.focus();
    void load();
  });

  onDestroy(() => {
    destroyed = true;
    clearTimeout(timer);
  });
</script>

<!-- Backdrop: pointer-only close; keyboard users have Escape and the close button. -->
<!-- svelte-ignore a11y-no-static-element-interactions -->
<!-- svelte-ignore a11y-click-events-have-key-events -->
<div
  class="fixed inset-0 bg-black/45 backdrop-blur-xs z-40"
  on:click={onClose}
></div>
<div
  bind:this={drawerEl}
  class="fixed inset-y-0 right-0 w-full max-w-2xl bg-surface border-l border-stroke shadow-2xl z-50 flex flex-col transition-transform duration-300 focus:outline-hidden"
  role="dialog"
  aria-modal="true"
  aria-labelledby="run-drawer-title"
  tabindex="-1"
  on:keydown={handleKeydown}
>
  <!-- Drawer Header -->
  <div
    class="p-4 border-b border-stroke flex items-center justify-between bg-surface-alt/20"
  >
    <div>
      <h3
        id="run-drawer-title"
        class="text-base font-bold text-content truncate max-w-md"
      >
        Run Logs: {runId}
      </h3>
      {#if raceId}
        <p class="text-xs text-content-subtle font-mono">
          {raceId}
        </p>
      {/if}
    </div>
    <div class="flex items-center gap-2">
      <button
        type="button"
        class="px-2.5 py-1 text-xs border border-violet-200 dark:border-violet-800 text-violet-700 dark:text-violet-300 hover:bg-violet-50 dark:hover:bg-violet-900/10 rounded-sm transition-colors font-medium whitespace-nowrap"
        disabled={exporting}
        on:click={exportDiagnostics}
        title="Download a sanitized run, queue, log, metrics, and draft bundle"
      >
        {exporting ? "Exporting..." : "Export diagnostics"}
      </button>
      {#if isActiveStatus(detail?.status)}
        <button
          type="button"
          class="px-2.5 py-1 text-xs border border-red-200 dark:border-red-800 text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-900/10 rounded-sm transition-colors font-medium whitespace-nowrap flex items-center gap-1"
          disabled={isCancelling}
          on:click={() => onCancel(runId)}
        >
          {#if isCancelling}
            <Spinner class="h-3 w-3" />
          {/if}
          Cancel Run
        </button>
      {/if}
      <button
        type="button"
        aria-label="Close run details"
        class="p-1.5 rounded-lg hover:bg-surface-alt text-content-muted hover:text-content transition-colors"
        on:click={onClose}
      >
        <svg
          class="h-5 w-5"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            stroke-width="2"
            d="M6 18L18 6M6 6l12 12"
          />
        </svg>
      </button>
    </div>
  </div>

  <!-- Lineage Graph -->
  {#if lineageRunIds.length > 1}
    <div
      class="px-4 py-2 bg-surface-alt border-b border-stroke flex items-center gap-1.5 flex-wrap text-[0.6875rem] font-mono"
    >
      <span class="text-content-faint font-sans">Lineage:</span>
      {#each lineageRunIds as id, idx}
        {#if idx > 0}
          <span class="text-content-faint">➔</span>
        {/if}
        {#if id === runId}
          <span
            class="px-1.5 py-0.5 bg-blue-100 dark:bg-blue-900 text-blue-800 dark:text-blue-200 rounded-sm font-bold"
          >
            {id}
          </span>
        {:else}
          <button
            type="button"
            class="px-1.5 py-0.5 hover:bg-surface text-blue-600 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300 rounded-sm underline decoration-dotted transition-colors"
            on:click={() => onOpen(id, raceId)}
          >
            {id}
          </button>
        {/if}
      {/each}
    </div>
  {/if}

  <!-- Drawer Content -->
  <div class="flex-1 overflow-y-auto p-4 space-y-4">
    {#if loading}
      <div class="animate-pulse space-y-4">
        <div class="h-20 bg-surface-alt rounded-sm"></div>
        <div class="h-10 bg-surface-alt rounded-sm w-1/3"></div>
        <div class="space-y-2">
          <div class="h-4 bg-surface-alt rounded-sm"></div>
          <div class="h-4 bg-surface-alt rounded-sm w-5/6"></div>
        </div>
      </div>
    {:else if error}
      <div
        class="p-4 flex flex-col items-center justify-center text-center space-y-2 border border-red-200 bg-red-50 dark:bg-red-950/20 text-red-700 dark:text-red-200 rounded-lg"
      >
        <svg
          class="h-8 w-8 text-red-500"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            stroke-width="2"
            d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
          />
        </svg>
        <span class="text-sm font-semibold">Failed to load run details</span>
        <p class="text-xs opacity-80">{error}</p>
        <button
          type="button"
          class="px-3 py-1.5 text-xs bg-red-600 hover:bg-red-700 text-white rounded-sm transition-colors font-medium shadow-xs"
          on:click={() => onOpen(runId, raceId)}
        >
          Retry
        </button>
      </div>
    {:else if detail}
      {@const m = getRunMetrics(detail, metricsByRunId)}
      <!-- Metadata cards -->
      <div class="card p-3 grid grid-cols-2 gap-3 text-xs">
        <div>
          <span class="text-content-faint">Status:</span>
          <span
            class="ml-1 px-1.5 py-0.5 rounded-sm font-medium {getStatusClass(
              detail.status,
            )}"
          >
            {detail.status}
          </span>
        </div>
        <div>
          <span class="text-content-faint">Model:</span>
          <span class="ml-1 text-content font-mono">
            {detail.options?.research_model ||
              (detail.options?.cheap_mode ? "mini" : "full")}
          </span>
        </div>
        <div>
          <span class="text-content-faint">Duration:</span>
          <span class="ml-1 text-content">
            {detail.duration_ms
              ? formatMs(detail.duration_ms)
              : metricsRecord?.duration_s
                ? `${metricsRecord.duration_s}s`
                : "—"}
          </span>
        </div>
        <div>
          <span class="text-content-faint">Cost:</span>
          <span class="ml-1 text-content font-semibold">
            {formatExactUsd(m.cost)}
          </span>
        </div>
        <div>
          <span class="text-content-faint">Tokens:</span>
          <span class="ml-1 text-content font-mono">
            {formatTokens(m.prompt)} / {formatTokens(m.completion)} ({formatTokens(
              m.total,
            )} total)
          </span>
        </div>
        <div>
          <span class="text-content-faint">Searches:</span>
          <span class="ml-1 text-content font-mono">{m.searches}</span>
        </div>
        <div class="col-span-2">
          <span class="text-content-faint">Time:</span>
          <span class="ml-1 text-content">
            {formatDate(detail.started_at, {
              dateStyle: "short",
              timeStyle: "short",
            })}
          </span>
        </div>
        {#if detail.options?.goal}
          <div class="col-span-2">
            <span class="text-content-faint">Goal:</span>
            <p
              class="mt-1 p-2 bg-surface-alt rounded-sm text-content text-[0.6875rem] font-mono whitespace-pre-wrap"
            >
              {detail.options.goal}
            </p>
          </div>
        {/if}
      </div>

      <!-- Execution Steps -->
      {#if detail.steps && detail.steps.length > 0}
        <div>
          <h4 class="text-xs font-semibold text-content-muted mb-2">
            Execution Steps
          </h4>
          <div class="space-y-1.5">
            {#each detail.steps as step}
              <div
                class="flex items-center justify-between text-xs p-2 rounded-sm bg-surface border border-stroke"
              >
                <div class="flex flex-col">
                  <span class="font-medium capitalize">
                    {step.label || step.name.replaceAll("_", " ")}
                  </span>
                  <span class="text-[0.625rem] text-content-faint mt-0.5">
                    {#if step.duration_ms}{formatMs(step.duration_ms)}{/if}
                    {#if step.prompt_tokens || step.completion_tokens}
                      · {formatTokens(step.prompt_tokens)}/{formatTokens(
                        step.completion_tokens,
                      )} tokens
                    {/if}
                    {#if step.estimated_usd}
                      · {formatUsd(step.estimated_usd)}
                    {/if}
                  </span>
                </div>
                <div class="flex items-center gap-2">
                  {#if step.progress_pct != null && step.status === "running"}
                    <span class="text-[0.625rem] text-content-faint">
                      {step.progress_pct}%
                    </span>
                  {/if}
                  <span
                    class="px-1.5 py-0.5 rounded-full text-[0.625rem] border {getStatusClass(
                      step.status,
                    )}"
                  >
                    {step.status}
                  </span>
                </div>
              </div>
            {/each}
          </div>
        </div>
      {/if}
    {/if}

    <!-- Logs -->
    <div
      class="border-t border-stroke pt-3 flex flex-col h-[55vh] max-h-[520px] min-h-[320px]"
    >
      <div class="flex items-center gap-2 justify-between mb-2">
        <h4 class="text-xs font-semibold text-content-muted">Execution Logs</h4>
        <div class="flex items-center gap-2">
          <!-- Log Search Input -->
          <input
            type="search"
            aria-label="Search logs"
            bind:value={logSearch}
            placeholder="Search logs..."
            class="text-[0.625rem] px-2 py-0.5 border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500 w-32"
          />
          <!-- Level filter -->
          <select
            bind:value={logLevel}
            class="text-[0.625rem] px-2 py-0.5 border border-stroke rounded-sm bg-surface text-content"
            aria-label="Filter logs by level"
          >
            <option value="all">All Levels</option>
            <option value="debug">Debug</option>
            <option value="info">Info</option>
            <option value="warning">Warning</option>
            <option value="error">Error</option>
          </select>
        </div>
      </div>

      {#if logsTruncated}
        <p class="mb-1 text-xs text-content-faint" role="status">
          Showing the newest {MAX_LOG_ENTRIES} log entries; older entries are omitted.
        </p>
      {/if}
      <div
        bind:this={logContainer}
        class="flex-1 overflow-auto rounded-lg bg-surface-alt border border-stroke p-2 font-mono text-[0.6875rem] space-y-1"
        role="log"
        on:scroll={handleLogScroll}
      >
        {#each filteredLogs as log}
          <div
            class="py-1 px-2 border-b border-stroke/40 whitespace-pre-wrap rounded-xs border-l-4 {getLogClass(
              log.level,
            )}"
          >
            <span class="text-content-faint">
              [{log.timestamp
                ? new Date(log.timestamp).toLocaleTimeString()
                : ""}]
            </span>
            <span class="font-semibold text-[0.625rem]">
              [{(log.level ?? "info").toUpperCase()}]
            </span>
            {log.message}
          </div>
        {/each}
        {#if filteredLogs.length === 0}
          <div class="py-12 text-center text-content-faint text-xs">
            No logs found
          </div>
        {/if}
      </div>
    </div>
  </div>
</div>
