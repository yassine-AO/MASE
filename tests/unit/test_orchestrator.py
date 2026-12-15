"""Execution through the real router, resolver, bus, scheduler and memory."""

import asyncio

import pytest

from backend.agents import BaseAgent
from backend.core.message_bus import EventStream
from backend.core.orchestrator import AgentResolver, ExecutionPolicy, Orchestrator
from backend.core.registry import build_mvp_catalog
from backend.router import RuleRouter
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, MessageType, RunStatus
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import AgentFailedEvent, MessageSentEvent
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
        if isinstance(output, AgentResult):
            return output
        return AgentResult(
            agent_id=self.agent_id,
            step_id=context.step_id,
            status=AgentExecutionStatus.SUCCESS,
            output=output,
        )


def setup_run(prompt, action, *, missing=None, policy=None):
    catalog = build_mvp_catalog()
    plan = RuleRouter(catalog.plan_registry).route("brainstorm", prompt)
    resolver = AgentResolver(catalog.agent_registry)
    for step in plan.steps:
        if step.step_id != missing:
            resolver.register(StubAgent(catalog.agent_registry.get(step.agent_id), action))
    initial = RunState(service=plan.service, user_input=prompt)
    return Orchestrator(resolver, policy=policy), initial, plan, EventStream(initial.run_id)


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


def failed_result(context, *, retryable):
    return AgentResult(
        agent_id="brainstorm.synthesizer",
        step_id=context.step_id,
        status=AgentExecutionStatus.FAILED,
        error=ErrorResponse(
            error_code=ErrorCode.RATE_LIMIT_ERROR,
            message="private-provider-data",
            retryable=retryable,
        ),
    )


def test_retry_uses_fresh_context_without_duplicate_messages():
    attempts = []

    async def action(context):
        if context.step_id == "generate":
            return {"ideas": ["wind"]}
        attempts.append(context.previous_outputs["generate"]["ideas"].copy())
        if len(attempts) == 1:
            context.previous_outputs["generate"]["ideas"].clear()
            return failed_result(context, retryable=True)
        return {"summary": attempts[-1]}

    policy = ExecutionPolicy(max_retries=1, retry_delay_seconds=0)
    engine, initial, plan, stream = setup_run("Quick ideas", action, policy=policy)
    result = run(engine.execute(initial, plan, stream=stream))
    assert attempts == [["wind"], ["wind"]]
    assert result.final_result == {"summary": ["wind"]}
    assert result.errors == []
    assert result.completed_steps == ["generate", "synthesize"]
    history = stream.history()
    assert sum(isinstance(e, MessageSentEvent) for e in history) == 1
    assert [e.event_type.value for e in history[-5:]] == [
        "agent.started", "agent.failed", "agent.started", "agent.completed", "run.completed"
    ]
    assert "private-provider-data" not in repr(history)


@pytest.mark.parametrize("retryable, retries, expected", [(False, 2, 1), (True, 0, 1), (True, 2, 3)])
def test_failure_budget_and_preserved_progress(retryable, retries, expected):
    async def action(context):
        if context.step_id == "generate":
            return {"idea": "solar"}
        return failed_result(context, retryable=retryable)

    policy = ExecutionPolicy(max_retries=retries, retry_delay_seconds=0)
    engine, initial, plan, stream = setup_run("Quick ideas", action, policy=policy)
    result = run(engine.execute(initial, plan, stream=stream))
    failures = [e.payload.error for e in stream.history() if isinstance(e, AgentFailedEvent)]
    assert [e.details["attempt"] for e in failures] == list(range(1, expected + 1))
    assert result.errors == [failures[-1]]
    assert result.errors[0].error_code == ErrorCode.RATE_LIMIT_ERROR
    assert result.status == RunStatus.FAILED
    assert result.intermediate_outputs == {"generate": {"idea": "solar"}}
    assert result.final_result is None
    assert stream.history()[-1].event_type.value == "run.failed"


@pytest.mark.parametrize("recover", [False, True])
def test_timeout_cleanup_precedes_next_attempt(recover):
    cleaned = []

    async def action(context):
        if context.step_id == "synthesize":
            return {"done": True}
        if recover and cleaned:
            return {"idea": "wind"}
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.append(context.step_id)

    policy = ExecutionPolicy(timeout_seconds=0.02, max_retries=1, retry_delay_seconds=0)
    engine, initial, plan, stream = setup_run("Quick ideas", action, policy=policy)
    result = run(engine.execute(initial, plan, stream=stream))
    failures = [e.payload.error for e in stream.history() if isinstance(e, AgentFailedEvent)]
    assert cleaned == ["generate"] * (1 if recover else 2)
    assert len(failures) == len(cleaned)
    assert all(e.error_code == ErrorCode.TIMEOUT_ERROR for e in failures)
    if recover:
        assert result.final_result == {"done": True}
    else:
        assert result.status == RunStatus.FAILED
        assert result.completed_steps == []
        assert result.errors == [failures[-1]]
        assert not any(isinstance(e, MessageSentEvent) for e in stream.history())


def test_cancel_during_retry_delay():
    async def exercise():
        async def action(context):
            if context.step_id == "generate":
                return {}
            return failed_result(context, retryable=True)

        policy = ExecutionPolicy(retry_delay_seconds=60)
        engine, state, plan, stream = setup_run("Quick ideas", action, policy=policy)
        task = asyncio.create_task(engine.execute(state, plan, stream=stream))
        async for event in stream.subscribe():
            if isinstance(event, AgentFailedEvent):
                task.cancel()
                break
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.history()[-1].event_type.value == "run.cancelled"
        assert sum(isinstance(e, AgentFailedEvent) for e in stream.history()) == 1

    run(exercise())


@pytest.mark.parametrize("options", [
    {"timeout_seconds": 0}, {"timeout_seconds": float("inf")},
    {"max_retries": -1}, {"max_retries": True}, {"retry_delay_seconds": -1},
    {"retry_delay_seconds": float("nan")}, {"unknown": 1},
])
def test_reject_invalid_execution_policy(options):
    with pytest.raises(ValueError):
        ExecutionPolicy(**options)


def test_late_result_after_suppressed_timeout_is_rejected():
    async def action(context):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return {"late": True}

    policy = ExecutionPolicy(timeout_seconds=0.02, max_retries=0)
    engine, state, plan, stream = setup_run("Quick ideas", action, policy=policy)
    result = run(engine.execute(state, plan, stream=stream))
    assert result.errors[0].error_code == ErrorCode.TIMEOUT_ERROR
    assert result.intermediate_outputs == {}


def test_misidentified_result_cannot_trigger_retry_or_commit():
    async def action(context):
        return failed_result(context, retryable=True).model_copy(update={"step_id": "wrong"})

    engine, state, plan, stream = setup_run("Quick ideas", action)
    result = run(engine.execute(state, plan, stream=stream))
    assert result.status == RunStatus.FAILED
    assert result.errors[0].error_code == ErrorCode.AGENT_EXECUTION_FAILED
    assert not result.errors[0].retryable
    assert result.completed_steps == []
    assert sum(isinstance(e, AgentFailedEvent) for e in stream.history()) == 1
