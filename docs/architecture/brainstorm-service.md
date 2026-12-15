# Task 05 — Brainstorm Service & Unified LLM Adapter

The Brainstorm service provides production `BaseAgent` implementations for the four catalogued Brainstorm roles (`brainstorm.generator`, `brainstorm.critic`, `brainstorm.feasibility`, `brainstorm.synthesizer`) backed by a unified async LLM adapter in `backend/adapters/llm.py`.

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
