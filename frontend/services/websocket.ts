import type { RunLinks } from "../types/run";
import { apiBaseUrl } from "./config";

export function openRunStream(run: RunLinks, after: number): WebSocket {
  const url = new URL(apiBaseUrl + run.events_url, location.href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.searchParams.set("after", String(after));
  return new WebSocket(url);
}
