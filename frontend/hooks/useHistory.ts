import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { isStatus } from "../components/runStatus";
import { api } from "../services/api";
import type { HistoryPage } from "../types/run";

const limit = 10;

export function useHistory() {
  const [params, setParams] = useSearchParams();
  const filter = params.get("status");
  const status = isStatus(filter) ? filter : undefined;
  const start = Number(params.get("offset"));
  const offset =
    Number.isInteger(start) &&
    start >= 0 &&
    start <= 2147483647 &&
    start % limit === 0
      ? start
      : 0;
  const [page, setPage] = useState<HistoryPage>();
  const [error, setError] = useState("");
  const [attempt, retry] = useState(0);

  function changePage(next: number, filter: string = status ?? "") {
    const query = new URLSearchParams();
    if (isStatus(filter)) query.set("status", filter);
    if (next > 0) query.set("offset", String(next));
    setParams(query);
  }
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setPage(undefined);
    setError("");
    api.history({ offset, limit, status, signal }).then(
      (data) => {
        if (!signal.aborted) setPage(data);
      },
      (e) => {
        if (!signal.aborted) setError(e.message);
      },
    );
    return () => controller.abort();
  }, [offset, status, attempt]);

  return {
    page,
    error,
    status,
    number: offset / limit + 1,
    refresh: () => retry((n) => n + 1),
    filterBy: (value: string) => changePage(0, value),
    previous: () => changePage(offset - limit),
    next: () => {
      if (page?.next_offset != null) changePage(page.next_offset);
    },
  };
}
