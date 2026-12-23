"""Integration tests for BrainstormService with MockLLMAdapter and Orchestrator."""

import asyncio
from uuid import uuid4

import pytest

from backend.adapters import LLMAdapterError, MockLLMAdapter
from backend.core.message_bus import EventStream
from backend.core.orchestrator import ExecutionPolicy
from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_CRITIC_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
)
from backend.schemas.enums import ErrorCode, EventType, RunStatus
from backend.schemas.events import AgentCompletedEvent, MessageSentEvent
from backend.services.brainstorm import BrainstormService
from tests.fixtures.brainstorm_fixtures import (
    REPRESENTATIVE_BRAINSTORM_PROMPTS,
    build_carpooling_mock_adapter,
)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


def test_external_stream_preserves_run_id_and_rejects_reuse():
    async def exercise():
        service = BrainstormService(llm=MockLLMAdapter())
        alpha, beta = EventStream(uuid4()), EventStream(uuid4())
        results = await asyncio.gather(
            service.run("Topic ALPHA", stream=alpha),
            service.run("Topic BETA", stream=beta),
        )
        for result, stream in zip(results, (alpha, beta), strict=True):
            assert result.run_state.run_id == stream.run_id
            assert result.run_state.status == RunStatus.COMPLETED
            assert tuple(result.trace) == stream.history()
            assert {event.run_id for event in result.trace} == {stream.run_id}
        with pytest.raises(ValueError, match="Expected an empty event stream"):
            await service.run("Reuse", stream=alpha)

    _run(exercise())


@pytest.mark.parametrize("case", REPRESENTATIVE_BRAINSTORM_PROMPTS, ids=lambda c: c.name)
def test_representative_prompts_yield_structured_synthesis_and_trace(case):
    service = BrainstormService(llm=MockLLMAdapter())
    result = _run(service.run(case.prompt))

    assert result.run_state.status == RunStatus.COMPLETED
    assert result.run_state.plan_id == case.expected_plan_id
    assert result.synthesis is not None
    assert len(result.synthesis.recommended_ideas) >= 1
    assert result.trace
    assert result.trace[0].event_type == EventType.RUN_CREATED
    assert result.trace[-1].event_type == EventType.RUN_COMPLETED
    assert [e.sequence_number for e in result.trace] == list(range(1, len(result.trace) + 1))

    completed_events = [e for e in result.trace if isinstance(e, AgentCompletedEvent)]
    assert len(completed_events) == len(result.run_state.completed_steps)
    for event in completed_events:
        assert event.payload.metrics is not None
        assert event.payload.metrics.model_name == "mock-llm-v1"
        assert event.payload.metrics.total_tokens is not None


def test_carpooling_advanced_plan_executes_parallel_branches_and_records_messages():
    service = BrainstormService(llm=build_carpooling_mock_adapter())
    prompt = (
        "Propose 5 monetization ideas for a campus carpooling app "
        "with a feasibility study."
    )
    result = _run(service.run(prompt))

    assert result.run_state.status == RunStatus.COMPLETED
    assert result.run_state.plan_id == BRAINSTORM_ADVANCED_PLAN_ID
    assert result.synthesis is not None
    assert result.synthesis.recommended_ideas[0].title == "University Parking Pass Bundle"
    assert result.synthesis.recommended_ideas[0].priority_rank == 1

    messages = [e for e in result.trace if isinstance(e, MessageSentEvent)]
    edges = {(m.payload.payload["step_id"], m.payload.recipient) for m in messages}
    assert edges == {
        ("generate", "brainstorm.critic"),
        ("generate", "brainstorm.feasibility"),
        ("critique", "brainstorm.synthesizer"),
        ("feasibility", "brainstorm.synthesizer"),
    }


def test_explicit_plan_id_overrides_router_and_concurrent_runs_stay_isolated():
    service = BrainstormService(llm=MockLLMAdapter())

    async def exercise():
        return await asyncio.gather(
            service.run("Topic ALPHA", plan_id=BRAINSTORM_SIMPLE_PLAN_ID),
            service.run("Topic BETA", plan_id=BRAINSTORM_ADVANCED_PLAN_ID),
        )

    alpha, beta = _run(exercise())
    assert alpha.run_state.run_id != beta.run_state.run_id
    assert alpha.run_state.plan_id == BRAINSTORM_SIMPLE_PLAN_ID
    assert beta.run_state.plan_id == BRAINSTORM_ADVANCED_PLAN_ID
    assert "Topic ALPHA" in alpha.synthesis.summary
    assert "Topic BETA" in beta.synthesis.summary
    assert "BETA" not in repr(alpha.trace)
    assert "ALPHA" not in repr(beta.trace)


def test_retryable_llm_error_retries_and_recovers():
    attempts = 0

    def flaky_critic(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise LLMAdapterError(
                "Temporary rate limit.",
                error_code=ErrorCode.RATE_LIMIT_ERROR,
                retryable=True,
            )
        return {
            "critiques": [
                {
                    "idea_id": "idea-1",
                    "strengths": ["Clear scope"],
                    "weaknesses": [],
                    "risks": ["Adoption risk"],
                    "contradictions": [],
                    "severity": "low",
                }
            ],
            "overall_concerns": [],
        }

    adapter = MockLLMAdapter(responses={BRAINSTORM_CRITIC_ID: flaky_critic})
    policy = ExecutionPolicy(timeout_seconds=5.0, max_retries=1, retry_delay_seconds=0.01)
    service = BrainstormService(llm=adapter, policy=policy)
    result = _run(service.run("Critique this campus idea"))

    assert attempts == 2
    assert result.run_state.status == RunStatus.COMPLETED
    assert result.synthesis is not None
    failed_events = [e for e in result.trace if e.event_type == EventType.AGENT_FAILED]
    assert len(failed_events) == 1
