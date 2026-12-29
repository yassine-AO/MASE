import type { TraceEvent } from "../types/events";
import type { RunDetail } from "../types/run";

const LIMIT_MESSAGES: Record<string, string> = {
  GLOBAL_TIMEOUT_ERROR:
    "Arrêt par limite : délai maximal global du run dépassé.",
  TIMEOUT_ERROR:
    "Arrêt par limite : délai maximal d’une tentative d’agent dépassé.",
  LLM_CALL_LIMIT_EXCEEDED:
    "Arrêt par limite : nombre maximal d’appels LLM atteint.",
  TOKEN_BUDGET_EXCEEDED:
    "Arrêt par limite : budget maximal de tokens dépassé.",
  COST_BUDGET_EXCEEDED:
    "Arrêt par limite : budget financier maximal dépassé.",
  TOOL_CALL_LIMIT_EXCEEDED:
    "Arrêt par limite : nombre maximal d’appels d’outils atteint.",
};

function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return "—";
  if (ms < 1000) return Math.round(ms) + " ms";
  return (ms / 1000).toLocaleString("fr-FR", { maximumFractionDigits: 2 }) + " s";
}

function formatCost(
  summary: RunDetail["execution_summary"] | undefined | null,
  fallbackCost: number | null,
  fallbackKnown: boolean,
  fallbackMock: boolean,
): string {
  if (summary) {
    if (summary.cost_known && summary.estimated_cost_usd != null) {
      const base = "$" + summary.estimated_cost_usd.toFixed(6);
      if (summary.cost_status === "estimated_synthetic") {
        return `${base} (estimé · tarif synthétique)`;
      }
      return `${base} (estimé)`;
    }
    if (summary.cost_status === "partial" && summary.known_partial_cost_usd != null) {
      return `>${summary.known_partial_cost_usd.toFixed(6)} $ (partiel · tarif manquant)`;
    }
    if (summary.cost_status === "not_applicable_mock" || summary.is_mock) {
      return "Non tarifé (mock)";
    }
    return "Coût inconnu";
  }
  if (fallbackKnown && fallbackCost != null) {
    return "$" + fallbackCost.toFixed(6) + " (estimé)";
  }
  if (fallbackMock) return "Non tarifé (mock)";
  return "Coût inconnu";
}

export default function RunMetricsCard({
  detail,
  events,
  finished,
  connection,
}: {
  detail?: RunDetail;
  events: TraceEvent[];
  finished: boolean;
  connection: string;
}) {
  const summary = detail?.execution_summary;
  const policy = detail?.execution_policy;

  let eventTokens = 0;
  let hasEventTokens = false;
  let eventLlmCalls = 0;
  let eventToolCalls = 0;
  let eventCost = 0;
  let eventCostKnown = false;
  let eventMock = false;

  for (const ev of events) {
    if (ev.event_type === "tool.called") {
      eventToolCalls += 1;
    }
    if (ev.event_type === "agent.completed" && ev.payload.metrics) {
      const m = ev.payload.metrics;
      if (m.total_tokens != null) {
        eventTokens += m.total_tokens;
        hasEventTokens = true;
      }
      if (m.llm_calls != null) eventLlmCalls += m.llm_calls;
      else if (m.model_name) eventLlmCalls += 1;
      if (m.is_mock) eventMock = true;
      if (m.cost_known && m.estimated_cost_usd != null) {
        eventCost += m.estimated_cost_usd;
        eventCostKnown = true;
      }
    }
  }

  const duration = summary?.duration_ms ?? detail?.duration_ms;
  const tokens =
    summary != null
      ? summary.total_tokens
      : hasEventTokens
        ? eventTokens
        : null;
  const llmCalls = summary != null ? summary.llm_calls : eventLlmCalls;
  const toolCalls = summary != null ? summary.tool_calls : eventToolCalls;
  const limitCode =
    summary?.limit_exceeded ??
    (detail?.error?.error_code && LIMIT_MESSAGES[detail.error.error_code]
      ? detail.error.error_code
      : null);

  if (!detail && events.length === 0) return null;

  const modeLabel = finished ? "Rejeu" : connection === "En direct" ? "En direct" : "Suivi";

  return (
    <section className="card metrics-panel" aria-label="Observabilité et limites">
      <div className="row metrics-head">
        <h2>Observabilité &amp; limites</h2>
        <span className={"badge mode-pill " + (finished ? "replay" : "live")}>
          {modeLabel}
        </span>
      </div>
      {limitCode && LIMIT_MESSAGES[limitCode] && (
        <p className="limit-banner" role="note">
          <strong>{LIMIT_MESSAGES[limitCode]}</strong>{" "}
          {summary?.termination_reason && `(${summary.termination_reason})`}
        </p>
      )}
      <div className="metrics-grid">
        <div>
          <small>Durée</small>
          <strong>{formatDuration(duration)}</strong>
          {summary && summary.agent_duration_ms > 0 && (
            <small className="submetric">
              Agents : {formatDuration(summary.agent_duration_ms)} · LLM :{" "}
              {formatDuration(summary.llm_duration_ms)}
            </small>
          )}
        </div>
        <div>
          <small>Tokens</small>
          <strong>
            {tokens != null ? tokens.toLocaleString("fr-FR") : "Inconnu"}
          </strong>
          {summary && (
            <small className="submetric">
              {summary.reported_prompt_tokens} entrée ·{" "}
              {summary.reported_completion_tokens} sortie
              {summary.unknown_usage_calls > 0 && " · usage partiel"}
            </small>
          )}
        </div>
        <div>
          <small>Appels</small>
          <strong>
            {llmCalls} LLM · {toolCalls} outils
          </strong>
          {summary &&
            (summary.llm_calls_blocked > 0 || summary.tool_calls_blocked > 0) && (
              <small className="submetric">
                Bloqués : {summary.llm_calls_blocked} LLM ·{" "}
                {summary.tool_calls_blocked} outils
              </small>
            )}
        </div>
        <div>
          <small>Coût estimé</small>
          <strong>
            {formatCost(summary, eventCost, eventCostKnown, eventMock)}
          </strong>
          {summary?.budget && (
            <small className="submetric">
              {summary.budget.max_tokens != null &&
                `Plafond : ${summary.budget.max_tokens.toLocaleString("fr-FR")} tok`}
              {summary.budget.max_llm_calls != null &&
                ` · ${summary.budget.max_llm_calls} LLM`}
              {summary.budget.max_cost_usd != null &&
                ` · $${summary.budget.max_cost_usd}`}
            </small>
          )}
          {!summary?.budget && policy && (
            <small className="submetric">
              {policy.max_tokens != null &&
                `Plafond : ${policy.max_tokens.toLocaleString("fr-FR")} tok`}
            </small>
          )}
        </div>
      </div>
    </section>
  );
}
