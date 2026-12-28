import { isRunEvent } from "../services/events";
import { useState, useEffect } from "react";
import { api } from "../services/api";
import { openRunStream } from "../services/websocket";
import type { TraceEvent } from "../types/events";
import type { RunDetail, RunLinks } from "../types/run";

export function useRun(run: RunLinks, fresh: boolean) {
  const [detail, setDetail] = useState<RunDetail>();
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [error, setError] = useState("");
  const [connection, setConnection] = useState("Chargement…");
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let closed = false,
      terminal = false,
      cursor = 0,
      retries = 0;
    let socket: WebSocket | undefined, timer: number | undefined;
    setError("");
    setConnection("Chargement…");
    function fail(e: Error) {
      if (!closed) {
        setError(e.message);
        setConnection("");
      }
    }
    async function finish() {
      terminal = true;
      setConnection("Lecture du résultat…");
      const data = await api.detail(run, controller.signal);
      if (!closed) {
        setDetail(data);
        setConnection("");
      }
    }
    function recover() {
      if (closed || terminal) return;
      if (++retries > 3) {
        load(false).catch(fail);
        return;
      }
      setConnection("Flux interrompu · reconnexion…");
      timer = window.setTimeout(connect, 500 * retries);
    }
    function connect() {
      setConnection(retries ? "Reconnexion…" : "Connexion…");
      let ws: WebSocket;
      try {
        ws = openRunStream(run, cursor);
      } catch {
        recover();
        return;
      }
      // Reopen stalled connections from the last confirmed sequence.
      function watchdog(ms: number) {
        clearTimeout(timer);
        timer = window.setTimeout(() => {
          if (closed || terminal) return;
          ws.onclose = null;
          ws.onmessage = null;
          ws.onopen = null;
          ws.close();
          recover();
        }, ms);
      }
      watchdog(10000);
      socket = ws;
      ws.onopen = () => {
        if (closed) return;
        watchdog(45000);
        setConnection("En direct");
      };
      ws.onmessage = ({ data }) => {
        if (closed || terminal || ws.readyState !== WebSocket.OPEN) return;
        let event: unknown;
        try {
          event = JSON.parse(data);
        } catch {
          ws.close();
          return;
        }
        if (!isRunEvent(event, run.run_id)) {
          ws.close();
          return;
        }
        if (event.sequence_number <= cursor) return;
        if (event.sequence_number !== cursor + 1) {
          ws.close();
          return;
        }
        watchdog(45000);
        cursor = event.sequence_number;
        retries = 0;
        setEvents((prev) => [...prev, event]);
        if (
          ["run.completed", "run.cancelled", "run.failed"].includes(
            event.event_type,
          )
        ) {
          ws.close();
          finish().catch(fail);
        }
      };
      ws.onclose = ({ code }) => {
        if (closed || terminal) return;
        clearTimeout(timer);
        // A future cursor or missing run needs a fresh server snapshot.
        if (code === 4400 || code === 4404 || code === 1008) {
          load(false).catch(fail);
        } else recover();
      };
    }
    async function load(allowStream: boolean) {
      const trace = await api.trace(run, controller.signal);
      if (closed) return;
      const ordered = [...trace.events].sort(
        (a, b) => a.sequence_number - b.sequence_number,
      );
      if (ordered.some((event, i) => event.sequence_number !== i + 1))
        throw Error("Trace incomplète. Rechargez la simulation.");
      cursor = ordered.length;
      setEvents(ordered);
      setDetail(trace.run);
      if (["pending", "running"].includes(trace.run.status)) {
        if (allowStream) connect();
        else {
          setConnection("Flux indisponible · actualisation toutes les 3 s");
          timer = window.setTimeout(() => load(false).catch(fail), 3000);
        }
      } else setConnection("");
    }
    // Defer I/O so a StrictMode setup immediately followed by cleanup opens no socket.
    timer = window.setTimeout(() => {
      if (fresh && !attempt) connect();
      else load(true).catch(fail);
    }, 0);
    return () => {
      closed = true;
      controller.abort();
      clearTimeout(timer);
      socket?.close();
    };
  }, [run, fresh, attempt]);
  return {
    detail,
    events,
    error,
    connection,
    reload: () => retry((n) => n + 1),
  };
}
