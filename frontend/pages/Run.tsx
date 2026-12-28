import type { RunLinks } from "../types/run";
import { useRun } from "../hooks/useRun";
import Timeline from "../components/Timeline";
import Result from "../components/Result";
import { statuses } from "../components/runStatus";
export default function Run({ run, fresh }: { run: RunLinks; fresh: boolean }) {
  const { detail, events, error, connection, reload } = useRun(run, fresh);
  const prompt =
    detail?.user_input ??
    events.find((e) => e.event_type === "run.created")?.payload.user_input;
  const plan =
    detail?.plan_id ??
    events.find((e) => e.event_type === "plan.selected")?.payload.plan_id;
  const finished = !!detail && !["running", "pending"].includes(detail.status);
  return (
    <>
      <b className="label">{plan || "Brainstorm"}</b>
      <h1>Simulation</h1>
      <code>{run.run_id}</code>
      <p role="status">
        {connection || (detail && statuses[detail.status])}{" "}
        {detail?.duration_ms != null &&
          " · " + Math.round(detail.duration_ms) + " ms"}
      </p>
      {prompt && <p className="prompt">{prompt}</p>}
      {error && (
        <div role="alert">
          {error} <button onClick={reload}>Réessayer</button>
        </div>
      )}
      {detail?.error && (
        <p role="alert">
          {detail.error.error_code} · {detail.error.message}
        </p>
      )}
      {detail?.status === "cancelled" && (
        <p>
          {events.find((e) => e.event_type === "run.cancelled")?.payload.reason}
        </p>
      )}
      <div className={detail?.final_result ? "split" : ""}>
        {detail?.final_result && (
          <Result result={detail.final_result} events={events} />
        )}
        <Timeline events={events} finished={finished} />
      </div>
    </>
  );
}
