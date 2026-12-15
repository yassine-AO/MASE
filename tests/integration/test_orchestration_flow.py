"""Exercise routing through final synthesis, including real async interleavings."""

import asyncio

import pytest

from backend.core.message_bus import EventStream
from backend.core.orchestrator import AgentResolver, ExecutionPolicy, Orchestrator
from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
    build_mvp_catalog,
)
from backend.router import RuleRouter
from backend.schemas.enums import ErrorCode, EventType, MessageType, RunStatus, ServiceType
from backend.schemas.events import AgentFailedEvent, MessageSentEvent, TraceEventAdapter
from backend.schemas.run import RunState

from .mock_agents import MockCritic, MockFeasibility, MockGenerator, MockSynthesizer


def runtime(*, critic=MockCritic, feasibility=MockFeasibility, policy=None):
    catalog = build_mvp_catalog()
    resolver = AgentResolver(catalog.agent_registry)
    for implementation in (MockGenerator, critic, feasibility, MockSynthesizer):
        resolver.register(implementation(catalog.agent_registry))
    return RuleRouter(catalog.plan_registry), Orchestrator(resolver, policy=policy)


async def execute(router, engine, prompt):
    state = RunState(service=ServiceType.BRAINSTORM, user_input=prompt)
    plan = router.route(state.service, prompt)
    stream = EventStream(state.run_id)
    result = await engine.execute(state, plan, stream=stream)
    history = stream.history()
    assert all(event.run_id == state.run_id for event in history)
    assert [e.sequence_number for e in history] == list(range(1, len(history) + 1))
    assert history[1].payload.plan_id == plan.plan_id == result.plan_id
    return result, history


def run(coro):
    # Bound deadlocks separately from the execution policy under test.
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


@pytest.mark.parametrize("prompt, plan_id, edges", [
    ("Quelques idées de recyclage", BRAINSTORM_SIMPLE_PLAN_ID, {
        ("generate", "brainstorm.synthesizer"),
    }),
    ("Critique du recyclage", BRAINSTORM_STANDARD_PLAN_ID, {
        ("generate", "brainstorm.critic"), ("critique", "brainstorm.synthesizer"),
    }),
    ("Étude de faisabilité du recyclage", BRAINSTORM_ADVANCED_PLAN_ID, {
        ("generate", "brainstorm.critic"), ("generate", "brainstorm.feasibility"),
        ("critique", "brainstorm.synthesizer"), ("feasibility", "brainstorm.synthesizer"),
    }),
])
def test_routed_synthesis_and_replayable_messages(prompt, plan_id, edges):
    result, history = run(execute(*runtime(), prompt))
    assert result.status == RunStatus.COMPLETED
    assert result.plan_id == plan_id
    idea = f"Campus pilot for {prompt}"
    expected = idea
    if plan_id != BRAINSTORM_SIMPLE_PLAN_ID:
        expected += f" | Low participation in {idea}"
    if plan_id == BRAINSTORM_ADVANCED_PLAN_ID:
        expected += f" | Test {idea} with ten volunteers"
    assert result.final_result == {"summary": expected}
    replay = [TraceEventAdapter.validate_json(e.model_dump_json()) for e in history]
    assert replay[-1].event_type == EventType.RUN_COMPLETED
    assert replay[-1].payload.final_result == result.final_result
    messages = [e.payload for e in replay if isinstance(e, MessageSentEvent)]
    assert len(messages) == len({m.message_id for m in messages}) == len(edges)
    assert {(m.payload["step_id"], m.recipient) for m in messages} == edges
    for message in messages:
        assert message.message_type == MessageType.TASK_RESULT
        assert message.payload["output"] == result.intermediate_outputs[message.payload["step_id"]]


def test_parallel_agents_share_only_the_generator_output():
    rendezvous = asyncio.Barrier(2)

    class Critic(MockCritic):
        async def execute(self, context):
            result = await super().execute(context)
            context.previous_outputs["generate"]["idea"] = "private edit"
            await rendezvous.wait()
            return result

    class Analyst(MockFeasibility):
        async def execute(self, context):
            await rendezvous.wait()
            return await super().execute(context)

    result, history = run(execute(*runtime(critic=Critic, feasibility=Analyst), "Risk analysis"))
    assert result.status == RunStatus.COMPLETED
    assert "private edit" not in repr(history)
    assert "Test Campus pilot for Risk analysis" in result.final_result["summary"]
    lifecycle = [(e.event_type, e.payload.step_id) for e in history
                 if e.event_type in (EventType.AGENT_STARTED, EventType.AGENT_COMPLETED)]
    assert {step for kind, step in lifecycle[2:4] if kind == EventType.AGENT_STARTED} == {
        "critique", "feasibility"
    }
    assert lifecycle[-2] == (EventType.AGENT_STARTED, "synthesize")


def test_failure_in_one_run_does_not_cancel_or_contaminate_another():
    rendezvous = asyncio.Barrier(2)

    class Critic(MockCritic):
        async def execute(self, context):
            await rendezvous.wait()
            if context.user_input == "Critique ALPHA":
                raise RuntimeError("private provider response")
            return await super().execute(context)

    async def exercise():
        router, engine = runtime(critic=Critic)
        return await asyncio.gather(
            execute(router, engine, "Critique ALPHA"),
            execute(router, engine, "Critique BETA"),
        )

    (failed, first), (completed, second) = run(exercise())
    assert failed.run_id != completed.run_id
    assert failed.status == RunStatus.FAILED
    assert failed.completed_steps == ["generate"]
    assert failed.errors[0].error_code == ErrorCode.AGENT_EXECUTION_FAILED
    assert first[-1].event_type == EventType.RUN_FAILED
    assert "private provider response" not in repr(first)
    assert "BETA" not in repr(first)
    assert "ALPHA" not in repr(second)
    assert completed.status == RunStatus.COMPLETED
    assert "Critique BETA" in completed.final_result["summary"]


@pytest.mark.parametrize("recover", [True, False])
def test_timeout_retries_do_not_duplicate_messages_or_release_synthesis_early(recover):
    cleaned = []

    class Critic(MockCritic):
        async def execute(self, context):
            if recover and cleaned:
                return await super().execute(context)
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.append(context.step_id)

    policy = ExecutionPolicy(timeout_seconds=0.05, max_retries=1, retry_delay_seconds=0)
    result, history = run(execute(*runtime(critic=Critic, policy=policy), "Critique du projet"))
    failures = [e.payload.error for e in history if isinstance(e, AgentFailedEvent)]
    assert len(failures) == len(cleaned) == (1 if recover else 2)
    assert all(error.error_code == ErrorCode.TIMEOUT_ERROR for error in failures)
    recipients = [e.payload.recipient for e in history if isinstance(e, MessageSentEvent)]
    if recover:
        assert result.status == RunStatus.COMPLETED
        assert recipients == ["brainstorm.critic", "brainstorm.synthesizer"]
        assert "Low participation" in result.final_result["summary"]
    else:
        assert result.status == RunStatus.FAILED
        assert result.final_result is None
        assert recipients == ["brainstorm.critic"]
        assert result.completed_steps == ["generate"]
