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

export interface ResearchClaim {
  claim_id: string;
  claim: string;
  kind: "fact" | "interpretation";
  citations: {
    number: number;
    source_id: string;
    passage_id: string;
    quote: string;
    url: string;
  }[];
}

export interface ResearchOutput {
  question: string;
  provider: "mock" | "tavily";
  language: string;
  summary: string;
  status: "supported" | "insufficient_evidence" | "conflicting_evidence";
  findings: ResearchClaim[];
  sources: { source_id: string; title: string; consulted_url: string | null }[];
  limitations: string[];
  contradictions: { positions: [ResearchClaim, ResearchClaim] }[];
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

export interface ExecutionPolicy {
  timeout_seconds: number;
  run_timeout_seconds: number | null;
  max_retries: number;
  retry_delay_seconds: number;
  max_llm_calls: number | null;
  max_tokens: number | null;
  max_cost_usd: number | null;
  max_tool_calls: number | null;
  strict_budget: boolean;
}

export interface BudgetSnapshot {
  max_llm_calls: number | null;
  remaining_llm_calls: number | null;
  max_tokens: number | null;
  remaining_tokens: number | null;
  max_cost_usd: number | null;
  remaining_cost_usd: number | null;
  max_tool_calls: number | null;
  remaining_tool_calls: number | null;
  run_timeout_seconds: number | null;
  remaining_run_seconds: number | null;
  in_flight_llm_calls: number;
  reserved_tokens: number;
  reserved_cost_usd: number;
  llm_calls_blocked: number;
  tool_calls_blocked: number;
}

export interface RunExecutionSummary {
  run_id: string;
  service: ServiceType;
  plan_id: string | null;
  status: RunStatus;
  error_code: string | null;
  termination_reason: string | null;
  limit_exceeded: string | null;
  duration_ms: number | null;
  agent_duration_ms: number;
  llm_duration_ms: number;
  retry_wait_ms: number;
  llm_calls: number;
  llm_calls_completed: number;
  llm_calls_failed: number;
  llm_calls_blocked: number;
  tool_calls: number;
  tool_calls_completed: number;
  tool_calls_failed: number;
  tool_calls_blocked: number;
  reported_prompt_tokens: number;
  reported_completion_tokens: number;
  reported_total_tokens: number;
  estimated_prompt_tokens: number;
  estimated_completion_tokens: number;
  estimated_total_tokens: number;
  total_tokens: number;
  unknown_usage_calls: number;
  usage_reported: boolean;
  estimated_cost_usd: number | null;
  known_partial_cost_usd: number | null;
  cost_known: boolean;
  cost_status:
    | "estimated"
    | "estimated_synthetic"
    | "partial"
    | "unknown"
    | "not_applicable_mock";
  is_mock: boolean;
  budget: BudgetSnapshot;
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
  total_tokens?: number | null;
  llm_calls?: number | null;
  estimated_cost_usd?: number | null;
  cost_known?: boolean | null;
  limit_exceeded?: string | null;
}

export interface RunDetail extends RunSummary {
  user_input: string;
  final_result: SynthesisOutput | DocumentOutput | ResearchOutput | null;
  error: ErrorResponse | null;
  metadata: JsonObject;
  execution_policy?: ExecutionPolicy | null;
  execution_summary?: RunExecutionSummary | null;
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
