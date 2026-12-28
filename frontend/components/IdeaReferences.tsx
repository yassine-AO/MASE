import type { JsonObject } from "../types/common";
import type { TraceEvent } from "../types/events";
import { roles } from "./agentRoles";

const fields = {
  description: "Proposition initiale",
  target_users: "Public visé",
  value_proposition: "Valeur proposée",
  strengths: "Points forts",
  weaknesses: "Points faibles",
  risks: "Risques",
  contradictions: "Contradictions",
  resource_requirements: "Ressources",
  constraints: "Contraintes",
  mitigations: "Mesures proposées",
  recommended_next_step: "Action recommandée",
};

function contribution(output: JsonObject, agent: string, ideaId: string) {
  const rows =
    agent === "brainstorm.generator"
      ? output?.ideas
      : agent === "brainstorm.critic"
        ? output?.critiques
        : agent === "brainstorm.feasibility"
          ? output?.assessments
          : null;
  if (!Array.isArray(rows)) return;
  const key = agent === "brainstorm.generator" ? "id" : "idea_id";
  return rows.find(
    (row): row is JsonObject =>
      !!row &&
      typeof row === "object" &&
      !Array.isArray(row) &&
      row[key] === ideaId,
  );
}

export default function IdeaReferences({
  events,
  ideaId,
}: {
  events: TraceEvent[];
  ideaId: string;
}) {
  const references = events.flatMap((event) => {
    if (event.event_type !== "agent.completed") return [];
    const { output, agent_id } = event.payload;
    const row = contribution(output, agent_id, ideaId);
    if (!row) return [];
    const notes = Object.entries(fields).flatMap(([key, label]) => {
      const value = row[key];
      const text = Array.isArray(value)
        ? value.filter((v) => typeof v === "string").join(" · ")
        : value;
      return typeof text === "string" && text.trim() ? [{ label, text }] : [];
    });
    return [{ agent: agent_id, sequence: event.sequence_number, notes }];
  });
  if (!references.length)
    return (
      <small className="ref-empty">
        Aucune contribution liée à cette idée dans la trace.
      </small>
    );
  return (
    <div className="references">
      <h4>Références internes</h4>
      {references.map(({ agent, sequence, notes }) => (
        <details key={sequence}>
          <summary>
            {roles.get(agent)} · événement #{sequence}
          </summary>
          {notes.length ? (
            <dl>
              {notes.map(({ label, text }) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{text}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <small>
              {agent} · {ideaId}
            </small>
          )}
        </details>
      ))}
    </div>
  );
}
