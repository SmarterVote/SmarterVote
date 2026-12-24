import { fetchWithAuth } from "$lib/stores/apiStore";
import {
  API_TIMEOUT_SHORT,
  API_TIMEOUT_DEFAULT,
  API_TIMEOUT_ARTIFACT,
} from "$lib/config/constants";
import { PIPELINE_STEPS } from "$lib/types";
import type {
  RunInfo,
  RunOptions,
  RunHistoryItem,
  RaceRecord,
  RunStep,
  ChamberForecasts,
  ResearchCheckpoint,
  ResearchCheckpointInput,
  ResearchProgramStatus,
  LogEntry,
} from "$lib/types";
import type {
  ChamberForecastGenerateResponse,
  QueueResponse,
  RaceListResponse,
  RaceQueueResponse,
  RunsResponse,
} from "$lib/services/pipelineApiTypes";

/** Server-side cap on `GET /runs?limit=` (services/races-api/routers/runs.py). */
export const RUN_HISTORY_MAX_LIMIT = 500;
/** Each `/runs` call reads up to `limit` Firestore docs, so background polls stay small. */
export const RUN_HISTORY_POLL_LIMIT = 50;
/** Page size for `GET /runs/{id}/logs` (server caps at 5000). */
export const RUN_LOG_PAGE_SIZE = 1000;

export type RunLogsPage = {
  logs: LogEntry[];
  total: number;
  next_cursor?: string | null;
  has_more?: boolean;
};

export type {
  ChamberForecastGenerateResponse,
  QueueItem,
} from "$lib/services/pipelineApiTypes";

/** A non-2xx answer from the races API. */
export class ApiError extends Error {
  /** The server's own `detail`, or the full message when it sent none. */
  readonly detail: string;

  constructor(
    readonly status: number,
    message: string,
    body = "",
  ) {
    super(message);
    this.name = "ApiError";
    this.detail = message;
    try {
      const { detail } = JSON.parse(body) as { detail?: unknown };
      if (typeof detail === "string" && detail) this.detail = detail;
    } catch {
      // Not a JSON body; the message stands.
    }
  }
}

/** How a failure reads: "HTTP 400: Bad Request", that plus the body, or the body alone. */
type ErrorFormat = "status" | "status-and-body" | "body";

const post = (body?: unknown): RequestInit => ({
  method: "POST",
  ...(body === undefined
    ? {}
    : {
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
});

const racePath = (raceId: string) => `/api/races/${encodeURIComponent(raceId)}`;
const runPath = (runId: string) => `/runs/${encodeURIComponent(runId)}`;

export class PipelineApiService {
  constructor(private apiBase: string) {}

  private async send(
    path: string,
    timeout?: number,
    init: RequestInit = {},
    errorFormat: ErrorFormat = "status",
  ): Promise<Response> {
    const res = await fetchWithAuth(`${this.apiBase}${path}`, init, timeout);
    if (res.ok) return res;
    const prefix = `HTTP ${res.status}: `;
    if (errorFormat === "status")
      throw new ApiError(res.status, prefix + res.statusText);
    const body = await res.text().catch(() => "Unknown error");
    const text =
      errorFormat === "body"
        ? body
        : [res.statusText, body].filter(Boolean).join(". ");
    throw new ApiError(res.status, prefix + text, body);
  }

  private async request<T>(
    ...args: Parameters<PipelineApiService["send"]>
  ): Promise<T> {
    return (await this.send(...args)).json();
  }

  private normalizeRun(raw: RunInfo | Record<string, unknown>): RunInfo {
    const r = raw as RunInfo & Record<string, unknown>;
    const runId = String(r.run_id || r.id || "");
    const payloadRaceId = (r.payload as Record<string, unknown> | undefined)
      ?.race_id;
    const raceId =
      typeof r.race_id === "string"
        ? r.race_id
        : typeof payloadRaceId === "string"
          ? payloadRaceId
          : undefined;
    const options = r.options ?? {};
    const existingSteps = Array.isArray(r.steps) ? (r.steps as RunStep[]) : [];
    const enabledSteps =
      Array.isArray(options.enabled_steps) && options.enabled_steps.length
        ? options.enabled_steps
        : PIPELINE_STEPS.map((s) => s.id);
    const remainingSteps = Array.isArray(r.remaining_steps)
      ? r.remaining_steps.map(String)
      : undefined;
    const currentStep =
      typeof r.current_step === "string" ? r.current_step : undefined;
    const currentStepProgress =
      typeof r.current_step_progress === "number"
        ? r.current_step_progress
        : undefined;
    const status = (r.status || "pending") as RunInfo["status"];
    const steps = existingSteps.length
      ? existingSteps
      : PIPELINE_STEPS.map((step) => {
          const enabled = enabledSteps.includes(step.id);
          let stepStatus: RunStep["status"] = enabled ? "pending" : "skipped";
          if (
            enabled &&
            remainingSteps &&
            !remainingSteps.includes(step.id) &&
            step.id !== currentStep
          ) {
            stepStatus = "completed";
          }
          if (
            enabled &&
            step.id === currentStep &&
            (status === "running" || status === "pending")
          ) {
            stepStatus = "running";
          }
          if (status === "completed" && enabled) {
            stepStatus = "completed";
          }
          return {
            name: step.id,
            label: step.label,
            weight: step.weight,
            status: stepStatus,
            progress_pct:
              enabled && step.id === currentStep
                ? currentStepProgress
                : undefined,
          };
        });

    return {
      ...(r as RunInfo),
      run_id: runId,
      race_id: raceId,
      status,
      payload: r.payload ?? (raceId ? { race_id: raceId } : {}),
      options,
      progress: typeof r.progress === "number" ? r.progress : undefined,
      progress_message:
        typeof r.progress_message === "string" ? r.progress_message : undefined,
      current_step: currentStep ?? null,
      current_step_progress: currentStepProgress,
      remaining_steps: remainingSteps,
      steps,
    };
  }

  /**
   * One page of run history. `truncated` reports a full page, so older runs
   * may exist beyond it. Run docs carry neither steps[] nor logs[].
   */
  async loadRunHistoryPage(
    limit: number = RUN_HISTORY_POLL_LIMIT,
  ): Promise<{ runs: RunHistoryItem[]; truncated: boolean; limit: number }> {
    const effectiveLimit = Math.max(
      1,
      Math.min(Math.floor(limit), RUN_HISTORY_MAX_LIMIT),
    );
    const data = await this.request<RunsResponse>(
      `/runs?limit=${effectiveLimit}`,
      API_TIMEOUT_ARTIFACT,
    );
    const runs = data.runs || [];
    return {
      runs: runs.map((raw, index) => {
        const run = this.normalizeRun(raw);
        return {
          ...run,
          display_id: runs.length - index,
          updated_at: run.completed_at || run.started_at,
          last_step: run.current_step ?? undefined,
        } as RunHistoryItem;
      }),
      truncated: runs.length >= effectiveLimit,
      limit: effectiveLimit,
    };
  }

  /** Never deletes: the server answers 409 when the run has already finished. */
  async cancelRun(runId: string): Promise<void> {
    await this.send(
      `${runPath(runId)}/cancel`,
      API_TIMEOUT_SHORT,
      post(),
      "status-and-body",
    );
  }

  async getRunDetails(runId: string): Promise<RunInfo> {
    return this.normalizeRun(
      await this.request<RunInfo>(runPath(runId), API_TIMEOUT_DEFAULT),
    );
  }

  /** Only the logs created after `cursor` (opaque, from the previous page). */
  async getRunLogs(
    runId: string,
    cursor: string | null = null,
    limit: number = RUN_LOG_PAGE_SIZE,
  ): Promise<RunLogsPage> {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set("cursor", cursor);
    return this.request(`${runPath(runId)}/logs?${params}`, API_TIMEOUT_SHORT);
  }

  /**
   * The newest `keep` log entries, oldest first, plus the cursor to resume
   * forward polling from. `truncated` means older entries exist.
   */
  async getRunLogsTail(
    runId: string,
    keep: number,
  ): Promise<{
    logs: LogEntry[];
    next_cursor: string | null;
    truncated: boolean;
  }> {
    const limit = Math.max(1, Math.min(Math.floor(keep), 5000));
    const data = await this.request<RunLogsPage & { truncated?: boolean }>(
      `${runPath(runId)}/logs?tail=true&limit=${limit}`,
      API_TIMEOUT_SHORT,
    );
    return {
      logs: data.logs || [],
      next_cursor: data.next_cursor ?? null,
      truncated: Boolean(data.truncated),
    };
  }

  /** A sanitized, self-contained bundle for offline review. */
  async getRunDiagnostics(runId: string): Promise<Record<string, unknown>> {
    return this.request(`${runPath(runId)}/diagnostics`, API_TIMEOUT_ARTIFACT);
  }

  // Queue

  async loadQueue(): Promise<QueueResponse> {
    return this.request("/api/queue", API_TIMEOUT_SHORT);
  }

  /** `force` skips the graceful cancel and removes the item outright. */
  async removeQueueItem(itemId: string, force = false): Promise<void> {
    await this.send(
      `/api/queue/${encodeURIComponent(itemId)}${force ? "?force=true" : ""}`,
      API_TIMEOUT_SHORT,
      { method: "DELETE" },
      "status-and-body",
    );
  }

  async clearPendingQueue(): Promise<{ removed: number }> {
    return this.request("/api/queue/pending", undefined, { method: "DELETE" });
  }

  // Races

  async listRaces(): Promise<RaceRecord[]> {
    const data = await this.request<RaceListResponse>(
      "/api/races",
      API_TIMEOUT_DEFAULT,
    );
    return data.races || [];
  }

  /** Deletes the record and all associated data. */
  async deleteRaceRecord(raceId: string): Promise<void> {
    await this.send(racePath(raceId), API_TIMEOUT_DEFAULT, {
      method: "DELETE",
    });
  }

  async queueRaces(
    raceIds: string[],
    options: RunOptions = {},
  ): Promise<RaceQueueResponse> {
    return this.request(
      "/api/races/queue",
      undefined,
      post({ race_ids: raceIds, options }),
      "status-and-body",
    );
  }

  async cancelRace(raceId: string): Promise<void> {
    await this.send(`${racePath(raceId)}/cancel`, API_TIMEOUT_SHORT, post());
  }

  /** Re-read a race's status from storage, to recover one stuck in "running". */
  async recheckRace(raceId: string): Promise<{ race: RaceRecord }> {
    return this.request(
      `${racePath(raceId)}/recheck`,
      API_TIMEOUT_DEFAULT,
      post(),
    );
  }

  async publishRace(raceId: string): Promise<void> {
    await this.send(
      `${racePath(raceId)}/publish`,
      API_TIMEOUT_DEFAULT,
      post(),
      "status-and-body",
    );
  }

  async batchPublishRaces(raceIds: string[]): Promise<{
    published: string[];
    errors: Array<{ race_id: string; error: string }>;
  }> {
    return this.request(
      "/api/races/publish",
      API_TIMEOUT_ARTIFACT,
      post({ race_ids: raceIds }),
      "status-and-body",
    );
  }

  async unpublishRaceRecord(raceId: string): Promise<void> {
    await this.send(
      `${racePath(raceId)}/unpublish`,
      API_TIMEOUT_DEFAULT,
      post(),
      "status-and-body",
    );
  }

  // Research program

  async getResearchProgramStatus(): Promise<ResearchProgramStatus> {
    return this.request("/api/research/status", API_TIMEOUT_ARTIFACT);
  }

  async recordResearchCheckpoint(
    raceId: string,
    checkpoint: ResearchCheckpointInput,
  ): Promise<ResearchCheckpoint> {
    return this.request(
      `/api/research/checkpoints/${encodeURIComponent(raceId)}`,
      API_TIMEOUT_DEFAULT,
      { ...post(checkpoint), method: "PUT" },
      "body",
    );
  }

  // Chamber forecasts

  async getPublishedChamberForecasts(): Promise<ChamberForecasts> {
    return this.request(
      "/races/chamber_forecasts",
      API_TIMEOUT_SHORT,
      {},
      "body",
    );
  }

  async getChamberForecastDraft(): Promise<ChamberForecasts> {
    return this.request(
      "/api/races/chamber_forecasts/draft",
      API_TIMEOUT_SHORT,
      {},
      "body",
    );
  }

  /** Omit `model` for the server's default; that ID lives only in shared/model_catalog.py. */
  async generateChamberForecastDraft(
    model?: string,
  ): Promise<ChamberForecastGenerateResponse> {
    const trimmed = model?.trim();
    return this.request(
      "/api/races/chamber_forecasts/generate",
      120_000,
      post(trimmed ? { model: trimmed } : {}),
      "body",
    );
  }

  async publishChamberForecastDraft(): Promise<{
    message: string;
    updated_at?: string;
  }> {
    return this.request(
      "/api/races/chamber_forecasts/publish",
      API_TIMEOUT_DEFAULT,
      post(),
      "body",
    );
  }
}
