import { isRunEvent } from "./events";
import type {
  CreateRun,
  HealthResponse,
  HistoryPage,
  RunAccepted,
  RunDetail,
  RunLinks,
  RunTrace,
  RunStatus,
  RunSummary,
  ResearchClaim,
} from "../types/run";
import type { UploadReceipt } from "../types/upload";
import { request } from "./http";

const runs = "/api/v1/runs";

const statuses: RunStatus[] = [
  "pending",
  "running",
  "completed",
  "cancelled",
  "failed",
];
const validId = (id: string) =>
  typeof id === "string" &&
  /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(id);

function isSummary(run: RunSummary) {
  return (
    validId(run?.run_id) &&
    statuses.includes(run.status) &&
    typeof run.created_at === "string" &&
    Number.isFinite(Date.parse(run.created_at)) &&
    (run.duration_ms == null || Number.isFinite(run.duration_ms)) &&
    (run.plan_id === null || typeof run.plan_id === "string")
  );
}

// Check the fields consumed by the UI before rendering a detail or a saved trace.
function isDetail(run: RunDetail, id: string) {
  if (
    !isSummary(run) ||
    run.run_id !== id ||
    typeof run.user_input !== "string"
  )
    return false;
  if (
    run.error != null &&
    (typeof run.error.message !== "string" ||
      typeof run.error.error_code !== "string")
  )
    return false;
  const result = run.final_result;
  if (!result) return run.status !== "completed";
  if ("findings" in result) {
    const claim = (item: ResearchClaim) =>
      typeof item?.claim_id === "string" && typeof item.claim === "string" &&
      ["fact", "interpretation"].includes(item.kind) &&
      Array.isArray(item.citations) && item.citations.length > 0 && item.citations.every(citation =>
        Number.isSafeInteger(citation?.number) && citation.number > 0 &&
        typeof citation.source_id === "string" && typeof citation.passage_id === "string" &&
        typeof citation.url === "string" && typeof citation.quote === "string");
    return run.service === "research" && ["mock", "tavily"].includes(result.provider) &&
      typeof result.language === "string" && typeof result.summary === "string" &&
      Array.isArray(result.findings) && result.findings.every(claim) &&
      Array.isArray(result.sources) && result.sources.every(source =>
        typeof source?.source_id === "string" && typeof source.title === "string" &&
        (source.consulted_url === null || typeof source.consulted_url === "string")) &&
      Array.isArray(result.limitations) && result.limitations.every(item => typeof item === "string") &&
      Array.isArray(result.contradictions) && result.contradictions.every(conflict =>
        Array.isArray(conflict?.positions) && conflict.positions.length === 2 && conflict.positions.every(claim));
  }
  if ("citations" in result) {
    return run.service === "document_analyzer" && validId(result.upload_id) &&
      Number.isInteger(result.page_count) && typeof result.extractive === "boolean" &&
      Array.isArray(result.unreadable_pages) && result.unreadable_pages.every(Number.isInteger) &&
      Array.isArray(result.citations) && result.citations.every(c =>
        typeof c?.claim === "string" && typeof c.quote === "string" &&
        Number.isInteger(c.page) && c.page > 0 && c.page <= result.page_count);
  }
  const strings = (values: string[]) =>
    Array.isArray(values) && values.every((value) => typeof value === "string");
  return (
    typeof result.summary === "string" &&
    strings(result.next_steps) &&
    (result.confidence_notes === null ||
      typeof result.confidence_notes === "string") &&
    Array.isArray(result.recommended_ideas) &&
    result.recommended_ideas.length > 0 &&
    result.recommended_ideas.every(
      (idea) =>
        typeof idea?.idea_id === "string" &&
        typeof idea.title === "string" &&
        typeof idea.description === "string" &&
        Number.isInteger(idea.priority_rank) &&
        strings(idea.key_risks) &&
        strings(idea.action_plan) &&
        strings(idea.feasibility_notes),
    )
  );
}

export function links(id: string): RunLinks {
  const path = runs + "/" + id;
  return {
    run_id: id,
    run_url: path,
    events_url: path + "/events",
    trace_url: path + "/trace",
  };
}
export const api = {
  health: (signal?: AbortSignal) =>
    request<HealthResponse>("/health", (data) => data.status === "ok", {
      signal,
    }),
  history({
    offset = 0,
    limit = 10,
    status,
    signal,
  }: {
    offset?: number;
    limit?: number;
    status?: RunStatus;
    signal?: AbortSignal;
  } = {}) {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    if (status) params.set("status", status);
    return request<HistoryPage>(
      runs + "?" + params,
      (page) =>
        Array.isArray(page.items) &&
        page.items.every(isSummary) &&
        (page.next_offset === null ||
          (Number.isInteger(page.next_offset) && page.next_offset > offset)),
      { signal },
    );
  },
  create: (prompt: string, signal?: AbortSignal, pdf?: { upload_id: string; mode: "qa" | "summary" },
    service: "brainstorm" | "research" = "brainstorm") =>
    request<RunAccepted>(
      runs,
      (run) =>
        validId(run.run_id) &&
        statuses.includes(run.status) &&
        [run.run_url, run.trace_url, run.events_url].every(
          (path) =>
            typeof path === "string" &&
            path.startsWith("/") &&
            !path.startsWith("//"),
        ),
      {
        method: "POST",
        signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          service: pdf ? "document_analyzer" : service,
          ...pdf,
          prompt,
        } satisfies CreateRun),
      },
    ),
  upload(file: File, signal?: AbortSignal) {
    const body = new FormData();
    body.append("file", file);
    return request<UploadReceipt>(
      "/api/v1/uploads",
      (receipt) =>
        validId(receipt.upload_id) &&
        typeof receipt.original_name === "string" &&
        Number.isInteger(receipt.size_bytes),
      { method: "POST", body, signal },
    );
  },
  detail: (run: RunLinks, signal?: AbortSignal) =>
    request<RunDetail>(run.run_url, (data) => isDetail(data, run.run_id), {
      signal,
    }),
  trace: (run: RunLinks, signal?: AbortSignal) =>
    request<RunTrace>(
      run.trace_url,
      (data) =>
        isDetail(data.run, run.run_id) &&
        Array.isArray(data.events) &&
        data.events.every((event) => isRunEvent(event, run.run_id)),
      { signal },
    ),
};
