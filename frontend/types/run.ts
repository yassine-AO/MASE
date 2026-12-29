import type { SynthesisOutput } from "./brainstorm";
import type { JsonObject, ServiceType } from "./common";
import type { ErrorResponse } from "./errors";
import type { StepMetrics, TraceEvent, TraceMessage } from "./events";

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
}

export interface DocumentOutput {
  upload_id: string;
  mode: "qa" | "summary";
  page_count: number;
  unreadable_pages: number[];
  extractive: boolean;
  citations: { claim: string; quote: string; source: number; page: number }[];
}

export interface CreateRun {
  upload_id?: string;
  mode?: "qa" | "summary";
  service: ServiceType;
  prompt: string;
}

export type RunStatus =
  "pending" | "running" | "completed" | "failed" | "cancelled";

export interface RunLinks {
  run_id: string;
  run_url: string;
  trace_url: string;
  events_url: string;
}

export interface RunAccepted extends RunLinks {
  status: RunStatus;
}

export interface RunSummary {
  run_id: string;
  service: ServiceType;
  plan_id: string | null;
  status: RunStatus;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  completed_at: string | null;
  duration_ms: number | null;
}

export interface RunDetail extends RunSummary {
  user_input: string;
  final_result: SynthesisOutput | DocumentOutput | null;
  error: ErrorResponse | null;
  metadata: JsonObject;
}

export interface HistoryPage {
  items: RunSummary[];
  limit: number;
  offset: number;
  next_offset: number | null;
}

export interface RunTrace {
  run: RunDetail;
  messages: TraceMessage[];
  events: TraceEvent[];
  metrics: StepMetrics[];
}
