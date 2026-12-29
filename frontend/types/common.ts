export type JsonValue =
  null | boolean | number | string | JsonValue[] | JsonObject;
export interface JsonObject {
  [key: string]: JsonValue;
}

export type ServiceType = "brainstorm" | "research" | "document_analyzer";

export interface ExecutionMetrics {
  duration_ms: number | null;
  model_name: string | null;
  provider?: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  estimated_cost_usd: number | null;
  llm_calls?: number | null;
  tool_calls?: number | null;
  attempt?: number | null;
  is_mock?: boolean | null;
  cost_known?: boolean | null;
  usage_reported?: boolean | null;
}
