# Task 04 — Orchestration and typed messaging

The runtime executes a validated [Task 03 plan](routing-and-registry.md) using the [Task 02 contracts](core-contracts.md). Each invocation owns its scheduler, working memory, mailboxes and event stream. Agent implementations are shared and must keep request data in the supplied context.

## Run a local example

From the repository root, install the backend requirements and use Python 3.11+. The example imports test doubles and needs no credentials.

```python
import asyncio

from backend.core.message_bus import EventStream
from backend.core.orchestrator import AgentResolver, Orchestrator
from backend.core.registry import build_mvp_catalog
from backend.router import RuleRouter
from backend.schemas.run import RunState
from tests.integration.mock_agents import (
    MockCritic, MockFeasibility, MockGenerator, MockSynthesizer,
)

catalog = build_mvp_catalog()
resolver = AgentResolver(catalog.agent_registry)
for cls in (MockGenerator, MockCritic, MockFeasibility, MockSynthesizer):
    resolver.register(cls(catalog.agent_registry))

state = RunState(service="brainstorm", user_input="Quick ideas for recycling")
plan = RuleRouter(catalog.plan_registry).route(state.service, state.user_input)
stream = EventStream(state.run_id)
result = asyncio.run(Orchestrator(resolver).execute(state, plan, stream=stream))
print(result.final_result)
print([event.event_type.value for event in stream.history()])
```

The Simple plan emits nine events, including one message from Generator to Synthesizer. The returned snapshot contains the final output. The supplied pending state stays unchanged.

## Execution order

```mermaid
flowchart LR
    generate --> critique
    generate --> feasibility
    critique --> synthesize
    feasibility --> synthesize
```

In the Advanced plan, both middle steps can run concurrently. Each successful step unlocks its successors as soon as their dependencies are complete. The scheduler tracks step IDs, so the same agent can handle several steps. All declared steps must complete. The output comes from the designated final step.

## Communication and isolation

- Before a step begins, the orchestrator sends one task.result message per direct dependency. The payload contains the source step_id and output. The receiving context also includes successful indirect ancestors keyed by step ID. Parallel siblings cannot see each other's outputs.
- Each run uses FIFO inboxes addressed by agent ID. A message with no recipient goes to all configured addresses. Each accepted send produces one message.sent event. Closed, drained inboxes raise EOFError.
- EventStream.publish assigns sequence numbers starting at 1. history() returns independent snapshots. subscribe() replays the current history and follows new events until completion, failure or cancellation. Use one event loop and a fresh stream per run.
- History lives in memory. Treat prompts and outputs as sensitive. Durable storage and WebSocket delivery belong to later work.

## Failures and retries

Pass an ExecutionPolicy to Orchestrator using the policy keyword. Defaults are 30 seconds per attempt, two additional attempts and a fixed 0.1 second delay. Set max_retries to zero for operations that cannot safely be repeated. Timeouts and explicitly retryable agent errors qualify for retries. Agents must yield to asyncio and respect cancellation.

Each attempt emits agent.started followed by agent.completed or agent.failed for a normal return or failure. A retry uses a fresh context without repeating message delivery. Only successful results enter memory. Terminal failure cancels outstanding work, preserves completed steps and returns a failed snapshot. External cancellation closes the stream with run.cancelled and propagates CancelledError. Invalid input plans or mismatched streams can raise before execution starts.

## Integration checklist

- Task 05 should register concrete BaseAgent instances with definitions matching the catalogue. Return an AgentResult with the assigned agent and step IDs.
- Task 06 can pass a fresh EventStream to execute and subscribe concurrently. Use the returned RunState for the terminal result and enforce data access controls before exposing traces.
- Run `python -m pytest -q tests/integration` for offline scenarios and `python -m pytest -q` for the full suite.
