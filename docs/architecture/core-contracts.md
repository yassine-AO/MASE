# MASE V2 — Core Contracts & Schemas

## 1. Purpose

Task 02 defines the shared **core contracts** for MASE V2 using **Python 3.11+**, **Pydantic V2**, **UUIDs**, and **timezone-aware UTC timestamps**.

These contracts act as the single source of truth across all future components—agents, services, Agent Registry, Message Bus, Shared Memory, Orchestrator, Router, FastAPI endpoints, WebSocket streaming, and Trace Store—so that all three team members can develop in parallel without schema drift or integration mismatches.

> **Scope note:** Task 02 defines contracts and validation rules only. No runtime orchestrator, router, message bus, database persistence, LLM adapter, or service logic is implemented here.

---

## 2. File Locations

```text
backend/
├── agents/
│   ├── __init__.py          # Exports BaseAgent
│   └── base.py              # Abstract BaseAgent interface
└── schemas/
    ├── __init__.py          # Re-exports all schema classes, enums, and helpers
    ├── enums.py             # Shared enums + utc_now() + UtcDatetime validator
    ├── errors.py            # ErrorResponse schema
    ├── agent.py             # ExecutionMetrics, AgentDefinition, AgentContext, AgentResult
    ├── message.py           # Message schema
    ├── plan.py              # ExecutionStep, ExecutionPlan (with DAG validation)
    ├── run.py               # RunState + VALID_RUN_TRANSITIONS
    └── events.py            # BaseEvent, 13 typed payloads/events, TraceEvent, TraceEventAdapter
```

All contract models set `model_config = ConfigDict(extra="forbid")` to reject unexpected fields, use `JsonValue` for all serializable payload dictionaries (rejecting non-JSON-serializable Python objects at validation time), and use `NonEmptyStr` to strip whitespace and reject empty/whitespace-only identifiers and messages. All timestamps use `UtcDatetime`, which rejects naive `datetime` objects and normalizes timezone-aware timestamps to UTC.

---

## 3. Contract Overview

```mermaid
flowchart LR
    API["FastAPI / Services"] --> RS["RunState (run.py)"]
    Router["Router"] --> EP["ExecutionPlan (plan.py)"]
    Orch["Orchestrator"] --> RS
    Orch --> EP
    Orch --> AC["AgentContext (agent.py)"]
    AC --> BA["BaseAgent (agents/base.py)"]
    BA --> AR["AgentResult (agent.py)"]
    BA <--> MB["Message (message.py)"]
    Orch --> EV["TraceEvent (events.py)"]
    MB --> EV
    Errors["ErrorResponse (errors.py)"] --> RS
    Errors --> AR
    Errors --> EV
```

---

## 4. Contract Specifications

### 4.1. Enumerations & Time Utilities (`backend/schemas/enums.py`)

- `utc_now() -> datetime`: Returns current timezone-aware UTC datetime.
- `UtcDatetime`: Annotated `datetime` that rejects naive datetimes and normalizes aware datetimes to `timezone.utc`.
- `NonEmptyStr`: Annotated `str` (`strip_whitespace=True, min_length=1`) rejecting empty or whitespace-only strings.
- `ServiceType`: `"brainstorm"`, `"research"`, `"document_analyzer"`
- `RunStatus`: `"pending"`, `"running"`, `"completed"`, `"failed"`, `"cancelled"`
- `AgentExecutionStatus`: `"success"`, `"failed"`, `"skipped"`
- `MessageType`: `"task.request"`, `"task.result"`, `"critique"`, `"refinement"`, `"verification"`, `"error"`, `"system"`
- `EventType`: `"run.created"`, `"run.started"`, `"run.completed"`, `"run.failed"`, `"run.cancelled"`, `"plan.selected"`, `"agent.started"`, `"agent.completed"`, `"agent.failed"`, `"message.sent"`, `"tool.called"`, `"tool.completed"`, `"tool.failed"`
- `ErrorCode`: `"VALIDATION_ERROR"`, `"INVALID_PLAN"`, `"INVALID_STATE_TRANSITION"`, `"AGENT_NOT_FOUND"`, `"AGENT_EXECUTION_FAILED"`, `"TOOL_EXECUTION_FAILED"`, `"LLM_PROVIDER_ERROR"`, `"TIMEOUT_ERROR"`, `"RATE_LIMIT_ERROR"`, `"INTERNAL_ERROR"`

---

### 4.2. Agent Contract (`backend/agents/base.py` & `backend/schemas/agent.py`)

Every specialized agent (Brainstorm, Research, Document Analyzer) must subclass `BaseAgent`:

- `BaseAgent.definition` *(abstract property)* -> `AgentDefinition`
- `BaseAgent.agent_id` *(property)* -> `str` (`self.definition.agent_id`)
- `BaseAgent.execute(context: AgentContext) -> AgentResult` *(async abstract method)*

#### Schemas
- **`ExecutionMetrics`** (`allow_inf_nan=False`):
  - `duration_ms: float | None` (`>= 0.0`, finite)
  - `model_name: NonEmptyStr | None`
  - `prompt_tokens: int | None` (`>= 0`)
  - `completion_tokens: int | None` (`>= 0`)
  - `total_tokens: int | None` (`>= 0`; must equal `prompt_tokens + completion_tokens` when all three are provided)
  - `estimated_cost_usd: float | None` (`>= 0.0`, finite)
- **`AgentDefinition`**:
  - `agent_id: NonEmptyStr`, `name: NonEmptyStr`, `description: NonEmptyStr`, `service: ServiceType`
  - `capabilities: list[NonEmptyStr]`, `required_tools: list[NonEmptyStr]`
- **`AgentContext`**:
  - `run_id: UUID`, `step_id: NonEmptyStr`, `user_input: NonEmptyStr`
  - `previous_outputs: dict[str, JsonValue]`, `metadata: dict[str, JsonValue]`
- **`AgentResult`**:
  - `agent_id: NonEmptyStr`, `step_id: NonEmptyStr`, `output: dict[str, JsonValue]`, `status: AgentExecutionStatus`
  - `metrics: ExecutionMetrics | None`, `error: ErrorResponse | None`
  - **Consistency rules:** `SUCCESS` requires `error is None`; `FAILED` requires `error is not None`; `SKIPPED` requires `error is None` and `output == {}`.

#### Python Example
```python
from backend.agents import BaseAgent
from backend.schemas import AgentContext, AgentDefinition, AgentExecutionStatus, AgentResult, ServiceType

class IdeatorAgent(BaseAgent):
    @property
    def definition(self) -> AgentDefinition:
        return AgentDefinition(
            agent_id="brainstorm.ideator",
            name="Ideator",
            description="Generates initial ideas.",
            service=ServiceType.BRAINSTORM,
            capabilities=["idea_generation"],
            required_tools=["llm"],
        )

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            agent_id=self.agent_id,
            step_id=context.step_id,
            output={"ideas": ["Idea 1", "Idea 2"]},
            status=AgentExecutionStatus.SUCCESS,
        )
```

---

### 4.3. Message Contract (`backend/schemas/message.py`)

`Message` standardizes communication across the Message Bus:

- `message_id: UUID` (auto-generated)
- `run_id: UUID`
- `sender: str` (`min_length=1`)
- `recipient: str | None` (`min_length=1` if provided)
- `message_type: MessageType`
- `payload: dict[str, Any]`
- `timestamp: UtcDatetime` (auto-generated UTC)

#### JSON Example
```json
{
  "message_id": "2c8d3f6a-4f3d-4a2e-9b25-1b9c1d3e4f50",
  "run_id": "11111111-2222-3333-4444-555555555555",
  "sender": "brainstorm.ideator",
  "recipient": "brainstorm.critic",
  "message_type": "task.result",
  "payload": {"ideas": ["Campus rideshare subscription"]},
  "timestamp": "2026-12-11T09:30:00Z"
}
```

---

### 4.4. RunState Contract (`backend/schemas/run.py`)

`RunState` tracks an isolated execution run. Mutable fields (`completed_steps`, `intermediate_outputs`, `errors`) use `default_factory` so separate instances never share state.

#### Fields
- `run_id: UUID`, `service: ServiceType`, `user_input: str`
- `status: RunStatus` (default `RunStatus.PENDING`)
- `plan_id: str | None`
- `completed_steps: list[str]`
- `intermediate_outputs: dict[str, Any]`
- `final_result: dict[str, Any] | None`
- `errors: list[ErrorResponse]`
- `created_at: UtcDatetime`, `updated_at: UtcDatetime`, `started_at: UtcDatetime | None`, `completed_at: UtcDatetime | None`

#### Lifecycle & Transitions

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: transition_to(RUNNING)
    pending --> failed: transition_to(FAILED)
    pending --> cancelled: transition_to(CANCELLED)
    running --> completed: transition_to(COMPLETED)
    running --> failed: transition_to(FAILED)
    running --> cancelled: transition_to(CANCELLED)
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

`RunState.can_transition_to(target_status)` checks `VALID_RUN_TRANSITIONS`, and `RunState.transition_to(target_status, *, final_result=None, error=None)` validates the complete candidate state via `RunState.model_validate(...)` before mutating `self` (so rejected transitions or non-JSON `final_result` values leave the original `RunState` unchanged). Direct assignment to `RunState.status` is blocked (`AttributeError`). Lifecycle invariants enforce timestamp ordering (`created_at <= started_at <= completed_at <= updated_at`) and status-specific requirements (`COMPLETED` requires `started_at`, `completed_at`, and `final_result`; `FAILED` requires `completed_at` and at least one `ErrorResponse`; `RUNNING` requires `started_at` and no `final_result`). These invariants are also enforced on direct instantiation and JSON deserialization.

---

### 4.5. Execution Plan Contract (`backend/schemas/plan.py`)

- **`ExecutionStep`**: `step_id: str`, `agent_id: str`, `depends_on: list[str]`, `description: str | None`
- **`ExecutionPlan`**: `plan_id: str`, `service: ServiceType`, `steps: list[ExecutionStep]`, `final_step_id: str`

#### Validation Rules (`validate_plan_graph` & `validate_unique_dependencies`)
1. Must contain at least one step (`steps` non-empty).
2. All `step_id` values must be unique.
3. No step may contain duplicate entries in `depends_on`.
4. No step may depend on itself (`step_id in depends_on`).
5. Every dependency in `depends_on` must reference an existing `step_id`.
6. The dependency graph must be acyclic (validated via 3-state DFS).
7. `final_step_id` must exist in `steps` and must be **terminal** (no other step may depend on `final_step_id`).
8. Disconnected or auxiliary steps not on a path to `final_step_id` are permitted by the schema; the future orchestrator decides whether to run them or only ancestors of `final_step_id`.

#### Sequential vs. Parallel Plans

```mermaid
flowchart LR
    subgraph Sequential
        S1["ideate"] --> S2["critique"] --> S3["refine (final)"]
    end
    subgraph Parallel
        P1["ideate_a"] --> P3["synthesize (final)"]
        P2["ideate_b"] --> P3
    end
```

#### JSON Example (Parallel Plan)
```json
{
  "plan_id": "brainstorm.parallel",
  "service": "brainstorm",
  "steps": [
    {"step_id": "ideate_a", "agent_id": "brainstorm.ideator_a", "depends_on": []},
    {"step_id": "ideate_b", "agent_id": "brainstorm.ideator_b", "depends_on": []},
    {"step_id": "synthesize", "agent_id": "brainstorm.refiner", "depends_on": ["ideate_a", "ideate_b"]}
  ],
  "final_step_id": "synthesize"
}
```

---

### 4.6. Typed Event Contracts (`backend/schemas/events.py`)

All 13 events inherit from `BaseEvent` (`event_id`, `run_id`, `sequence_number`, `timestamp`) and bind a `Literal[EventType.*]` `event_type` to a dedicated payload class via the `TraceEvent` discriminated union and `TraceEventAdapter`. Both `BaseEvent` and all payload classes are configured with `frozen=True` and `allow_inf_nan=False` (note: deep immutability of nested JSON dicts across persistence is enforced by the future append-only Trace Store). For replay without re-calling external models, `AgentCompletedPayload` includes `output`, `MessageSentPayload` includes `payload`, and `ToolCompletedPayload` includes `result`.

| Event Type | Event Class | Payload Class |
| :--- | :--- | :--- |
| `run.created` | `RunCreatedEvent` | `RunCreatedPayload` |
| `run.started` | `RunStartedEvent` | `RunStartedPayload` |
| `run.completed` | `RunCompletedEvent` | `RunCompletedPayload` |
| `run.failed` | `RunFailedEvent` | `RunFailedPayload` |
| `run.cancelled` | `RunCancelledEvent` | `RunCancelledPayload` |
| `plan.selected` | `PlanSelectedEvent` | `PlanSelectedPayload` |
| `agent.started` | `AgentStartedEvent` | `AgentStartedPayload` |
| `agent.completed` | `AgentCompletedEvent` | `AgentCompletedPayload` |
| `agent.failed` | `AgentFailedEvent` | `AgentFailedPayload` |
| `message.sent` | `MessageSentEvent` | `MessageSentPayload` |
| `tool.called` | `ToolCalledEvent` | `ToolCalledPayload` |
| `tool.completed` | `ToolCompletedEvent` | `ToolCompletedPayload` |
| `tool.failed` | `ToolFailedEvent` | `ToolFailedPayload` |

#### Python Example
```python
from uuid import uuid4
from backend.schemas import AgentStartedEvent, AgentStartedPayload, TraceEventAdapter

event = AgentStartedEvent(
    run_id=uuid4(),
    sequence_number=1,
    payload=AgentStartedPayload(agent_id="brainstorm.ideator", step_id="step_1"),
)
parsed = TraceEventAdapter.validate_json(event.model_dump_json())
```

---

### 4.7. Error Contract (`backend/schemas/errors.py`)

`ErrorResponse` provides a safe, structured error format:
- `error_code: ErrorCode`
- `message: str` (`min_length=1`)
- `run_id: UUID | None`, `step_id: str | None`, `agent_id: str | None`
- `retryable: bool` (default `False`)
- `details: dict[str, Any] | None`

Never place API keys, credentials, or raw exception tracebacks inside `message` or `details`.

---

## 5. Integration Guide for Future Components

- **Agent Registry:** Store and validate `AgentDefinition` and `ExecutionPlan` instances.
- **Orchestrator:** Accept `RunState` + `ExecutionPlan`, manage `RunState.transition_to(...)`, build `AgentContext`, await `agent.execute(context)`, and emit `TraceEvent`s.
- **Message Bus:** Transport `Message` objects and emit `MessageSentEvent`s.
- **Shared Memory:** Manage per-run `RunState` instances in isolation.
- **Router:** Select an `ExecutionPlan` (or `plan_id`) for a `ServiceType` and emit `PlanSelectedEvent`.
- **Trace Store & Replay:** Persist independent serialized snapshots of `TraceEvent` objects (so nested payload mutations cannot alter historical traces), enforce unique and strictly increasing `sequence_number` values within each run, and deserialize them with `TraceEventAdapter.validate_json(...)`.

### Architectural & Integration Decisions (Task 02 Sign-off)

1. **Full Plan Execution:** The future Orchestrator must execute all steps declared in the selected `ExecutionPlan` unless the plan is explicitly changed by the routing mechanism.
2. **Trace Snapshot Isolation:** The future Trace Store must capture independent serialized snapshots of events to prevent nested payload mutations from modifying historical traces.
3. **Event Sequencing:** Event `sequence_number` values must be unique and increasing within each run.
4. **Execution Policies:** Timeout and retry execution policies belong to the future orchestration implementation, not the static contract schemas.
