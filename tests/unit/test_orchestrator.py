"""Execution through the real router, resolver, bus, scheduler and memory."""

import asyncio

import pytest

from backend.agents import BaseAgent
from backend.core.message_bus import EventStream
from backend.core.orchestrator import AgentResolver, Orchestrator
from backend.core.registry import build_mvp_catalog
from backend.router import RuleRouter
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, MessageType, RunStatus
from backend.schemas.events import MessageSentEvent
from backend.schemas.run import RunState


class StubAgent(BaseAgent):
    def __init__(self, definition, action):
        self._definition = definition
        self.action = action

    @property
    def definition(self) -> AgentDefinition:
        return self._definition

    async def execute(self, context: AgentContext) -> AgentResult:
        output = await self.action(context)
        return AgentResult(
            agent_id=self.agent_id,
            step_id=context.step_id,
            status=AgentExecutionStatus.SUCCESS,
            output=output,
        )


def setup_run(prompt, action, *, missing=None):
    catalog = build_mvp_catalog()
    plan = RuleRouter(catalog.plan_registry).route("brainstorm", prompt)
    resolver = AgentResolver(catalog.agent_registry)
    for step in plan.steps:
        if step.step_id != missing:
            resolver.register(StubAgent(catalog.agent_registry.get(step.agent_id), action))
    initial = RunState(service=plan.service, user_input=prompt)
    return Orchestrator(resolver), initial, plan, EventStream(initial.run_id)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


def test_simple_plan_delivers_generated_ideas_and_returns_synthesis():
    async def action(context):
        if context.step_id == "generate":
            return {"ideas": ["solar", "wind"]}
        ideas = context.previous_outputs["generate"]["ideas"]
        return {"summary": " + ".join(ideas)}

    engine, initial, plan, stream = setup_run("Quelques idées", action)
    result = run(engine.execute(initial, plan, stream=stream))
    assert initial.status == RunStatus.PENDING
    assert result.status == RunStatus.COMPLETED
    assert result.final_result == {"summary": "solar + wind"}
    assert result.completed_steps == ["generate", "synthesize"]
    history = stream.history()
    assert [event.event_type.value for event in history] == [
        "run.created", "plan.selected", "run.started", "agent.started",
        "agent.completed", "message.sent", "agent.started", "agent.completed",
        "run.completed",
    ]
    assert [event.sequence_number for event in history] == list(range(1, 10))
    assert {event.run_id for event in history} == {initial.run_id}
    message = history[5].payload
    assert message.sender == "brainstorm.generator"
    assert message.recipient == "brainstorm.synthesizer"
    assert message.message_type == MessageType.TASK_RESULT
    assert message.payload == {"step_id": "generate", "output": {"ideas": ["solar", "wind"]}}
    assert history[-1].payload.final_result == result.final_result


def test_advanced_branches_overlap_and_join_with_transitive_inputs():
    barrier = asyncio.Barrier(2)
    seen = {}

    async def action(context):
        seen[context.step_id] = set(context.previous_outputs)
        if context.step_id in {"critique", "feasibility"}:
            await barrier.wait()
        return {"step": context.step_id}

    engine, initial, plan, stream = setup_run("Étude de faisabilité", action)
    plan.steps.reverse()
    result = run(engine.execute(initial, plan, stream=stream))
    assert result.final_result == {"step": "synthesize"}
    assert seen == {
        "generate": set(),
        "critique": {"generate"},
        "feasibility": {"generate"},
        "synthesize": {"generate", "critique", "feasibility"},
    }
    assert sum(isinstance(e, MessageSentEvent) for e in stream.history()) == 4


def test_missing_implementation_fails_without_starting_dependent():
    engine, initial, plan, stream = setup_run("Quick ideas", None, missing="generate")
    result = run(engine.execute(initial, plan, stream=stream))
    assert result.status == RunStatus.FAILED
    assert result.errors[0].error_code == ErrorCode.AGENT_NOT_FOUND
    assert result.completed_steps == []
    assert [e.event_type.value for e in stream.history()][-2:] == ["agent.failed", "run.failed"]


def test_agent_exception_is_sanitized_and_sibling_is_cleaned_up():
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def action(context):
        if context.step_id == "feasibility":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
        if context.step_id == "critique":
            await started.wait()
            raise RuntimeError("private-input")
        return {}

    engine, initial, plan, stream = setup_run("Risk analysis", action)
    result = run(engine.execute(initial, plan, stream=stream))
    assert cleaned.is_set()
    assert result.status == RunStatus.FAILED
    assert result.completed_steps == ["generate"]
    assert result.errors[0].step_id == "critique"
    assert "private-input" not in repr(stream.history())


def test_external_cancellation_propagates_and_closes_stream():
    async def exercise():
        started = asyncio.Event()

        async def action(context):
            started.set()
            await asyncio.Event().wait()

        engine, initial, plan, stream = setup_run("Quick ideas", action)
        task = asyncio.create_task(engine.execute(initial, plan, stream=stream))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.history()[-1].event_type.value == "run.cancelled"

    run(exercise())


def test_reject_foreign_stream_before_execution():
    engine, initial, plan, stream = setup_run("Quick ideas", None)
    other = RunState(service=plan.service, user_input="other")
    with pytest.raises(ValueError, match="stream"):
        run(engine.execute(other, plan, stream=stream))
    assert stream.history() == ()


def test_same_engine_runs_two_standard_plans_in_isolation():
    async def exercise():
        barrier = asyncio.Barrier(2)

        async def action(context):
            if context.step_id == "generate":
                await barrier.wait()
                return {"idea": context.user_input}
            if context.step_id == "critique":
                return {"review": context.previous_outputs["generate"]["idea"]}
            return {"summary": context.previous_outputs}

        engine, first, plan, a = setup_run("Critique A", action)
        second = RunState(service=plan.service, user_input="Critique B")
        b = EventStream(second.run_id)
        results = await asyncio.gather(
            engine.execute(first, plan, stream=a),
            engine.execute(second, plan, stream=b),
        )
        for result, state, stream in zip(results, (first, second), (a, b)):
            assert result.final_result == {"summary": {
                "generate": {"idea": state.user_input},
                "critique": {"review": state.user_input},
            }}
            assert {event.run_id for event in stream.history()} == {state.run_id}

    run(exercise())
