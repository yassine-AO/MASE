import type { RunLinks } from "../types/run";
import { useRun } from "../hooks/useRun";
import RoutingCard from "../components/RoutingCard";
import Timeline from "../components/Timeline";
import DocumentResult from "../components/DocumentResult";
import ResearchResult from "../components/ResearchResult";
import Result from "../components/Result";
import RunMetricsCard from "../components/RunMetricsCard";
import { statuses } from "../components/runStatus";
export default function Run({ run, fresh }: { run: RunLinks; fresh: boolean }) {
  const { detail, events, error, connection, reload } = useRun(run, fresh);
  const prompt =
    detail?.user_input ??
    events.find((e) => e.event_type === "run.created")?.payload.user_input;
  const selection = events.find((e) => e.event_type === "plan.selected")?.payload;
  const plan = detail?.plan_id ?? selection?.plan_id;
  const finished = !!detail && !["running", "pending"].includes(detail.status);
  return (
    <>
      <b className="label">{plan || (detail?.service === "document_analyzer" ? "PDF" :
        detail?.service === "research" ? "Research" : "Brainstorm")}</b>
      <h1>Simulation</h1>
      <code>{run.run_id}</code>
      <p role="status">
        {connection || (detail && statuses[detail.status])}{" "}
        {detail?.duration_ms != null &&
          " · " + Math.round(detail.duration_ms) + " ms"}
      </p>
      {prompt && <p className="prompt">{prompt}</p>}
      {selection?.routing && <RoutingCard decision={selection.routing} />}
      {error && (
        <div role="alert">
          {error} <button onClick={reload}>Réessayer</button>
        </div>
      )}
      {detail?.error && (
        <p role="alert">
          {detail.error.error_code} · {detail.error.message}
          {detail.error.agent_id === "document.extract" && (
            <span> Vérifiez que le PDF contient du texte lisible. Pour un scan, utilisez un OCR. Pour un long document, divisez le fichier.</span>
          )}
          {detail.error.agent_id === "document.verify" && (
            <span> Une citation est introuvable dans le PDF. Relancez l’analyse.</span>
          )}
        </p>
      )}
      {detail?.status === "cancelled" && (
        <p>
          {events.find((e) => e.event_type === "run.cancelled")?.payload.reason}
        </p>
      )}
      <RunMetricsCard
        detail={detail}
        events={events}
        finished={finished}
        connection={connection}
      />
      <div className={detail?.final_result ? "split" : ""}>
        {detail?.final_result && (
          "findings" in detail.final_result ? <ResearchResult result={detail.final_result} /> :
          "citations" in detail.final_result ?
          <DocumentResult result={detail.final_result} /> :
          <Result result={detail.final_result} events={events} />
        )}
        <Timeline events={events} finished={finished} />
      </div>
    </>
  );
}
