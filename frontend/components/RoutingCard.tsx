import { Network, UserRound } from "lucide-react";
import type { RoutingDecision } from "../types/events";
import "./routing.css";

const signals = {
  negation: "La demande contient une négation.",
  conflict: "Plusieurs niveaux d’analyse sont évoqués.",
  topic: "Un mot-clé peut désigner le sujet plutôt que le travail demandé.",
  unmatched: "Aucune règle ne correspond directement à la demande.",
  clear: "",
};
const explanations = {
  simple: "Une réponse courte ou une liste suffit.",
  standard: "Un seul agent peut traiter cette demande ou comparer les options.",
  advanced: "La demande nécessite une analyse approfondie avec critique et étude de faisabilité.",
};

export default function RoutingCard({ decision }: { decision: RoutingDecision }) {
  const multi = decision.strategy === "multi";
  const Icon = multi ? Network : UserRound;
  const reason = decision.source === "fallback"
    ? decision.fallback === "budget"
      ? "Le budget disponible privilégie une réponse directe."
      : "Le classement automatique a échoué. Un agent répond directement."
    : explanations[decision.level];
  return (
    <section className="route-decision" aria-label="Décision de routage">
      <Icon aria-hidden="true" />
      <div>
        <h2>{multi ? "Analyse approfondie · 4 agents" : "Réponse directe · 1 agent"}</h2>
        <p>{signals[decision.signal]} {reason}</p>
      </div>
      <span>{decision.source === "rules" ? "Règles" : decision.source === "llm" ? "Classement par IA" : "Mode de secours"}</span>
    </section>
  );
}
