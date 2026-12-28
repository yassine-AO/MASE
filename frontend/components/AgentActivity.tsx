import { CircleCheck, CircleX, LoaderCircle, PauseCircle } from "lucide-react";
import type { TraceEvent } from "../types/events";

import { roles } from "./agentRoles";
const states = {
  running: { label: "En cours", Icon: LoaderCircle },
  completed: { label: "Terminé", Icon: CircleCheck },
  failed: { label: "Échec", Icon: CircleX },
  cancelled: { label: "Interrompu", Icon: PauseCircle },
};
type Step = {
  agent: string;
  state: keyof typeof states;
  attempts: number;
  duration?: number | null;
};

export default function AgentActivity({
  events,
  finished,
}: {
  events: TraceEvent[];
  finished: boolean;
}) {
  const total = events.find((e) => e.event_type === "plan.selected")?.payload
    .step_count;
  // A retry reuses its step ID. One agent may also run several distinct steps.
  const steps = new Map<string, Step>();
  for (const e of events) {
    if (
      e.event_type !== "agent.started" &&
      e.event_type !== "agent.completed" &&
      e.event_type !== "agent.failed"
    )
      continue;
    const { step_id, agent_id } = e.payload;
    const previous = steps.get(step_id)?.attempts ?? 0;
    steps.set(step_id, {
      agent: agent_id,
      attempts: previous + Number(e.event_type === "agent.started"),
      state:
        e.event_type === "agent.started"
          ? "running"
          : e.event_type === "agent.failed"
            ? "failed"
            : "completed",
      duration:
        e.event_type === "agent.completed"
          ? e.payload.metrics?.duration_ms
          : null,
    });
  }
  const completed = [...steps.values()].filter(
    (step) => step.state === "completed",
  ).length;
  return (
    <div className="activity">
      <h2>Activité des agents</h2>
      {total !== undefined && (
        <>
          <div className="step-count" aria-live="polite">
            Étapes réussies{" "}
            <strong>
              {completed} / {total}
            </strong>
          </div>
          <progress
            aria-label="Étapes réussies"
            value={completed}
            max={total}
          />
        </>
      )}
      {!steps.size && (
        <p>
          {finished
            ? "Aucun agent enregistré."
            : "En attente du premier agent…"}
        </p>
      )}
      <div aria-live="polite">
        {[...steps].map(([id, step]) => {
          const state =
            finished && step.state === "running" ? "cancelled" : step.state;
          const { label, Icon } = states[state];
          return (
            <div key={id} className="row entry">
              <Icon className={"step-icon " + state} aria-hidden="true" />
              <div>
                <strong>{roles.get(step.agent) ?? step.agent}</strong>
                <small>
                  {id}
                  {step.attempts > 1 && " · Essai " + step.attempts}
                  {typeof step.duration === "number" &&
                    " · " + Math.round(step.duration) + " ms"}
                </small>
              </div>
              <span className={"badge " + state}>{label}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
