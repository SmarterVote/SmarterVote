import type { ChamberForecasts, RaceRecord, RunInfo } from "$lib/types";

export interface RunsResponse {
  runs: RunInfo[];
}

export interface QueueItem {
  id: string;
  race_id: string;
  status:
    "pending" | "running" | "completed" | "failed" | "cancelled" | "continued";
  options: Record<string, unknown>;
  run_id?: string;
  created_at: string;
  started_at?: string;
  completed_at?: string;
  error?: string;
  parent_run_id?: string;
  parent_queue_item_id?: string;
  is_continuation?: boolean;
}

export interface QueueResponse {
  items: QueueItem[];
  running: boolean;
  pending: number;
}

export interface RaceListResponse {
  races: RaceRecord[];
}

export interface RaceQueueResponse {
  added: RaceRecord[];
  errors: Array<{ race_id: string; error: string }>;
}

export interface ChamberForecastGenerateResponse {
  message: string;
  updated_at: string;
  model?: string;
  forecast: ChamberForecasts;
}
