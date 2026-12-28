import type { TraceEvent } from "../types/events";

// Validate the envelope and fields used by the live view for both transports.
export function isRunEvent(value: unknown, runId: string): value is TraceEvent {
  if (!value || typeof value !== "object") return false;
  const e = value as TraceEvent;
  const p = e.payload;
  if (
    e.run_id !== runId ||
    !Number.isSafeInteger(e.sequence_number) ||
    e.sequence_number < 1 ||
    typeof e.timestamp !== "string" ||
    !Number.isFinite(Date.parse(e.timestamp)) ||
    !p ||
    typeof p !== "object" ||
    Array.isArray(p)
  )
    return false;
  switch (e.event_type) {
    case "run.created":
      return typeof e.payload.user_input === "string";
    case "run.cancelled":
      return e.payload.reason == null || typeof e.payload.reason === "string";
    case "plan.selected":
      return (
        typeof e.payload.plan_id === "string" &&
        Number.isInteger(e.payload.step_count) &&
        e.payload.step_count > 0
      );
    case "agent.started":
    case "agent.failed":
    case "agent.completed":
      return (
        typeof e.payload.agent_id === "string" &&
        typeof e.payload.step_id === "string" &&
        e.payload.step_id.length > 0
      );
    case "message.sent":
      return typeof e.payload.sender === "string";
    case "tool.called":
    case "tool.completed":
    case "tool.failed":
      return typeof e.payload.agent_id === "string";
    case "run.started":
    case "run.failed":
    case "run.completed":
      return true;
    default:
      return false;
  }
}
