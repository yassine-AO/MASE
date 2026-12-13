# MASE V2 — Routing & Registry Architecture (Task 03)

> **Status:** Implemented on `feature/task-03-rule-router-registry` (pending team review).  
> **Scope:** Deterministic rule-based routing and validated metadata registries for the MVP Brainstorm catalogue. Future tasks (Orchestrator, Message Bus, Production Agents, FastAPI endpoints, Database, Learned Router) are **not** implemented here.

---

## 1. Purpose of Task 03

Task 03 establishes the deterministic routing foundation and the validated metadata catalogue for MASE V2:

- Store and validate static `AgentDefinition` metadata (`AgentRegistry`).
- Store and validate `ExecutionPlan` DAGs against `AgentRegistry` (`PlanRegistry`).
- Provide a reproducible factory for the MVP Brainstorm catalogue (`build_mvp_catalog()`).
- Deterministically route `(service, user_input)` requests to an approved `ExecutionPlan` (`RuleRouter`).
- Explicitly reject unknown services, unavailable services (`research`, `document_analyzer`), malformed inputs, and invalid or inconsistent plans.

---

## 2. Architectural Boundaries

Task 03 operates strictly on **static metadata** and **plan selection**:

```mermaid
flowchart LR
    Caller["API / Service Layer (Future)"] -->|"service, user_input"| Router["RuleRouter (Task 03)"]
    Router -->|"selects plan_id"| PR["PlanRegistry (Task 03)"]
    PR -->|"validates agent_id & service"| AR["AgentRegistry (Task 03)"]
    Router -->|"returns ExecutionPlan copy"| Caller
    Caller -->|"RunState + ExecutionPlan"| Orch["Orchestrator (Task 04 - Future)"]
    Orch -->|"resolves agent_id to BaseAgent"| Agents["Agent Implementations (Task 05 - Future)"]
```

- **No execution:** Task 03 never instantiates or runs `BaseAgent` implementations.
- **No lifecycle mutation:** Task 03 never mutates `RunState`, emits `TraceEvent`s, or assigns `sequence_number` values.
- **No HTTP layer:** Domain exceptions are pure Python exceptions; FastAPI HTTP translation belongs to Task 06.
- **No LLM/network/ML calls:** All routing decisions are pure, deterministic, in-memory rules.

---

## 3. Module Responsibilities

| Module | Responsibility |
| :--- | :--- |
| `backend/core/registry/agent_registry.py` | Stores `AgentDefinition` metadata indexed by `agent_id`; enforces uniqueness, revalidation, service filtering, deterministic ordering, and defensive copying. |
| `backend/core/registry/plan_registry.py` | Stores `ExecutionPlan` DAGs indexed by `plan_id`; enforces structural Pydantic revalidation, `AgentRegistry` resolution, service consistency, and provisional step connectivity. |
| `backend/core/registry/catalog.py` | Factory `build_mvp_catalog()` creating fresh, independent `AgentRegistry` and `PlanRegistry` instances populated with the MVP Brainstorm catalogue. |
| `backend/core/registry/exceptions.py` | Registry domain exception hierarchy mapped to existing `ErrorCode` values (`VALIDATION_ERROR`, `AGENT_NOT_FOUND`, `INVALID_PLAN`). |
| `backend/router/rule_router.py` | `Router` protocol, deterministic text normalization (`NFKC`, casefold, accent stripping, whitespace collapse), ordered Brainstorm keyword rules, and `RuleRouter`. |
| `backend/router/exceptions.py` | Router domain exception hierarchy (`InvalidRoutingInputError`, `UnknownServiceError`, `ServiceUnavailableError`, `RoutingConfigurationError`). |

---

## 4. Public Interfaces

### `AgentRegistry` (`backend.core.registry`)

```python
class AgentRegistry:
    def register(self, definition: AgentDefinition) -> None: ...
    def get(self, agent_id: str) -> AgentDefinition: ...
    def contains(self, agent_id: str) -> bool: ...
    def list_agents(self, service: ServiceType | None = None) -> list[AgentDefinition]: ...
```

### `PlanRegistry` (`backend.core.registry`)

```python
class PlanRegistry:
    def __init__(self, agent_registry: AgentRegistry) -> None: ...
    def validate_plan(self, plan: ExecutionPlan) -> ExecutionPlan: ...
    def register(self, plan: ExecutionPlan) -> None: ...
    def get(self, plan_id: str) -> ExecutionPlan: ...
    def contains(self, plan_id: str) -> bool: ...
    def list_plans(self, service: ServiceType | None = None) -> list[ExecutionPlan]: ...
```

### `build_mvp_catalog` (`backend.core.registry`)

```python
class MvpCatalog(NamedTuple):
    agent_registry: AgentRegistry
    plan_registry: PlanRegistry

def build_mvp_catalog() -> MvpCatalog: ...
```

### `Router` & `RuleRouter` (`backend.router`)

```python
class Router(Protocol):
    def route(self, service: ServiceType | str, user_input: str) -> ExecutionPlan: ...

class RuleRouter:
    def __init__(self, plan_registry: PlanRegistry) -> None: ...
    def select_rule(self, service: ServiceType | str, user_input: str) -> tuple[str, str]: ...
    def route(self, service: ServiceType | str, user_input: str) -> ExecutionPlan: ...
```

---

## 5. Registry Relationships

```mermaid
classDiagram
    class AgentRegistry {
        -_agents: dict[str, AgentDefinition]
        +register(definition)
        +get(agent_id) AgentDefinition
        +contains(agent_id) bool
        +list_agents(service) list[AgentDefinition]
    }
    class PlanRegistry {
        -_agent_registry: AgentRegistry
        -_plans: dict[str, ExecutionPlan]
        +validate_plan(plan) ExecutionPlan
        +register(plan)
        +get(plan_id) ExecutionPlan
        +contains(plan_id) bool
        +list_plans(service) list[ExecutionPlan]
    }
    class RuleRouter {
        -_plan_registry: PlanRegistry
        +select_rule(service, user_input) tuple[str, str]
        +route(service, user_input) ExecutionPlan
    }
    PlanRegistry --> AgentRegistry : validates agent_id & service
    RuleRouter --> PlanRegistry : retrieves validated plan
```

---

## 6. Agent Catalogue (MVP Brainstorm)

> **Important:** These entries are static `AgentDefinition` metadata records only. Production `BaseAgent` implementations do not exist yet (Task 05).

| Agent ID | Name | Service | Capabilities | Required Tools |
| :--- | :--- | :--- | :--- | :--- |
| `brainstorm.generator` | Idea Generator | `brainstorm` | `idea_generation` | `llm` |
| `brainstorm.critic` | Critic | `brainstorm` | `critique`, `risk_identification` | `llm` |
| `brainstorm.feasibility` | Feasibility Analyst | `brainstorm` | `feasibility_analysis`, `constraint_evaluation` | `llm` |
| `brainstorm.synthesizer` | Synthesizer | `brainstorm` | `synthesis` | `llm` |

No `research` or `document_analyzer` agents or plans are registered in the MVP catalogue.

---

## 7. Plan Catalogue (MVP Brainstorm)

```mermaid
flowchart TD
    subgraph Simple["brainstorm.simple.v1"]
        S_GEN["generate (brainstorm.generator)"] --> S_SYN["synthesize (brainstorm.synthesizer, final)"]
    end
    subgraph Standard["brainstorm.standard.v1"]
        ST_GEN["generate (brainstorm.generator)"] --> ST_CRT["critique (brainstorm.critic)"]
        ST_CRT --> ST_SYN["synthesize (brainstorm.synthesizer, final)"]
    end
    subgraph Advanced["brainstorm.advanced.v1"]
        A_GEN["generate (brainstorm.generator)"] --> A_CRT["critique (brainstorm.critic)"]
        A_GEN --> A_FEA["feasibility (brainstorm.feasibility)"]
        A_CRT --> A_SYN["synthesize (brainstorm.synthesizer, final)"]
        A_FEA --> A_SYN
    end
```

---

## 8. Routing Flow, Rules & Priorities

```mermaid
flowchart TD
    IN["route(service, user_input)"] --> VAL_SVC{"Valid ServiceType?"}
    VAL_SVC -- No --> ERR_UNK["UnknownServiceError / InvalidRoutingInputError"]
    VAL_SVC -- Yes --> VAL_PROMPT{"Non-empty str prompt?"}
    VAL_PROMPT -- No --> ERR_IN["InvalidRoutingInputError"]
    VAL_PROMPT -- Yes --> AVAIL{"Service == brainstorm?"}
    AVAIL -- No --> ERR_UNAVAIL["ServiceUnavailableError"]
    AVAIL -- Yes --> NORM["normalize_routing_text(user_input)"]
    NORM --> R1{"ADVANCED_EXPLICIT?"}
    R1 -- Yes --> P_ADV["brainstorm.advanced.v1"]
    R1 -- No --> R2{"STANDARD_EXPLICIT?"}
    R2 -- Yes --> P_STD["brainstorm.standard.v1"]
    R2 -- No --> R3{"SIMPLE_EXPLICIT?"}
    R3 -- Yes --> P_SMP["brainstorm.simple.v1"]
    R3 -- No --> P_DEF["DEFAULT_STANDARD -> brainstorm.standard.v1"]
    P_ADV & P_STD & P_SMP & P_DEF --> FETCH["PlanRegistry.get(plan_id) + service check"]
    FETCH --> OUT["Return defensive ExecutionPlan copy"]
```

### Normalization Procedure (`normalize_routing_text`)

1. Unicode `NFKC` normalization.
2. `casefold()`.
3. `NFD` decomposition removing combining marks (`Mn` category) for accent-insensitive matching.
4. `NFC` recomposition and whitespace collapse (`\s+` -> single space, stripped).
5. Word-boundary matching (`(?<!\w)<keyword>(?!\w)`).

The original `user_input` is **never** mutated or replaced for downstream execution.

### Rule Priority

`ADVANCED_EXPLICIT` > `STANDARD_EXPLICIT` > `SIMPLE_EXPLICIT` > `DEFAULT_STANDARD`

| Rule ID | Target Plan | Trigger Keywords (FR / EN) |
| :--- | :--- | :--- |
| `ADVANCED_EXPLICIT` | `brainstorm.advanced.v1` | `analyse approfondie`, `en profondeur`, `etude de faisabilite`, `contraintes techniques`, `analyse des risques`, `analyse comparative`, `in-depth analysis`, `feasibility study`, `risk analysis`, `comprehensive analysis`, `trade-offs` |
| `STANDARD_EXPLICIT` | `brainstorm.standard.v1` | `critique`, `points faibles`, `avantages et inconvenients`, `weaknesses`, `pros and cons` |
| `SIMPLE_EXPLICIT` | `brainstorm.simple.v1` | `rapidement`, `reponse courte`, `resume rapide`, `quelques idees`, `quickly`, `brief answer`, `quick ideas`, `short answer`, `quick answer` |
| `DEFAULT_STANDARD` | `brainstorm.standard.v1` | Fallback when no explicit keyword rule matches. |

---

## 9. Error Handling

All exceptions inherit from `RegistryError` or `RouterError` and expose `.error_code` (reusing `backend.schemas.enums.ErrorCode`), `.reason`, `.details`, and `.to_error_response() -> ErrorResponse` without leaking secrets, raw Pydantic exception strings (`input_value`, `ctx`, doc URLs, or custom `ValueError` messages), raw untrusted identifiers (including duplicate-registration IDs or extra-field names), or full raw user prompts. Pydantic `ValidationError` failures are sanitized to `error_count` plus a list of `{"type": ..., "loc": [...]}` entries where any location segment outside the allowlisted schema fields is replaced with `"<redacted_field>"`. Validation and lookup boundaries raise `from None` so raw Pydantic or enum `ValueError` causes are not printed in default chained tracebacks.

| Exception | ErrorCode | Reason | Trigger |
| :--- | :--- | :--- | :--- |
| `InvalidAgentError` | `VALIDATION_ERROR` | `INVALID_AGENT` / `INVALID_SERVICE_FILTER` | Malformed/mutated `AgentDefinition` or invalid filter. |
| `DuplicateAgentError` | `VALIDATION_ERROR` | `DUPLICATE_AGENT` | Registering an existing `agent_id`. |
| `AgentNotFoundError` | `AGENT_NOT_FOUND` | `AGENT_NOT_FOUND` | Missing `agent_id` in `AgentRegistry` or `ExecutionPlan`. |
| `InvalidPlanError` | `INVALID_PLAN` | `INVALID_PLAN` / `DISCONNECTED_STEP` | Structural DAG failure or disconnected auxiliary step. |
| `CrossServiceAgentError` | `INVALID_PLAN` | `CROSS_SERVICE_AGENT` | Step agent belongs to a different `ServiceType` than the plan. |
| `DuplicatePlanError` | `INVALID_PLAN` | `DUPLICATE_PLAN` | Registering an existing `plan_id`. |
| `PlanNotFoundError` | `INVALID_PLAN` | `PLAN_NOT_FOUND` | Missing `plan_id` in `PlanRegistry`. |
| `InvalidRoutingInputError` | `VALIDATION_ERROR` | `INVALID_INPUT` | Non-string, empty, or whitespace-only prompt, or invalid `service` type. |
| `UnknownServiceError` | `VALIDATION_ERROR` | `UNKNOWN_SERVICE` | Unrecognized service string. |
| `ServiceUnavailableError` | `VALIDATION_ERROR` | `SERVICE_UNAVAILABLE` | Recognized service (`research`, `document_analyzer`) with no routing policy. |
| `RoutingConfigurationError` | `INVALID_PLAN` | `MISSING_TARGET_PLAN` / `SERVICE_MISMATCH` | Broken catalogue where selected plan is missing or has wrong service. |

### Safe Exception Logging Conventions (Task 04 & Task 06)

- **Catch domain exceptions and log structured fields only:** In Task 04 (Orchestrator) and Task 06 (FastAPI endpoints), catch `RegistryError` / `RouterError` and log `error.error_code.value`, `error.reason`, and `error.details` (or `error.to_error_response().model_dump()`), rather than logging raw `ValidationError` tracebacks or unvalidated caller inputs.
- **Never log raw user prompts or unvalidated payloads on error:** Do not include `user_input`, `AgentContext.previous_outputs`, API keys, or raw request JSON bodies in error logs or HTTP error responses.
- **Suppress raw validation cause chains:** Keep `raise ... from None` at validation boundaries if Task 04/06 wraps `ValidationError` so `input_value` payloads never appear in default exception tracebacks.

---

## 10. Validation Guarantees & Mutation Protection

- **Registration revalidation:** Both `AgentRegistry.register()` and `PlanRegistry.register()` reconstruct models via `model_validate(model.model_dump(mode="python", warnings=False))`, catching post-construction in-place mutations without emitting serializer warnings containing truncated mutated values.
- **Atomic failure:** Validation runs completely before inserting into internal `_agents` / `_plans` dictionaries; failed registrations never partially mutate state.
- **Defensive copies:** `get()`, `list_agents()`, `list_plans()`, and `RuleRouter.route()` always return freshly validated copies. Mutating returned objects or original input objects cannot corrupt the catalogue.
- **No global state:** `build_mvp_catalog()` creates fresh, isolated instances on every call.

---

## 11. Example Usage & Test Commands

```python
from backend.core.registry import build_mvp_catalog
from backend.router import RuleRouter
from backend.schemas.enums import ServiceType

catalog = build_mvp_catalog()
router = RuleRouter(catalog.plan_registry)
plan = router.route(ServiceType.BRAINSTORM, "Perform a feasibility study for a campus app.")
```

Run tests from the repository root:

```bash
python -m pytest -v
```

---

## 12. Known Limitations & Future LearnedRouter Compatibility

- **Brainstorm-only MVP:** `research` and `document_analyzer` explicitly raise `ServiceUnavailableError`.
- **LearnedRouter compatibility:** A future `LearnedRouter` can implement the `Router` protocol (`route(service, user_input) -> ExecutionPlan`), consume the same `PlanRegistry`, and return the same `ExecutionPlan` contract.

### Baseline Keyword Routing Limitations (Input for Task 11 Benchmark Design)

`RuleRouter` is intentionally a simple deterministic keyword baseline and does **not** perform semantic NLU. The following concrete failure modes are preserved intentionally under the current priority (`ADVANCED_EXPLICIT > STANDARD_EXPLICIT > SIMPLE_EXPLICIT > DEFAULT_STANDARD`) to serve as baseline comparison cases for **Task 11 (Benchmark & Learned Router Evaluation)**:

| Failure Category | Example Prompt | Actual Selected Plan | Expected Semantic Intent | Reason |
| :--- | :--- | :--- | :--- | :--- |
| **Negation** | *"Give me ideas quickly without an in-depth analysis."* | `brainstorm.advanced.v1` (`ADVANCED_EXPLICIT`) | `brainstorm.simple.v1` | Matches substring `"in-depth analysis"` despite `"without"`. |
| **Negation (FR)** | *"Ne fais pas d'étude de faisabilité, donne juste quelques idées."* | `brainstorm.advanced.v1` (`ADVANCED_EXPLICIT`) | `brainstorm.simple.v1` | Matches `"etude de faisabilite"` despite `"ne fais pas"`. |
| **Conflicting keywords (Speed vs Depth)** | *"Donne-moi rapidement une analyse approfondie."* | `brainstorm.advanced.v1` (`ADVANCED_EXPLICIT`) | Ambiguous / trade-off | Priority strictly favors `ADVANCED_EXPLICIT` over `SIMPLE_EXPLICIT` (`rapidement`). |
| **Conflicting keywords (Speed vs Critique)** | *"Provide a quick critique with pros and cons."* | `brainstorm.standard.v1` (`STANDARD_EXPLICIT`) | `brainstorm.simple.v1` or `standard` | `STANDARD_EXPLICIT` (`critique`, `pros and cons`) overrides `SIMPLE_EXPLICIT`. |
| **Unsupported language (ES / AR / DE)** | *"Dame algunas ideas rápidas para una app."* / *"أعطني تحليلاً معمقاً"* | `brainstorm.standard.v1` (`DEFAULT_STANDARD`) | `brainstorm.simple.v1` / `advanced` | Rules only cover the predefined FR/EN phrases; other languages fall back to `DEFAULT_STANDARD`. |
| **Incidental / topic keyword** | *"Brainstorm names for a risk analysis startup, quickly."* | `brainstorm.advanced.v1` (`ADVANCED_EXPLICIT`) | `brainstorm.simple.v1` | Topic phrase `"risk analysis"` triggers `ADVANCED_EXPLICIT` instead of `SIMPLE_EXPLICIT` (`quickly`). |

---

## 13. Provisional Architectural Decisions Requiring Team Approval

1. **D1 — Explicit service selection:** `RuleRouter.route(service, user_input)` requires an explicit `service` (no automatic intent classification in Task 03).
2. **D2 — Pure deterministic router:** No randomness, time, network, LLM, or dict-order tie-breaking.
3. **D3 — Finite approved catalogue:** Router only selects pre-registered plans.
4. **D4 — Registry stores definitions:** `AgentRegistry` holds `AgentDefinition` metadata, not live `BaseAgent` instances.
5. **D5 — Defensive copy isolation:** Revalidated copies on registration and retrieval.
6. **D6 — Brainstorm-first MVP:** Only `brainstorm` is routable; `research` and `document_analyzer` raise `ServiceUnavailableError`.
7. **D7 — No execution state ownership:** Router does not touch `RunState` or emit `TraceEvent`s.
8. **Provisional connectivity policy:** `PlanRegistry` rejects disconnected auxiliary steps not reachable from `final_step_id` (enforced at catalogue boundary without altering `ExecutionPlan`).

---

## 14. Handoff for Mouad — Task 04 (Orchestrator)

### Imports & Construction

```python
from backend.core.registry import AgentRegistry, PlanRegistry, build_mvp_catalog
from backend.router import RuleRouter, RouterError
from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan

catalog = build_mvp_catalog()
router = RuleRouter(catalog.plan_registry)
plan: ExecutionPlan = router.route(ServiceType.BRAINSTORM, user_input)
```

### Integration Contract & Dependency Semantics

- `depends_on` contains **step IDs** (`ExecutionStep.step_id`), **not** `agent_id`s.
- The Router does **not** mutate `RunState` or emit `PlanSelectedEvent` / execution events; the Orchestrator or API service layer owns event emission and `sequence_number` assignment.
- `AgentRegistry` stores `AgentDefinition` metadata only, **not** `BaseAgent` instances. Resolving `step.agent_id` to a concrete `BaseAgent` instance belongs to the Task 04/Task 05 runtime factory boundary.
- The final output of a run corresponds to the step identified by `plan.final_step_id`.
- All MVP catalogue plans guarantee every step contributes directly or transitively to `final_step_id` (no disconnected auxiliary steps).
- The Orchestrator owns dependency scheduling, parallel execution (e.g., `critique` and `feasibility` in `brainstorm.advanced.v1`), timeouts, retries, and failure handling.

#### Explicit Distinction for Task 04 Scheduling & Context Assembly

1. **Direct step dependencies (`step.depends_on`):** The immediate predecessor `step_id`s that must finish before `step` becomes ready to schedule (e.g., in `brainstorm.standard.v1`, `synthesize.depends_on == ["critique"]`).
2. **Transitive ancestor dependencies:** The full upstream closure of `depends_on` predecessors for a step (e.g., in `brainstorm.standard.v1`, `synthesize` depends directly on `critique` and transitively on `generate`; in `brainstorm.advanced.v1`, `synthesize` depends directly on `critique` and `feasibility`, and transitively on `generate`).
3. **Step scheduling order:** Computed dynamically by the Orchestrator as a valid topological traversal of the DAG defined by `depends_on` (independent steps whose dependencies are satisfied may run concurrently). The Python list order of `plan.steps` is **not** guaranteed to be execution order.
4. **Previous agent outputs (`AgentContext.previous_outputs`):** The dictionary of prior step outputs supplied to an agent step when invoked by the Orchestrator.

> **Provisional Integration Decision (Requires Mouad's Approval):**  
> When constructing `AgentContext` for a step, `AgentContext.previous_outputs` should contain the successful outputs of **all transitive ancestor dependencies** of that step, keyed by `step_id` (for example, in `brainstorm.standard.v1`, `synthesize` receives `{"generate": <output>, "critique": <output>}` so it can consolidate both the initial ideas and the critique without requiring `critique` to re-emit `generate`'s payload). If Mouad prefers direct-predecessors-only propagation, Task 04 and Task 05 must align before agent prompt assembly is finalized.

### Serialization Example

```python
plan_json = plan.model_dump_json()
restored_plan = ExecutionPlan.model_validate_json(plan_json)
```

---

## 15. Handoff for Yassine — Task 05 (Brainstorm Agents)

Subject to team approval of the provisional catalogue IDs, Task 05 is expected to implement concrete `BaseAgent` subclasses matching these `AgentDefinition` IDs and roles:

- `brainstorm.generator` — Idea Generator (`required_tools=["llm"]`)
- `brainstorm.critic` — Critic (`required_tools=["llm"]`)
- `brainstorm.feasibility` — Feasibility Analyst (`required_tools=["llm"]`)
- `brainstorm.synthesizer` — Synthesizer (`required_tools=["llm"]`)
