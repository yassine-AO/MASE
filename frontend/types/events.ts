import type { ExecutionMetrics, JsonObject, ServiceType } from "./common";
import type { ErrorResponse } from "./errors";

interface MessagePayload {
  message_id: string;
  sender: string;
  recipient: string | null;
  message_type:
    | "task.request"
    | "task.result"
    | "critique"
    | "refinement"
    | "verification"
    | "error"
    | "system";
  payload: JsonObject;
}

export interface TraceMessage extends MessagePayload {
  run_id: string;
  sequence_number: number;
  timestamp: string;
}

interface AgentStep {
  agent_id: string;
  step_id: string;
}

interface ToolStep extends AgentStep {
  tool_name: string;
}

interface Measured {
  metrics: ExecutionMetrics | null;
}

interface Failure extends Measured {
  error: ErrorResponse;
}

export interface StepMetrics extends AgentStep, Measured {
  run_id: string;
  attempts: number;
}

// Both the WebSocket and the persisted trace use this event envelope.
interface EventPayloads {
  "run.created": { service: ServiceType; user_input: string };
  "run.started": { plan_id: string | null };
  "run.completed": Measured & { final_result: JsonObject | null };
  "run.failed": Failure;
  "run.cancelled": { reason: string | null };
  "plan.selected": {
    plan_id: string;
    service: ServiceType;
    step_count: number;
    routing?: RoutingDecision | null;
  };
  "agent.started": AgentStep;
  "agent.completed": AgentStep &
    Measured & { output: JsonObject; output_keys: string[] };
  "agent.failed": AgentStep & Failure;
  "message.sent": MessagePayload;
  "tool.called": ToolStep & { arguments: JsonObject };
  "tool.completed": ToolStep & Measured & { result: JsonObject };
  "tool.failed": ToolStep & Failure;
}

export type EventType = keyof EventPayloads;
export interface RoutingDecision {
  strategy: "single" | "multi";
  source: "rules" | "llm" | "fallback";
  signal: "clear" | "negation" | "conflict" | "unmatched" | "topic";
  level: "simple" | "standard" | "advanced";
  fallback?: "budget" | "unavailable" | null;
}

export type TraceEvent = {
  [K in EventType]: {
    event_id: string;
    run_id: string;
    timestamp: string;
    sequence_number: number;
    event_type: K;
    payload: EventPayloads[K];
  };
}[EventType];
