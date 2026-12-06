<script lang="ts">
  import { createEventDispatcher, onMount, onDestroy, tick } from "svelte";
  import { getStatusClass, getLogClass } from "$lib/utils/pipelineUtils";
  import type {
    RunHistoryItem,
    PipelineMetricsSummary,
    PipelineRunRecord,
    LogEntry,
    RunInfo,
  } from "$lib/types";
  import type {
    QueueItem,
    PipelineApiService,
  } from "$lib/services/pipelineApiService";
  import { analyticsService } from "$lib/services/analyticsService";
  import { MAX_LOG_ENTRIES } from "$lib/config/constants";
  import { RUN_HISTORY_MAX_LIMIT } from "$lib/services/pipelineApiService";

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

  // Date/Time Range Filter
  const TIME_RANGES = [
    { label: "1h", value: 1 },
    { label: "6h", value: 6 },
    { label: "24h", value: 24 },
    { label: "7d", value: 168 },
    { label: "30d", value: 720 },
  ];
  let selectedHours = 24;
  $: rangeLabel =
    TIME_RANGES.find((r) => r.value === selectedHours)?.label ??
    `${selectedHours}h`;

  let pipelineSummary: PipelineMetricsSummary | null = null;
  let pipelineRecords: PipelineRunRecord[] = [];
  $: metricsByRunId = new Map(
    pipelineRecords.map((record) => [record.run_id, record]),
  );
  let loadingMetrics = true;
  let metricsError = "";

  // Logs drawer state
  let selectedRunId: string | null = null;
  let selectedRunRaceId: string | null = null;
  let selectedRunDetail: RunInfo | null = null;
  let drawerLogs: LogEntry[] = [];
  let drawerLogFilter: "all" | "debug" | "info" | "warning" | "error" = "all";
  let logSearchQuery = "";
  let loadingDrawerDetails = false;
  let drawerError = "";
  let drawerLogsTruncated = false;
  let logContainer: HTMLDivElement;
  let drawerEl: HTMLDivElement | null = null;
  let drawerOpener: HTMLElement | null = null;
  let lastRenderedLogCount = 0;
  let shouldAutoScrollLogs = true;
  let destroyed = false;
  // Each drawer open gets its own session so late responses from a previous
  // run (or a closed drawer) can never write into the current one.
  type DrawerSession = {
    runId: string;
    cursor: string | null;
    seenLogKeys: Set<string>;
    timer: ReturnType<typeof setTimeout> | null;
    inFlight: boolean;
    active: boolean;
  };
  let drawerSession: DrawerSession | null = null;
  const LOG_POLL_MS = 5000;

  // History list filtering
  let runSearchQuery = "";
  let runStatusFilter = "all";
  let runModeFilter = "all"; // 'all', 'cheap', 'full'
  let runModelNameFilter = "all";

  $: canLoadMore = historyTruncated && historyLimit < RUN_HISTORY_MAX_LIMIT;
  $: historyFiltersActive =
    runSearchQuery.trim() !== "" ||
    runStatusFilter !== "all" ||
    runModeFilter !== "all" ||
    runModelNameFilter !== "all";
  // Filters over a truncated page would silently miss older matches, so the
  // first filter use widens the window once (one larger read, not per poll).
  let autoLoadedForFilters = false;
  $: if (historyFiltersActive && canLoadMore && !autoLoadedForFilters) {
    autoLoadedForFilters = true;
    dispatch("load-more");
  }

  // Actions
  /** Runs with a cancel request in flight (several can be cancelled at once). */
  let cancellingRunIds = new Set<string>();
  /**
   * Runs the server confirmed cancelled, shown as cancelled immediately while
   * the follow-up refresh catches up.
   */
  let locallyCancelledRunIds = new Set<string>();
  let followUpRefreshTimer: ReturnType<typeof setTimeout> | null = null;
  const CANCEL_FOLLOW_UP_MS = 3000;
  let downloadingDiagnosticsRunId: string | null = null;
  let actionError = "";
  let actionNotice = "";

  type RunMetricFields = RunHistoryItem & {
    estimated_usd?: number;
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    invocation_run_ids?: string[];
  };

  $: filteredDrawerLogs = drawerLogs.filter((log) => {
    const matchesLevel =
      drawerLogFilter === "all" || log.level === drawerLogFilter;
    const matchesQuery =
      !logSearchQuery ||
      log.message.toLowerCase().includes(logSearchQuery.toLowerCase());
    return matchesLevel && matchesQuery;
  });

  // Follow live logs only while the viewer is already near the bottom.
  $: if (
    logContainer &&
    filteredDrawerLogs.length !== lastRenderedLogCount &&
    shouldAutoScrollLogs
  ) {
    setTimeout(() => {
      if (logContainer) {
        logContainer.scrollTop = logContainer.scrollHeight;
      }
    }, 50);
    lastRenderedLogCount = filteredDrawerLogs.length;
  } else if (filteredDrawerLogs.length !== lastRenderedLogCount) {
    lastRenderedLogCount = filteredDrawerLogs.length;
  }

  $: selectedMetricsRecord = pipelineRecords.find(
    (r) => r.run_id === selectedRunId,
  );

  // Dynamic list of specific models present in history
  $: uniqueModels = (() => {
    const models = new Set<string>();
    for (const r of runs) {
      const model = r.options?.research_model;
      if (model) models.add(model);
    }
    return Array.from(models).sort();
  })();

  // Metrics Derived
  $: topModels = (() => {
    const counts: Record<string, number> = {};
    for (const rec of pipelineRecords) {
      if (rec.model) {
        const sm = shortModel(rec.model);
        counts[sm] = (counts[sm] ?? 0) + 1;
      }
    }
    return Object.entries(counts).sort((a, b) => b[1] - a[1]);
  })();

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

  function handleRangeChange(hours: number) {
    selectedHours = hours;
    void fetchMetrics(hours);
  }

  function logKey(log: LogEntry): string {
    return log.id
      ? `id:${log.id}`
      : `${log.timestamp}|${log.level}|${log.message}`;
  }

  function appendLogs(session: DrawerSession, incoming: LogEntry[]) {
    const fresh = incoming.filter((log) => {
      const key = logKey(log);
      if (session.seenLogKeys.has(key)) return false;
      session.seenLogKeys.add(key);
      return true;
    });
    if (!fresh.length) return;
    // A long run polls for hours; without a cap the drawer grows without
    // bound and the tab eventually stalls.
    const merged = [...drawerLogs, ...fresh];
    if (merged.length > MAX_LOG_ENTRIES) {
      drawerLogsTruncated = true;
      drawerLogs = merged.slice(-MAX_LOG_ENTRIES);
      // Keep the dedupe set in step with the trimmed list so it cannot grow
      // for hours. Forward cursor polling never re-sends trimmed entries.
      session.seenLogKeys = new Set(drawerLogs.map(logKey));
    } else {
      drawerLogs = merged;
    }
  }

  function isCurrent(session: DrawerSession): boolean {
    return (
      !destroyed &&
      session.active &&
      drawerSession === session &&
      selectedRunId === session.runId
    );
  }

  function stopDrawerSession() {
    if (!drawerSession) return;
    drawerSession.active = false;
    if (drawerSession.timer) clearTimeout(drawerSession.timer);
    drawerSession.timer = null;
    drawerSession = null;
  }

  function isActiveStatus(status: string | undefined): boolean {
    return status === "running" || status === "pending";
  }

  function schedulePoll(session: DrawerSession) {
    if (!isCurrent(session)) return;
    session.timer = setTimeout(() => void pollDrawer(session), LOG_POLL_MS);
  }

  async function pollDrawer(session: DrawerSession) {
    session.timer = null;
    if (!isCurrent(session) || !apiService || session.inFlight) return;
    session.inFlight = true;
    let keepPolling = true;
    try {
      const detail = await apiService.getRunDetails(session.runId);
      if (!isCurrent(session)) return;
      selectedRunDetail = detail;
      const page = await apiService.getRunLogs(session.runId, session.cursor);
      if (!isCurrent(session)) return;
      session.cursor = page.next_cursor ?? session.cursor;
      appendLogs(session, page.logs || []);
      // Drain any backlog immediately instead of waiting a full interval.
      if (page.has_more && (page.logs || []).length) {
        session.timer = setTimeout(() => void pollDrawer(session), 0);
        return;
      }
      keepPolling = isActiveStatus(detail.status);
    } catch (err) {
      console.error("Error polling logs/details:", err);
    } finally {
      session.inFlight = false;
    }
    if (keepPolling) schedulePoll(session);
  }

  async function openRunDrawer(
    runId: string,
    raceId: string | null,
    opener?: EventTarget | null,
  ) {
    if (!selectedRunId && opener instanceof HTMLElement) drawerOpener = opener;
    else if (!selectedRunId && typeof document !== "undefined") {
      drawerOpener =
        document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
    }
    stopDrawerSession();
    const session: DrawerSession = {
      runId,
      cursor: null,
      seenLogKeys: new Set(),
      timer: null,
      inFlight: true,
      active: true,
    };
    drawerSession = session;
    selectedRunId = runId;
    selectedRunRaceId = raceId;
    selectedRunDetail = null;
    drawerLogs = [];
    drawerLogsTruncated = false;
    lastRenderedLogCount = 0;
    shouldAutoScrollLogs = true;
    drawerError = "";
    loadingDrawerDetails = true;
    void tick().then(focusDrawer);

    try {
      if (!apiService) {
        drawerError = "API service not available";
        return;
      }
      const detail = await apiService.getRunDetails(runId);
      if (!isCurrent(session)) return;
      selectedRunDetail = detail;

      // One bounded tail request: the newest entries, oldest-first, plus the
      // cursor to continue forward polling from.
      const tail = await apiService.getRunLogsTail(runId, MAX_LOG_ENTRIES);
      if (!isCurrent(session)) return;
      session.cursor = tail.next_cursor;
      drawerLogsTruncated = tail.truncated;
      appendLogs(session, tail.logs);
    } catch (err) {
      if (isCurrent(session)) drawerError = String(err);
    } finally {
      session.inFlight = false;
      if (isCurrent(session)) {
        loadingDrawerDetails = false;
        if (!drawerError && isActiveStatus(selectedRunDetail?.status)) {
          schedulePoll(session);
        }
      }
    }
  }

  function closeRunDrawer() {
    stopDrawerSession();
    selectedRunId = null;
    selectedRunRaceId = null;
    selectedRunDetail = null;
    drawerLogs = [];
    lastRenderedLogCount = 0;
    shouldAutoScrollLogs = true;
    loadingDrawerDetails = false;
    const opener = drawerOpener;
    drawerOpener = null;
    if (opener && opener.isConnected) void tick().then(() => opener.focus());
  }

  function focusableIn(root: HTMLElement): HTMLElement[] {
    return Array.from(
      root.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => !el.hasAttribute("inert"));
  }

  function focusDrawer() {
    if (!drawerEl) return;
    if (drawerEl.contains(document.activeElement)) return;
    drawerEl.focus();
  }

  function handleDrawerKeydown(event: KeyboardEvent) {
    if (!drawerEl) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeRunDrawer();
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
    if (!logContainer) return;
    const distanceFromBottom =
      logContainer.scrollHeight -
      logContainer.scrollTop -
      logContainer.clientHeight;
    shouldAutoScrollLogs = distanceFromBottom < 48;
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
    const active = queueItems.filter(
      (q) => q.status === "running" || q.status === "pending",
    );
    return (
      active.find((q) => q.run_id === runId) ??
      active.find(
        (q) =>
          (q.run_id && chain.has(q.run_id)) ||
          (q.parent_run_id && chain.has(q.parent_run_id)),
      )
    );
  }

  function httpStatus(err: unknown): number | null {
    const match = /HTTP (\d{3})/.exec(
      err instanceof Error ? err.message : String(err),
    );
    return match ? Number(match[1]) : null;
  }

  /** The server's `detail` from an error thrown by the API service. */
  function serverDetail(err: unknown): string {
    const message = err instanceof Error ? err.message : String(err);
    const jsonStart = message.indexOf("{");
    if (jsonStart >= 0) {
      try {
        const parsed = JSON.parse(message.slice(jsonStart)) as {
          detail?: unknown;
        };
        if (typeof parsed.detail === "string" && parsed.detail)
          return parsed.detail;
      } catch {
        /* fall through to the raw message */
      }
    }
    return message;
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
    if (selectedRunId === runId && selectedRunDetail) {
      selectedRunDetail = { ...selectedRunDetail, status: "cancelled" };
    }
  }

  /**
   * Cancel only — never deletes. Rows that exist only in the queue (no run
   * doc yet) are cancelled through the queue item endpoint, as are collapsed
   * continuation rows whose run doc is not written yet (the cancel endpoint
   * answers 404 for those).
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
          if (httpStatus(err) !== 404 || !queueItem) throw err;
          await apiService.removeQueueItem(queueItem.id);
        }
      }
      markCancelledLocally(runId);
      actionNotice = `Cancelled run ${runId}.`;
      dispatch("refresh");
      scheduleFollowUpRefresh();
      void fetchMetrics();
    } catch (err) {
      const status = httpStatus(err);
      const detail = serverDetail(err);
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
    if (run) return raceId(run);
    return queueItems.find((q) => q.run_id === runId)?.race_id ?? "";
  }

  async function handleDownloadDiagnostics(runId: string) {
    if (!apiService) return;
    downloadingDiagnosticsRunId = runId;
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
      downloadingDiagnosticsRunId = null;
    }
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

  function getRunMetrics(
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

  function timeAgo(iso: string): string {
    if (!iso) return "";
    const diff = Date.now() - new Date(iso).getTime();
    if (diff < 90000) return "just now";
    if (diff < 3600000) return `${Math.floor(diff / 60000)}m ago`;
    if (diff < 86400000) return `${Math.floor(diff / 3600000)}h ago`;
    return `${Math.floor(diff / 86400000)}d ago`;
  }

  function formatMs(ms?: number): string {
    if (!ms) return "";
    if (ms < 60000) return `${Math.round(ms / 1000)}s`;
    const totalSeconds = Math.round(ms / 1000);
    const m = Math.floor(totalSeconds / 60);
    const s = totalSeconds % 60;
    return s ? `${m}m ${s}s` : `${m}m`;
  }

  function formatUsd(n: number | null | undefined) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "-";
    return n < 0.001 ? "<$0.001" : `$${n.toFixed(4)}`;
  }

  function formatExactUsd(n: number | null | undefined) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "-";
    return `$${n.toFixed(6)}`;
  }

  function formatTokens(n?: number): string {
    if (n === undefined || n === null) return "-";
    if (n < 1000) return String(n);
    return `${(n / 1000).toFixed(1)}k`;
  }

  function shortModel(m: string): string {
    if (!m) return "";
    return m.replace(/^openai\/|^google\/|^anthropic\//, "");
  }

  function formatDate(s?: string) {
    if (!s) return "-";
    return new Date(s).toLocaleString(undefined, {
      dateStyle: "short",
      timeStyle: "short",
    });
  }

  function raceId(run: RunHistoryItem | QueueItem): string {
    if ("payload" in run)
      return (run.payload?.race_id as string) ?? run.run_id ?? "—";
    return run.race_id ?? "—";
  }

  function modelLabel(run: RunHistoryItem): string {
    if (run.options?.research_model) return String(run.options.research_model);
    if (run.options?.cheap_mode === false) return "full";
    return "mini";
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
      runs
        .filter((r) => r.status === "running" || r.status === "pending")
        .map((r) => r.run_id),
    );
    for (const q of queueItems) {
      if ((q.status === "running" || q.status === "pending") && q.run_id)
        stillActive.add(q.run_id);
    }
    const kept = [...locallyCancelledRunIds].filter((id) =>
      stillActive.has(id),
    );
    if (kept.length !== locallyCancelledRunIds.size)
      locallyCancelledRunIds = new Set(kept);
  }
  $: displayRuns = locallyCancelledRunIds.size
    ? runs.map((r) =>
        locallyCancelledRunIds.has(r.run_id) &&
        (r.status === "running" || r.status === "pending")
          ? ({ ...r, status: "cancelled" } as RunHistoryItem)
          : r,
      )
    : runs;
  $: liveRunIds = new Set(
    queueItems
      .filter((q) => q.status === "running" || q.status === "pending")
      .map((q) => q.run_id)
      .filter((id): id is string => !!id && !locallyCancelledRunIds.has(id)),
  );
  $: continuationParentRunIds = new Set(
    queueItems.map((q) => q.parent_run_id).filter(Boolean),
  );
  $: activeQueueItems = queueItems.filter(
    (q) =>
      (q.status === "running" || q.status === "pending") &&
      !continuationParentRunIds.has(q.run_id) &&
      !(q.run_id && locallyCancelledRunIds.has(q.run_id)),
  );

  $: activeQueueRuns = activeQueueItems
    .filter(
      (q) =>
        (q.status === "running" || q.status === "pending") &&
        q.run_id &&
        !displayRuns.some((r) => r.run_id === q.run_id),
    )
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
        (r.status === "running" ||
          r.status === "pending" ||
          liveRunIds.has(r.run_id)) &&
        !continuationParentRunIds.has(r.run_id),
    ),
    ...activeQueueRuns,
  ];
  $: pendingQueue = activeQueueItems.filter((q) => q.status === "pending");
  $: historicalRuns = displayRuns.filter(
    (r) =>
      r.status !== "running" &&
      r.status !== "pending" &&
      !liveRunIds.has(r.run_id),
  );

  // Filtered lists
  $: filteredHistoricalRuns = historicalRuns.filter((r) => {
    // 1. Search Query
    if (runSearchQuery) {
      const q = runSearchQuery.toLowerCase();
      const matchRace =
        r.race_id?.toLowerCase().includes(q) ||
        (r.payload?.race_id as string)?.toLowerCase().includes(q);
      const matchRun = r.run_id?.toLowerCase().includes(q);
      if (!matchRace && !matchRun) return false;
    }
    // 2. Status Filter
    if (runStatusFilter !== "all" && r.status !== runStatusFilter) {
      return false;
    }
    // 3. Mode Filter
    if (runModeFilter !== "all") {
      const isCheap = r.options?.cheap_mode !== false;
      if (runModeFilter === "cheap" && !isCheap) return false;
      if (runModeFilter === "full" && isCheap) return false;
    }
    // 4. Model Name Filter
    if (runModelNameFilter !== "all") {
      if (r.options?.research_model !== runModelNameFilter) return false;
    }
    return true;
  });

  $: filteredActiveRuns = activeRuns.filter((r) => {
    if (runSearchQuery) {
      const q = runSearchQuery.toLowerCase();
      const matchRace =
        r.race_id?.toLowerCase().includes(q) ||
        (r.payload?.race_id as string)?.toLowerCase().includes(q);
      const matchRun = r.run_id?.toLowerCase().includes(q);
      if (!matchRace && !matchRun) return false;
    }
    return true;
  });

  // Dynamic aggregations for filtered runs
  $: aggregations = (() => {
    let totalCost = 0;
    let totalDurationMs = 0;
    let durationCount = 0;
    let totalTokens = 0;
    let totalSearches = 0;

    for (const r of filteredHistoricalRuns) {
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

  // Lineage path calculation
  $: lineageRunIds = (() => {
    if (!selectedRunId) return [];
    const activeRunId = selectedRunId;
    const matchingRun = runs.find((r) => {
      const runWithLineage = r as RunMetricFields;
      return (
        r.run_id === activeRunId ||
        runWithLineage.invocation_run_ids?.includes(activeRunId)
      );
    }) as RunMetricFields | undefined;
    return matchingRun?.invocation_run_ids || [];
  })();

  onMount(() => {
    void fetchMetrics();
  });

  onDestroy(() => {
    destroyed = true;
    if (followUpRefreshTimer) clearTimeout(followUpRefreshTimer);
    stopDrawerSession();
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
            <svg
              class="animate-spin h-4 w-4"
              xmlns="http://www.w3.org/2000/svg"
              fill="none"
              viewBox="0 0 24 24"
            >
              <circle
                class="opacity-25"
                cx="12"
                cy="12"
                r="10"
                stroke="currentColor"
                stroke-width="4"
              />
              <path
                class="opacity-75"
                fill="currentColor"
                d="m4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
              />
            </svg>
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
          <svg
            class="animate-spin h-4 w-4"
            xmlns="http://www.w3.org/2000/svg"
            fill="none"
            viewBox="0 0 24 24"
          >
            <circle
              class="opacity-25"
              cx="12"
              cy="12"
              r="10"
              stroke="currentColor"
              stroke-width="4"
            />
            <path
              class="opacity-75"
              fill="currentColor"
              d="m4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
            />
          </svg>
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

  <!-- Time range selector & Metrics Section -->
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

    {#if loadingMetrics}
      <!-- Skeleton Loaders -->
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-4 animate-pulse">
        {#each Array(4) as _}
          <div class="card p-4 space-y-2">
            <div class="h-3 bg-surface-alt rounded-sm w-2/3"></div>
            <div class="h-6 bg-surface-alt rounded-sm w-1/2"></div>
          </div>
        {/each}
      </div>
    {:else if metricsError}
      <div
        class="card p-4 flex flex-col items-center justify-center text-center space-y-3"
      >
        <p class="text-sm text-red-600">
          Failed to load pipeline analytics: {metricsError}
        </p>
        <button
          type="button"
          class="px-4 py-2 text-sm bg-red-600 text-white rounded-lg hover:bg-red-700 transition-colors font-medium shadow-xs"
          on:click={() => fetchMetrics(selectedHours)}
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
            {pipelineSummary
              ? pipelineSummary.total_runs.toLocaleString()
              : "-"}
          </p>
        </div>
        <div class="card p-4">
          <p
            class="text-xs font-medium text-content-subtle uppercase tracking-wide"
          >
            Avg Cost / Run
          </p>
          {#if pipelineSummary && (pipelineSummary.cheap_runs > 0 || pipelineSummary.full_runs > 0)}
            <div class="space-y-1">
              {#if pipelineSummary.cheap_runs > 0}
                <div class="flex items-center justify-between">
                  <span
                    class="text-xs px-1.5 py-0.5 rounded-sm bg-blue-100 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300"
                  >
                    cheap
                  </span>
                  <span class="text-sm font-bold text-content">
                    {formatUsd(pipelineSummary.avg_cheap_usd)}
                  </span>
                </div>
              {/if}
              {#if pipelineSummary.full_runs > 0}
                <div class="flex items-center justify-between">
                  <span
                    class="text-xs px-1.5 py-0.5 rounded-sm bg-purple-100 dark:bg-purple-900/30 text-purple-700 dark:text-purple-300"
                  >
                    full
                  </span>
                  <span class="text-sm font-bold text-content">
                    {formatUsd(pipelineSummary.avg_full_usd)}
                  </span>
                </div>
              {/if}
            </div>
          {:else}
            <p class="mt-1 text-2xl font-bold text-content">
              {pipelineSummary ? formatUsd(pipelineSummary.avg_usd) : "-"}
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
            {pipelineSummary && pipelineSummary.avg_usd_per_candidate > 0
              ? formatUsd(pipelineSummary.avg_usd_per_candidate)
              : "-"}
          </p>
          {#if pipelineSummary && pipelineSummary.avg_usd_per_candidate > 0}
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
            {pipelineSummary
              ? `${(pipelineSummary.success_rate * 100).toFixed(1)}%`
              : "-"}
          </p>
        </div>
      </div>

      <!-- Mode run count bar -->
      {#if pipelineSummary && pipelineSummary.total_runs > 0 && (pipelineSummary.cheap_runs > 0 || pipelineSummary.full_runs > 0)}
        <div class="card p-3 flex items-center gap-4 flex-wrap">
          <span class="text-xs text-content-muted shrink-0">Run modes:</span>
          {#if pipelineSummary.cheap_runs > 0}
            <div class="flex items-center gap-1.5">
              <span class="w-2.5 h-2.5 rounded-xs bg-blue-500 inline-block"
              ></span>
              <span class="text-xs text-content-muted">
                <strong>{pipelineSummary.cheap_runs}</strong> cheap ({formatUsd(
                  pipelineSummary.avg_cheap_usd,
                )} avg)
              </span>
            </div>
          {/if}
          {#if pipelineSummary.full_runs > 0}
            <div class="flex items-center gap-1.5">
              <span class="w-2.5 h-2.5 rounded-xs bg-purple-500 inline-block"
              ></span>
              <span class="text-xs text-content-muted">
                <strong>{pipelineSummary.full_runs}</strong> full ({formatUsd(
                  pipelineSummary.avg_full_usd,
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
              aria-label="Open run details for {raceId(run)}"
              on:click={(e) =>
                openRunDrawer(run.run_id, raceId(run), e.currentTarget)}
            >
              <span class="flex items-center gap-3">
                {#if run.status === "running"}
                  <svg
                    class="animate-spin h-4 w-4 text-blue-500 shrink-0"
                    xmlns="http://www.w3.org/2000/svg"
                    fill="none"
                    viewBox="0 0 24 24"
                  >
                    <circle
                      class="opacity-25"
                      cx="12"
                      cy="12"
                      r="10"
                      stroke="currentColor"
                      stroke-width="4"
                    />
                    <path
                      class="opacity-75"
                      fill="currentColor"
                      d="m4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                    />
                  </svg>
                {/if}
                <span
                  class="font-mono text-sm font-medium text-content flex-1 truncate"
                >
                  {raceId(run)}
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
              aria-label="Cancel run for {raceId(run)}"
              on:click={() => handleCancelRun(run.run_id)}
            >
              {#if cancellingRunIds.has(run.run_id)}
                <svg
                  class="animate-spin h-3 w-3"
                  xmlns="http://www.w3.org/2000/svg"
                  fill="none"
                  viewBox="0 0 24 24"
                >
                  <circle
                    class="opacity-25"
                    cx="12"
                    cy="12"
                    r="10"
                    stroke="currentColor"
                    stroke-width="4"
                  />
                  <path
                    class="opacity-75"
                    fill="currentColor"
                    d="m4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                  />
                </svg>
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

  <!-- History section with Filters & Aggregations -->
  <section class="space-y-4">
    <div class="flex items-center justify-between">
      <h3
        class="text-xs font-semibold uppercase tracking-wider text-content-muted"
      >
        History ({filteredHistoricalRuns.length})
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
          bind:value={runSearchQuery}
          placeholder="Filter history by Race ID or Run ID..."
          class="w-full px-3 py-1.5 text-xs border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500"
        />
      </div>

      <!-- Status Dropdown -->
      <select
        aria-label="Filter run history by status"
        bind:value={runStatusFilter}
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
        bind:value={runModeFilter}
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
          bind:value={runModelNameFilter}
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
    {#if filteredHistoricalRuns.length > 0}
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

    {#if filteredHistoricalRuns.length === 0}
      <div class="card p-8 text-center text-content-muted text-sm">
        No matching historical runs found.
      </div>
    {:else}
      <div class="card p-0 divide-y divide-stroke">
        {#each filteredHistoricalRuns as run}
          {@const metrics = getRunMetrics(run, metricsByRunId)}
          <button
            type="button"
            class="block w-full text-left px-4 py-3 hover:bg-surface-alt transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-blue-500"
            on:click={(e) =>
              openRunDrawer(run.run_id, raceId(run), e.currentTarget)}
          >
            <span class="flex items-center gap-3">
              <span
                class="font-mono text-sm font-medium text-content flex-1 truncate"
              >
                {raceId(run)}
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
                  · {metrics.searches} search{metrics.searches === 1
                    ? ""
                    : "es"}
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
</div>

<!-- Logs / Details Side Drawer -->
{#if selectedRunId}
  <!-- Backdrop: pointer-only close; keyboard users have Escape and the close button. -->
  <!-- svelte-ignore a11y-no-static-element-interactions -->
  <!-- svelte-ignore a11y-click-events-have-key-events -->
  <div
    class="fixed inset-0 bg-black/45 backdrop-blur-xs z-40"
    on:click={closeRunDrawer}
  ></div>
  <div
    bind:this={drawerEl}
    class="fixed inset-y-0 right-0 w-full max-w-2xl bg-surface border-l border-stroke shadow-2xl z-50 flex flex-col transition-transform duration-300 focus:outline-hidden"
    role="dialog"
    aria-modal="true"
    aria-labelledby="run-drawer-title"
    tabindex="-1"
    on:keydown={handleDrawerKeydown}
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
          Run Logs: {selectedRunId}
        </h3>
        {#if selectedRunRaceId}
          <p class="text-xs text-content-subtle font-mono">
            {selectedRunRaceId}
          </p>
        {/if}
      </div>
      <div class="flex items-center gap-2">
        <button
          type="button"
          class="px-2.5 py-1 text-xs border border-violet-200 dark:border-violet-800 text-violet-700 dark:text-violet-300 hover:bg-violet-50 dark:hover:bg-violet-900/10 rounded-sm transition-colors font-medium whitespace-nowrap"
          disabled={downloadingDiagnosticsRunId === selectedRunId}
          on:click={() => handleDownloadDiagnostics(selectedRunId ?? "")}
          title="Download a sanitized run, queue, log, metrics, and draft bundle"
        >
          {downloadingDiagnosticsRunId === selectedRunId
            ? "Exporting..."
            : "Export diagnostics"}
        </button>
        {#if selectedRunDetail && (selectedRunDetail.status === "running" || selectedRunDetail.status === "pending")}
          <button
            type="button"
            class="px-2.5 py-1 text-xs border border-red-200 dark:border-red-800 text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-900/10 rounded-sm transition-colors font-medium whitespace-nowrap flex items-center gap-1"
            disabled={selectedRunId !== null &&
              cancellingRunIds.has(selectedRunId)}
            on:click={() => handleCancelRun(selectedRunId ?? "")}
          >
            {#if selectedRunId !== null && cancellingRunIds.has(selectedRunId)}
              <svg
                class="animate-spin h-3 w-3"
                xmlns="http://www.w3.org/2000/svg"
                fill="none"
                viewBox="0 0 24 24"
              >
                <circle
                  class="opacity-25"
                  cx="12"
                  cy="12"
                  r="10"
                  stroke="currentColor"
                  stroke-width="4"
                />
                <path
                  class="opacity-75"
                  fill="currentColor"
                  d="m4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                />
              </svg>
            {/if}
            Cancel Run
          </button>
        {/if}
        <button
          type="button"
          aria-label="Close run details"
          class="p-1.5 rounded-lg hover:bg-surface-alt text-content-muted hover:text-content transition-colors"
          on:click={closeRunDrawer}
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
          {#if id === selectedRunId}
            <span
              class="px-1.5 py-0.5 bg-blue-100 dark:bg-blue-900 text-blue-800 dark:text-blue-200 rounded-sm font-bold"
            >
              {id}
            </span>
          {:else}
            <button
              type="button"
              class="px-1.5 py-0.5 hover:bg-surface text-blue-600 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300 rounded-sm underline decoration-dotted transition-colors"
              on:click={() => void openRunDrawer(id, selectedRunRaceId)}
            >
              {id}
            </button>
          {/if}
        {/each}
      </div>
    {/if}

    <!-- Drawer Content -->
    <div class="flex-1 overflow-y-auto p-4 space-y-4">
      {#if loadingDrawerDetails}
        <div class="animate-pulse space-y-4">
          <div class="h-20 bg-surface-alt rounded-sm"></div>
          <div class="h-10 bg-surface-alt rounded-sm w-1/3"></div>
          <div class="space-y-2">
            <div class="h-4 bg-surface-alt rounded-sm"></div>
            <div class="h-4 bg-surface-alt rounded-sm w-5/6"></div>
          </div>
        </div>
      {:else if drawerError}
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
          <p class="text-xs opacity-80">{drawerError}</p>
          <button
            type="button"
            class="px-3 py-1.5 text-xs bg-red-600 hover:bg-red-700 text-white rounded-sm transition-colors font-medium shadow-xs"
            on:click={() =>
              openRunDrawer(selectedRunId ?? "", selectedRunRaceId)}
          >
            Retry
          </button>
        </div>
      {:else if selectedRunDetail}
        {@const m = getRunMetrics(selectedRunDetail, metricsByRunId)}
        <!-- Metadata cards -->
        <div class="card p-3 grid grid-cols-2 gap-3 text-xs">
          <div>
            <span class="text-content-faint">Status:</span>
            <span
              class="ml-1 px-1.5 py-0.5 rounded-sm font-medium {getStatusClass(
                selectedRunDetail.status,
              )}"
            >
              {selectedRunDetail.status}
            </span>
          </div>
          <div>
            <span class="text-content-faint">Model:</span>
            <span class="ml-1 text-content font-mono">
              {selectedRunDetail.options?.research_model ||
                (selectedRunDetail.options?.cheap_mode ? "mini" : "full")}
            </span>
          </div>
          <div>
            <span class="text-content-faint">Duration:</span>
            <span class="ml-1 text-content">
              {selectedRunDetail.duration_ms
                ? formatMs(selectedRunDetail.duration_ms)
                : selectedMetricsRecord?.duration_s
                  ? `${selectedMetricsRecord.duration_s}s`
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
              {formatDate(selectedRunDetail.started_at)}
            </span>
          </div>
          {#if selectedRunDetail.options?.goal}
            <div class="col-span-2">
              <span class="text-content-faint">Goal:</span>
              <p
                class="mt-1 p-2 bg-surface-alt rounded-sm text-content text-[0.6875rem] font-mono whitespace-pre-wrap"
              >
                {selectedRunDetail.options.goal}
              </p>
            </div>
          {/if}
        </div>

        <!-- Execution Steps -->
        {#if selectedRunDetail.steps && selectedRunDetail.steps.length > 0}
          <div>
            <h4 class="text-xs font-semibold text-content-muted mb-2">
              Execution Steps
            </h4>
            <div class="space-y-1.5">
              {#each selectedRunDetail.steps as step}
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
          <h4 class="text-xs font-semibold text-content-muted">
            Execution Logs
          </h4>
          <div class="flex items-center gap-2">
            <!-- Log Search Input -->
            <input
              type="search"
              aria-label="Search logs"
              bind:value={logSearchQuery}
              placeholder="Search logs..."
              class="text-[0.625rem] px-2 py-0.5 border border-stroke rounded-sm bg-surface text-content focus:outline-hidden focus:border-blue-500 w-32"
            />
            <!-- Level filter -->
            <select
              bind:value={drawerLogFilter}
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

        {#if drawerLogsTruncated}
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
          {#each filteredDrawerLogs as log}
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
          {#if filteredDrawerLogs.length === 0}
            <div class="py-12 text-center text-content-faint text-xs">
              No logs found
            </div>
          {/if}
        </div>
      </div>
    </div>
  </div>
{/if}
