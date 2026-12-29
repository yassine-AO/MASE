import { Link, useLocation } from "react-router-dom";
import {
  ArrowLeft,
  ArrowRight,
  ChevronRight,
  History,
  RefreshCw,
} from "lucide-react";
import { useHistory } from "../hooks/useHistory";
import { statuses } from "../components/runStatus";
import "./history.css";

const plans = new Map([
  ["document.standard.v1", "Analyse PDF"],
  ["brainstorm.direct.v1", "Brainstorm · Agent unique"],
  ["brainstorm.simple.v1", "Brainstorm · Simple"],
  ["brainstorm.standard.v1", "Brainstorm · Standard"],
  ["brainstorm.advanced.v1", "Brainstorm · Avancé"],
]);
const dateFormat = new Intl.DateTimeFormat("fr-FR", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

function duration(ms: number | null) {
  if (ms == null) return "—";
  if (ms < 1000) return Math.round(ms) + " ms";
  return (
    (ms / 1000).toLocaleString("fr-FR", { maximumFractionDigits: 2 }) + " s"
  );
}

export default function HistoryPage() {
  const { search } = useLocation();
  const { page, status, error, number, refresh, filterBy, previous, next } =
    useHistory();
  const loading = !page && !error;
  return (
    <section className="history" aria-labelledby="history-title">
      <h1 id="history-title">Historique</h1>
      <p>
        Retrouvez vos simulations et rejouez le déroulement de chaque exécution.
      </p>
      <div className="row history-tools">
        <select
          aria-label="Filtrer par statut"
          value={status ?? ""}
          onChange={(e) => filterBy(e.target.value)}
        >
          <option value="">Tous les statuts</option>
          {Object.entries(statuses).map(([key, name]) => (
            <option key={key} value={key}>
              {name}
            </option>
          ))}
        </select>
        <button disabled={loading} onClick={refresh}>
          <RefreshCw />
          Actualiser
        </button>
      </div>
      {error ? (
        <p role="alert">{error}</p>
      ) : !page ? (
        <p className="card empty" role="status">
          Chargement des simulations…
        </p>
      ) : page.items.length === 0 ? (
        <div className="card empty">
          <History />
          <p role="status">
            {number > 1
              ? "Cette page ne contient plus de simulations."
              : status
                ? "Aucune simulation pour ce statut."
                : "Aucune simulation à afficher."}
          </p>
          {(status || number > 1) && (
            <button onClick={() => filterBy("")}>Voir tout l’historique</button>
          )}
        </div>
      ) : (
        <div className="card history-list">
          <div className="history-row columns" aria-hidden="true">
            <span>Simulation</span>
            <span>Création</span>
            <span>Durée</span>
            <span>Statut</span>
          </div>
          {page.items.map((item) => (
            <Link
              className="history-row"
              key={item.run_id}
              to={"/run/" + item.run_id}
              state={{ historySearch: search }}
            >
              <div className="identity">
                <strong title={item.plan_id ?? undefined}>
                  {plans.get(item.plan_id ?? "") ??
                    item.plan_id ??
                    (item.service === "document_analyzer" ? "PDF" :
                      item.service === "research" ? "Research" : "Brainstorm")}
                </strong>
                <code title={item.run_id}>{item.run_id.slice(0, 8)}</code>
                {item.total_tokens != null && (
                  <small>{item.total_tokens.toLocaleString("fr-FR")} tok</small>
                )}
              </div>
              <time dateTime={item.created_at}>
                {dateFormat.format(new Date(item.created_at))}
              </time>
              <span className="elapsed">{duration(item.duration_ms)}</span>
              <span className={"badge " + item.status}>
                {statuses[item.status]}
              </span>
              <ChevronRight />
            </Link>
          ))}
        </div>
      )}
      <div className="row pagination">
        <button disabled={number === 1} onClick={previous}>
          <ArrowLeft />
          Précédent
        </button>
        <small aria-live="polite">Page {number}</small>
        <button disabled={page?.next_offset == null} onClick={next}>
          Suivant
          <ArrowRight />
        </button>
      </div>
    </section>
  );
}
