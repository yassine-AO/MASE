import {
  ChevronDown,
  CircleCheck,
  ListChecks,
  Sparkles,
  TriangleAlert,
} from "lucide-react";
import type { SynthesisOutput } from "../types/brainstorm";
import type { TraceEvent } from "../types/events";
import IdeaReferences from "./IdeaReferences";
import "./result.css";

function Items({
  items,
  ordered = false,
}: {
  items: string[];
  ordered?: boolean;
}) {
  const List = ordered ? "ol" : "ul";
  return (
    <List>
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </List>
  );
}

export default function Result({
  result,
  events,
}: {
  result: SynthesisOutput;
  events: TraceEvent[];
}) {
  const direct = events.some((e) => e.event_type === "plan.selected" && e.payload.routing?.strategy === "single");
  const ideas = [...result.recommended_ideas].sort(
    (a, b) => a.priority_rank - b.priority_rank,
  );
  return (
    <section className="card result" aria-labelledby="synthesis">
      <h2 id="synthesis" className="row">
        <Sparkles />
        {direct ? "Réponse" : "Synthèse"}
      </h2>
      <p className="overview">{result.summary}</p>
      <h2>Recommandations</h2>
      {ideas.map((idea, index) => (
        <details className="idea" key={idea.idea_id} open={index === 0}>
          <summary>
            <span
              className="rank"
              aria-label={"Priorité " + idea.priority_rank}
            >
              {String(idea.priority_rank).padStart(2, "0")}
            </span>
            <strong>{idea.title}</strong>
            <ChevronDown />
          </summary>
          <div className="idea-body">
            <p>{idea.description}</p>
            {(idea.key_risks.length > 0 ||
              idea.feasibility_notes.length > 0) && (
              <div className="assessment">
                {idea.key_risks.length > 0 && (
                  <div>
                    <h4 className="row risks">
                      <TriangleAlert />
                      Risques
                    </h4>
                    <Items items={idea.key_risks} />
                  </div>
                )}
                {idea.feasibility_notes.length > 0 && (
                  <div>
                    <h4 className="row feasibility">
                      <CircleCheck />
                      Faisabilité
                    </h4>
                    <Items items={idea.feasibility_notes} />
                  </div>
                )}
              </div>
            )}
            {idea.action_plan.length > 0 && (
              <>
                <h4 className="row">
                  <ListChecks />
                  Plan d’action
                </h4>
                <Items items={idea.action_plan} ordered />
              </>
            )}
            {!direct && <IdeaReferences events={events} ideaId={idea.idea_id} />}
          </div>
        </details>
      ))}
      {result.next_steps.length > 0 && (
        <>
          <h2>Prochaines étapes</h2>
          <Items items={result.next_steps} ordered />
        </>
      )}
      {result.confidence_notes && (
        <aside>
          <h3>Note de confiance</h3>
          <p>{result.confidence_notes}</p>
        </aside>
      )}
      <small className="sources">
        Brainstorm ne fournit pas de sources externes.
      </small>
    </section>
  );
}
