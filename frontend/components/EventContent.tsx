import { useState } from "react";
import type { JsonObject } from "../types/common";
import type { EventType, TraceEvent } from "../types/events";
import { roles } from "./agentRoles";

const labels: Record<EventType, string> = {
  "run.created": "Demande reçue",
  "run.started": "Simulation démarrée",
  "run.completed": "Simulation terminée",
  "run.failed": "Échec de la simulation",
  "run.cancelled": "Simulation annulée",
  "plan.selected": "Plan sélectionné",
  "agent.started": "Agent démarré",
  "agent.completed": "Résultat intermédiaire",
  "agent.failed": "Échec de l’agent",
  "message.sent": "Message transmis",
  "tool.called": "Outil appelé",
  "tool.completed": "Résultat de l’outil",
  "tool.failed": "Échec de l’outil",
};
function role(id: string) {
  return roles.get(id) ?? id;
}

export function eventTitle(event: TraceEvent) {
  const p = event.payload;
  if (event.event_type === "message.sent") {
    const { sender, recipient } = event.payload;
    return (
      role(sender) +
      " → " +
      (typeof recipient === "string" ? role(recipient) : "Diffusion")
    );
  }
  return (
    labels[event.event_type] + ("agent_id" in p ? " · " + role(p.agent_id) : "")
  );
}

function highlights(output?: JsonObject | null): string[] {
  if (!output) return [];
  if (typeof output.summary === "string") return [output.summary];
  if (Array.isArray(output.ideas))
    return output.ideas.flatMap((idea) =>
      idea &&
      typeof idea === "object" &&
      !Array.isArray(idea) &&
      typeof idea.title === "string"
        ? [idea.title]
        : [],
    );
  const notes = output.overall_concerns ?? output.key_constraints;
  return Array.isArray(notes) ? notes.filter((n) => typeof n === "string") : [];
}

function describe(event: TraceEvent): string[] {
  const { event_type, payload } = event;
  switch (event_type) {
    case "run.created":
      return [payload.user_input];
    case "plan.selected":
      return [payload.plan_id + " · " + payload.step_count + (payload.step_count === 1 ? " étape" : " étapes")];
    case "agent.started":
      return [payload.step_id];
    case "agent.completed":
      return highlights(payload.output);
    case "message.sent": {
      const output = payload.payload?.output;
      return output && typeof output === "object" && !Array.isArray(output)
        ? highlights(output)
        : [];
    }
    case "run.completed":
      return highlights(payload.final_result);
    case "run.failed":
    case "agent.failed":
    case "tool.failed":
      return typeof payload.error?.message === "string"
        ? [payload.error.message]
        : [];
    case "run.cancelled":
      return payload.reason ? [payload.reason] : [];
    case "tool.called":
    case "tool.completed":
      return [payload.tool_name];
    default:
      return [];
  }
}

export function EventContent({ event }: { event: TraceEvent }) {
  const [raw, setRaw] = useState(false);
  const lines = describe(event);
  return (
    <div className="event-content">
      <strong>{event.event_type}</strong>
      {lines.length > 0 && (
        <>
          <ul>
            {lines.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
          <button aria-expanded={raw} onClick={() => setRaw(!raw)}>
            {raw ? "Masquer les données" : "Données complètes"}
          </button>
        </>
      )}
      {(raw || !lines.length) && (
        <pre tabIndex={0}>{JSON.stringify(event.payload, null, 2)}</pre>
      )}
    </div>
  );
}
