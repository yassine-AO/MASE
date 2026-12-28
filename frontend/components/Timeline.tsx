import { useEffect, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Pause,
  Play,
  RotateCcw,
  SkipBack,
  SkipForward,
} from "lucide-react";
import type { TraceEvent } from "../types/events";
import { useReplay } from "../hooks/useReplay";
import AgentActivity from "./AgentActivity";
import { EventContent, eventTitle } from "./EventContent";
import "./timeline.css";

export default function Timeline({
  events,
  finished,
}: {
  events: TraceEvent[];
  finished: boolean;
}) {
  const total = events.length;
  const { count, atEnd, playing, speed, seek, toggle, setSpeed } =
    useReplay(total);
  const [expanded, setExpanded] = useState<number>();
  const list = useRef<HTMLDivElement>(null);
  const current = events[count - 1];
  const playable = finished && total > 1;
  function move(next: number) {
    setExpanded(undefined);
    seek(next);
  }

  // Scroll only the event list, keeping playback controls and the page in place.
  useEffect(() => {
    const box = list.current;
    if (!box) return;
    if (expanded !== undefined) {
      const item = box.children[expanded - 1] as HTMLElement | undefined;
      if (item) box.scrollTop = item.offsetTop;
      return;
    }
    const row = box.children[count - 1] as HTMLElement | undefined;
    if (!row) return;
    if (row.offsetTop < box.scrollTop) box.scrollTop = row.offsetTop;
    else if (
      row.offsetTop + row.offsetHeight >
      box.scrollTop + box.clientHeight
    )
      box.scrollTop = row.offsetTop + row.offsetHeight - box.clientHeight;
  }, [count, expanded, finished]);

  return (
    <section className="card timeline" aria-label="Suivi de la simulation">
      <AgentActivity
        events={events.slice(0, count)}
        finished={finished && atEnd}
      />
      <h2>Chronologie</h2>
      {!total && (
        <p>
          {finished
            ? "Aucun événement enregistré."
            : "En attente des événements…"}
        </p>
      )}
      {playable && (
        <>
          <div
            className="transport"
            role="group"
            aria-label="Commandes du rejeu"
          >
            <button
              aria-label="Premier événement"
              disabled={count === 1}
              onClick={() => move(1)}
            >
              <SkipBack />
            </button>
            <button
              aria-label="Événement précédent"
              disabled={count === 1}
              onClick={() => move(count - 1)}
            >
              <ChevronLeft />
            </button>
            <button
              className="play"
              onClick={() => {
                setExpanded(undefined);
                toggle();
              }}
            >
              {playing ? <Pause /> : atEnd ? <RotateCcw /> : <Play />}
              {playing ? "Pause" : atEnd ? "Rejouer" : "Continuer"}
            </button>
            <button
              aria-label="Événement suivant"
              disabled={atEnd}
              onClick={() => move(count + 1)}
            >
              <ChevronRight />
            </button>
            <button
              aria-label="Dernier événement"
              disabled={atEnd}
              onClick={() => move(total)}
            >
              <SkipForward />
            </button>
          </div>
          <div className="row scrubber">
            <small>
              {count} / {total}
            </small>
            <input
              aria-label="Position du rejeu"
              aria-valuetext={`Événement ${count} sur ${total}`}
              type="range"
              min={1}
              max={total}
              value={count}
              onChange={(e) => move(e.target.valueAsNumber)}
            />
            <select
              aria-label="Vitesse du rejeu"
              value={speed}
              onChange={(e) => setSpeed(Number(e.target.value))}
            >
              {[0.5, 1, 2, 4].map((rate) => (
                <option key={rate} value={rate}>
                  {rate.toLocaleString("fr-FR")}×
                </option>
              ))}
            </select>
          </div>
          <small className="current-event" aria-live="polite">
            #{count} · {eventTitle(current)}
          </small>
        </>
      )}
      <div className="event-list" ref={list}>
        {events.map((event, index) => {
          const n = index + 1;
          const open = expanded === n;
          return (
            <details
              key={event.sequence_number}
              open={open}
              id={"event-" + event.sequence_number}
            >
              <summary
                aria-current={count === n ? "step" : undefined}
                onClick={(e) => {
                  e.preventDefault();
                  if (finished) seek(n);
                  setExpanded(open ? undefined : n);
                }}
              >
                <span className="sequence">{String(n).padStart(2, "0")}</span>
                <span>{eventTitle(event)}</span>
                <time dateTime={event.timestamp}>
                  {new Date(event.timestamp).toLocaleTimeString("fr-FR")}
                </time>
              </summary>
              {open && <EventContent event={event} />}
            </details>
          );
        })}
      </div>
    </section>
  );
}
