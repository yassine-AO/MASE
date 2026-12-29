import type { JsonObject } from "./common";

export type ErrorCode =
  | "VALIDATION_ERROR"
  | "INVALID_PLAN"
  | "INVALID_STATE_TRANSITION"
  | "AGENT_NOT_FOUND"
  | "AGENT_EXECUTION_FAILED"
  | "TOOL_EXECUTION_FAILED"
  | "LLM_PROVIDER_ERROR"
  | "TIMEOUT_ERROR"
  | "RATE_LIMIT_ERROR"
  | "SEARCH_CONFIGURATION_ERROR"
  | "INTERNAL_ERROR";

export interface ErrorResponse {
  error_code: ErrorCode;
  message: string;
  run_id: string | null;
  step_id: string | null;
  agent_id: string | null;
  retryable: boolean;
  details: JsonObject | null;
}
