# Task 10 — Trace Replay, Execution Limits & Cost Observability

## 1. Purpose and Reuse of Existing Components

Task 10 completes MASE V2 observability, zero-execution trace replay, and per-run resource governance on top of the existing Task 02–08 stack without duplicating core abstractions:

- Reuses `TraceRepository`, `EventStream`, `MessageBus`, `Orchestrator`, `ExecutionMetrics`, `LLMUsage`, PostgreSQL tables (`runs`, `run_events`, `run_messages`, `run_metrics`), REST routes, WebSocket cursor streaming (`?after=N`), and the React `Timeline` / `useReplay` UI.
- Adds a pure deterministic replay core (`backend/core/trace/replay.py`), per-run budget tracking & cost estimation (`backend/core/orchestrator/budget.py`, `pricing.py`), extended `ExecutionPolicy` limits (`backend/core/orchestrator/execution_policy.py`), and additive PostgreSQL columns (`0003_task10_limits`).

---

## 2. Trace Replay Architecture

### Core Flow

1. **Ordered Persistence:** Every runtime event receives a strictly monotonic `sequence_number` (1-based) in `EventStream` and is committed atomically in PostgreSQL (`run_events` with `UNIQUE (run_id, sequence_number)` and `CHECK (sequence_number > 0)`).
2. **Zero-Execution Reconstruction (`backend/core/trace/replay.py`):**
   - `replay_events(recorded_events, *, expected_run_id=None, up_to_sequence=None)` validates:
     - exact `1..N` sequence continuity (no gaps, no duplicates, monotonic ordering),
     - consistent `run_id` across all events,
     - terminal event (`run.completed`, `run.failed`, or `run.cancelled`) appears at most once and strictly at the end of the trace.
   - Reconstructs `ReplaySnapshot` (`service`, `user_input`, `plan_id`, `status`, `messages`, `steps`, `tool_calls`, `final_result`, `error`, `cancel_reason`, `metrics`) **exclusively** from persisted event payloads.
   - Never invokes LLMs, agents, embeddings, PDF extraction, or search providers.
3. **Database & API Endpoints:**
   - `TraceRepository.replay(run_id, up_to_sequence=None)` executes inside a `REPEATABLE READ READ ONLY` transaction and calls `verify_trace_against_run(...)` to confirm `run_events` matches `runs.status`, `runs.last_sequence`, `runs.final_result`, and `runs.error`.
   - `GET /api/v1/runs/{run_id}/trace` preserves the existing Task 06 relational trace response (`run`, `messages`, `events`, `metrics`).
   - `GET /api/v1/runs/{run_id}/replay` (optional `?up_to_sequence=N`) exposes the verified `ReplaySnapshot` directly from PostgreSQL. Why added alongside `/trace`: `/trace` returns raw relational projections, whereas `/replay` returns a server-verified reconstructed simulation state (`steps`, `tool_calls`, `final_result`, `integrity_verified`, `replayed_without_execution`) without re-executing any step.
   - `WS /api/v1/runs/{run_id}/events?after=N` streams persisted events from PostgreSQL in `sequence_number` order and handles cursor resumption (`4400` on future cursors, `4404` on missing runs, `1000` on completed/failed/cancelled runs).

---

## 3. Execution Policy & Limits

`ExecutionPolicy` (`backend/core/orchestrator/execution_policy.py`) is strictly validated (`frozen=True, extra="forbid", strict=True, allow_inf_nan=False`):

| Field | Unit | Default | Rationale (Local / Academic MVP) |
| --- | --- | --- | --- |
| `timeout_seconds` | seconds | `30.0` (`> 0`) | Existing per-agent attempt timeout. |
| `run_timeout_seconds` | seconds | `300.0` (`> 0` or `None`) | Bounds total wall-clock duration across steps and retries; accommodates 4-step Brainstorm and multi-batch Document Analyzer runs. |
| `max_retries` | retries | `2` (`>= 0`) | Additional attempts per step after retryable failures. |
| `retry_delay_seconds` | seconds | `0.1` (`>= 0`) | Fixed delay between retries. |
| `max_llm_calls` | calls | `30` (`>= 0` or `None`) | Covers Brainstorm (`<= 4` steps), Research, and max-256-passage Document Analyzer (`<= 22` batches of 12) while halting loops. |
| `max_tokens` | tokens | `100_000` (`>= 0` or `None`) | Protects local/API token spend on multi-step or batched runs. |
| `max_cost_usd` | USD | `None` (`>= 0.0` or `None`) | Opt-in financial cap; disabled by default so offline `mock` or unpriced models are not blocked unless configured. |
| `max_tool_calls` | calls | `30` (`>= 0` or `None`) | Bounds external/tracked tool invocations (`tool.called`). |
| `strict_budget` | bool | `True` | Conservative enforcement: blocks further calls if required usage or pricing data is missing. |

Incoherent configurations (e.g. explicitly setting `run_timeout_seconds < timeout_seconds`) and invalid values (negatives, `0` timeouts, `NaN`, `Inf`, `bool` for `int`, extra fields) are rejected at validation time (HTTP `422` on `POST /api/v1/runs`).

---

## 4. Budget Lifecycle, Reservation & Reconciliation

Each run owns an isolated `RunBudgetTracker` (`backend/core/orchestrator/budget.py`) bound to the run's async execution context via `contextvars.ContextVar` and guarded by an `asyncio.Lock` for parallel branches:

1. **Pre-call Check & Provisional Reservation (`reserve_llm_call`):**
   - Verifies remaining monotonic run duration (`run_timeout_seconds`).
   - Enforces `max_llm_calls` (counts started calls, including failed/timed-out attempts, so retries never reset or bypass the cap).
   - Estimates prompt tokens (`~4 chars/token`) and enforces explicit generation bounds whenever `max_tokens` or `max_cost_usd` is active:
     - When `request.max_tokens` is omitted (such as Brainstorm requests), computes an explicit bounded `effective_max_tokens = min(DEFAULT_COMPLETION_TOKEN_CAP, remaining_completion, affordable_completion)` (`DEFAULT_COMPLETION_TOKEN_CAP = 4096`) and forwards it on the outbound `LLMRequest`.
     - If remaining token or cost budget cannot accommodate at least 1 completion token, blocks the call before dispatch (`TOKEN_BUDGET_EXCEEDED` or `COST_BUDGET_EXCEEDED`).
     - Reserves `reserved_tokens = est_prompt + effective_max_tokens` and `reserved_cost_usd = pricing.calculate_cost_usd(est_prompt, effective_max_tokens)` matching the exact bounded request.
   - Enforces `max_cost_usd` if configured; blocks conservatively (`reason="missing_pricing"`) when model pricing is unavailable.
2. **Failure Classification & Reconciliation (`reconcile_llm_success` / `reconcile_llm_failure_sync`):**
   - Releases provisional reservations atomically (even under `asyncio.CancelledError`).
   - Distinguishes **pre-dispatch failures with proven zero consumption** (`httpx.ConnectError`, `httpx.ConnectTimeout`, HTTP `429` / `400` / `401` / `403`, `consumption_possible=False`) — which remain retryable under `strict_budget=True` — from **post-dispatch failures with potentially unknown consumption** (`httpx.ReadTimeout`, `httpx.ReadError`, HTTP `5xx`, mid-flight `CancelledError` / timeout, `consumption_possible=True`) and **responses omitting `usage`**.
   - In `strict_budget=True`, any prior unknown usage or unknown cost blocks subsequent LLM/tool calls under active token or cost budgets rather than treating unknown consumption as zero.
   - Records reported `LLMUsage` (`reported_prompt_tokens`, `reported_completion_tokens`, `reported_total_tokens`) when returned by the provider, or tracks `unknown_usage_calls` + char-based estimates (`estimated_*_tokens`) when `usage` is omitted.
   - Checks post-call totals against `max_tokens` and `max_cost_usd`; never pretends a completed remote call can be undone—records real consumption first, then raises `BudgetExceededError`.
3. **Tool Financial & Call Tracking (`check_and_record_tool_call_sync`):**
   - Verifies both `max_tool_calls` and `max_cost_usd` (including already committed costs AND active in-flight LLM `reserved_cost_usd`) **before** incrementing `tool_calls_started` or executing the tool.
   - Distinguishes **explicitly free tools** (`ToolPricing(price_per_call_usd=0.0)`) from **unpriced tools** (`cost_known=False`). Under `max_cost_usd` with `strict_budget=True`, unpriced tools are blocked (`reason="missing_tool_pricing"`) without incrementing `tool_calls_started`, while `tool_calls_blocked` is recorded.

---

## 5. Timeouts & Error Distinction

- Monotonic timing (`time.perf_counter()`) drives `elapsed_seconds()` and `remaining_run_seconds()`.
- `Orchestrator` wraps `_schedule()` in `asyncio.timeout(policy.run_timeout_seconds)` while keeping `asyncio.timeout(policy.timeout_seconds)` per attempt.
- Before sleeping for a retry, `_execute_step()` verifies `retry_delay_seconds < remaining_run_seconds()`; otherwise it prevents the retry immediately with `GLOBAL_TIMEOUT_ERROR`.
- Distinct `ErrorCode` values (`backend/schemas/enums.py`):
  - `TIMEOUT_ERROR`: individual agent attempt timeout (retryable within `max_retries` and global timeout).
  - `GLOBAL_TIMEOUT_ERROR`: total run duration limit exceeded (non-retryable).
  - `LLM_CALL_LIMIT_EXCEEDED`: `max_llm_calls` exceeded (non-retryable).
  - `TOKEN_BUDGET_EXCEEDED`: `max_tokens` exceeded or unverifiable in `strict_budget` mode (non-retryable).
  - `COST_BUDGET_EXCEEDED`: `max_cost_usd` exceeded or missing pricing (non-retryable).
  - `TOOL_CALL_LIMIT_EXCEEDED`: `max_tool_calls` exceeded (non-retryable).
  - `RATE_LIMIT_ERROR`, `LLM_PROVIDER_ERROR`, `AGENT_EXECUTION_FAILED`, `INTERNAL_ERROR`, `CANCELLED`: existing semantics preserved.

---

## 6. Metrics & Cost Calculation

### Non-Double-Counted Metrics (`backend/schemas/metrics.py`)

`RunExecutionSummary` records:
- **Wall-clock run duration (`duration_ms`)** vs **cumulative agent attempt duration (`agent_duration_ms`, which can exceed `duration_ms` under parallel branches)** vs **LLM call duration (`llm_duration_ms`)** vs **retry wait time (`retry_wait_ms`)**.
- **Breakdown views:** `attempts` (`AttemptMetricRecord`), `by_step`, `by_agent`, plus `run_id`, `service`, `plan_id`, `status`, `error_code`, `limit_exceeded`, `termination_reason`.
- `finalize_attempt` ingests `AgentResult.metrics` only when `llm_calls == 0` for that attempt so `StubAgent` unit tests work without double counting tracked LLM calls.

### Cost Calculation (`backend/core/orchestrator/pricing.py`)

Formula:
$$\text{estimated\_cost\_usd} = \frac{\text{prompt\_tokens}}{1\,000\,000} \times \text{input\_price\_per\_million\_usd} + \frac{\text{completion\_tokens}}{1\,000\,000} \times \text{output\_price\_per\_million\_usd}$$

- Groq list rates per million input and output tokens are $0.17 and $0.36 for [GPT-OSS 20B](https://console.groq.com/docs/model/openai/gpt-oss-20b), and $0.33 and $0.71 for [GPT-OSS 120B](https://console.groq.com/docs/model/openai/gpt-oss-120b). Estimates apply standard input rates to all prompt tokens.
- **Verified default:** `openai / gpt-4o-mini` (`$0.15 / 1M` input, `$0.60 / 1M` output, verified on `openai.com/api/pricing` on `2026-12-29`).
- **Configurable:** `MASE_LLM_PRICING_JSON` and `MASE_TOOL_PRICING_JSON` environment variables or explicit `PricingCatalog`.
- **Unknown & Mock Policy:** `mock` and unpriced models/tools report `cost_known=False`, `estimated_cost_usd=None` (`cost_status="not_applicable_mock"` or `"unknown"`). Unknown costs are **never** coerced to `0.0`.
- **Tests & Demos:** Use `PricingCatalog.synthetic_test_catalog(...)` explicitly marked `is_synthetic=True`, `cost_status="estimated_synthetic"`.

---

## 7. PostgreSQL Persistence (`0003_task10_limits`)

Migration `backend/database/migrations/versions/0003_task10_execution_limits.py` (head over `0002_documents`) adds nullable JSONB columns preserving all pre-Task 10 rows:
- `runs.execution_policy`
- `runs.execution_summary`
- `run_metrics.attempt_history`

`RunDetail` exposes `execution_policy` and `execution_summary`; `RunSummary` exposes lightweight computed fields (`total_tokens`, `llm_calls`, `estimated_cost_usd`, `cost_known`, `limit_exceeded`); `StepMetrics` exposes optional `attempt_history`.

---

## 8. Frontend & Demo / Test Procedures

- `frontend/components/RunMetricsCard.tsx` (rendered on `Run.tsx`) displays Live vs Replay mode, duration breakdown, tokens, LLM/tool call counts, estimated or unknown cost (never displaying unknown cost as free), and French explanations when a limit stopped the run.
- **Run unit + PostgreSQL integration tests:**
  ```powershell
  $env:MASE_TEST_DATABASE_URL = "postgresql+asyncpg://mase:mase_local@127.0.0.1:55440/mase_task10_test"
  .\.venv\Scripts\python.exe -m alembic upgrade head
  .\.venv\Scripts\python.exe -m pytest -v tests
  ```
- **Run end-to-end demonstration (5 scenarios + Uvicorn restart + PostgreSQL check):**
  ```powershell
  .\.venv\Scripts\python.exe -m scripts.demo_task10 --port 58010
  ```

---

## 9. Known Limitations & Contribution to Tasks 11–12

- Pre-call reservations use an approximate four characters per token. Cancellation cannot undo a dispatched request. Configure rates for additional providers and tools via `MASE_LLM_PRICING_JSON` and `MASE_TOOL_PRICING_JSON`. See the [Research setup](research-service.md#live-evaluation-setup) for Tavily pricing.
- **Tasks 11 & 12 readiness:** Every persisted run now captures `service`, `plan_id`, `status`, `error_code`, `duration_ms`, `agent_duration_ms`, `llm_duration_ms`, `total_tokens`, `llm_calls`, `tool_calls`, `estimated_cost_usd`, and `cost_known` directly in `runs.execution_summary` for benchmark aggregation (Task 11) and offline learned-router training (Task 12).
