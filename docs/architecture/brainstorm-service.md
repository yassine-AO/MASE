# Task 05 — Brainstorm Service & Unified LLM Adapter

The Brainstorm service provides production `BaseAgent` implementations for the four catalogued Brainstorm roles (`brainstorm.generator`, `brainstorm.critic`, `brainstorm.feasibility`, `brainstorm.synthesizer`) backed by a unified async LLM adapter in `backend/adapters/llm.py`.

## Hybrid routing

FastAPI enables `BrainstormService(hybrid=True)` by default. Standalone benchmark callers keep the original deterministic catalogue unless they opt in. Explicit `plan_id` overrides bypass selection for controlled experiments.

| Request | Decision |
| --- | --- |
| Quick ideas for a project | A clear rule selects one direct agent |
| Compare two approaches with pros and cons | Standard work goes to one direct agent |
| Design a school garden with a feasibility study | Four agents generate ideas, critique them, assess feasibility and synthesize the result |
| Two names without a feasibility study | Negation triggers classification before plan selection |

The classifier handles missing or conflicting signals, negation and potential topic keywords in naming tasks. It returns only a validated level. The application maps that level to `brainstorm.direct.v1` or `brainstorm.advanced.v1`. In mock mode the default classifier always returns standard.

The classifier can consume one extra call, with a 512-token completion cap and an eight-second timeout bounded by the execution policy. The run tracker includes this call in total use and wall time, outside the answering agents' individual metrics. With only one call available the router skips classification. A plan that cannot fit the call limit falls back to direct execution. A failed classification also selects direct execution, subject to all remaining limits. Unknown usage under a strict token or dollar budget can still prevent the answer call.

The optional `plan.selected.payload.routing` object stores strategy, signal, level, source and fallback reason. Replay reads these codes from the event log. Older events remain readable. No database migration or new provider key is required.

## Run a local offline example

From the repository root, no external API keys are required when using `MockLLMAdapter`:

```python
import asyncio

from backend.adapters import MockLLMAdapter
from backend.services.brainstorm import BrainstormService

service = BrainstormService(llm=MockLLMAdapter())
result = asyncio.run(
    service.run(
        "Propose 5 monetization ideas for a campus carpooling app with a feasibility study."
    )
)
print(result.run_state.plan_id)
print(result.synthesis.model_dump_json(indent=2))
print([event.event_type.value for event in result.trace])
```

## Architecture

```mermaid
flowchart LR
    Prompt["User Prompt"] --> Router["RuleRouter"]
    Router --> Plan["ExecutionPlan"]
    Plan --> Orchestrator["Orchestrator"]
    Orchestrator --> Agents["Brainstorm Agents"]
    Agents --> Adapter["BaseLLMAdapter"]
    Adapter --> Mock["MockLLMAdapter"]
    Adapter --> OpenAI["OpenAICompatibleLLMAdapter"]
```

- **Unified LLM Adapter (`backend/adapters/llm.py`):** Defines `BaseLLMAdapter`, `LLMRequest`, `LLMResponse`, `LLMUsage`, `MockLLMAdapter`, `OpenAICompatibleLLMAdapter`, and `create_llm_adapter()`. Provider errors are sanitized and mapped to `ErrorCode` (`RATE_LIMIT_ERROR`, `TIMEOUT_ERROR`, `LLM_PROVIDER_ERROR`) with explicit `retryable` flags.
- **Structured Contracts (`backend/services/brainstorm/schemas.py`):** Validates `GeneratorOutput`, `CriticOutput`, `FeasibilityOutput`, `SynthesisOutput`, and `BrainstormRunResult` using Pydantic V2.
- **Concrete Agents (`backend/services/brainstorm/agents.py`):** Stateless `BaseAgent` implementations (`IdeaGeneratorAgent`, `CriticAgent`, `FeasibilityAnalystAgent`, `SynthesizerAgent`) matching `backend/core/registry/catalog.py` definitions and reporting `ExecutionMetrics`.
- **Service Facade (`backend/services/brainstorm/service.py`):** `BrainstormService` wires `build_mvp_catalog()`, `RuleRouter`, `AgentResolver`, and `Orchestrator`, returning `BrainstormRunResult` with the final `SynthesisOutput` and recorded `TraceEvent` history.

## Integration checklist

- **Task 06 (FastAPI & PostgreSQL):** Call `register_brainstorm_agents(resolver, registry, llm)` or reuse `BrainstormService` and pass a fresh `EventStream` to stream live events over WebSocket and persist traces.
- **Task 11 (Benchmarks & Evaluation):** Use `BrainstormService.run(prompt, plan_id=...)` to compare `brainstorm.simple.v1`, `brainstorm.standard.v1`, and `brainstorm.advanced.v1` under identical prompts and `ExecutionMetrics`.
- Run `python -m pytest -v` from the repository root to verify all unit and integration tests.
