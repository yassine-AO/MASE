"""Unit tests for the four concrete Brainstorm agents and AgentResolver compatibility."""

import asyncio
from uuid import uuid4

from backend.adapters import LLMAdapterError, MockLLMAdapter
from backend.core.orchestrator import AgentResolver
from backend.core.registry import (
    BRAINSTORM_CRITIC_ID,
    BRAINSTORM_FEASIBILITY_ID,
    BRAINSTORM_GENERATOR_ID,
    BRAINSTORM_SYNTHESIZER_ID,
    build_mvp_catalog,
)
from backend.schemas.agent import AgentContext
from backend.schemas.enums import AgentExecutionStatus, ErrorCode
from backend.services.brainstorm import (
    CriticAgent,
    CriticOutput,
    FeasibilityAnalystAgent,
    FeasibilityOutput,
    GeneratorOutput,
    IdeaGeneratorAgent,
    SynthesisOutput,
    SynthesizerAgent,
)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


def test_brainstorm_agents_match_catalog_and_register_with_resolver():
    catalog = build_mvp_catalog()
    resolver = AgentResolver(catalog.agent_registry)
    llm = MockLLMAdapter()

    for cls in (
        IdeaGeneratorAgent,
        CriticAgent,
        FeasibilityAnalystAgent,
        SynthesizerAgent,
    ):
        agent = cls(catalog.agent_registry, llm)
        resolver.register(agent)
        assert resolver.resolve(agent.agent_id) is agent


def test_generator_critic_feasibility_and_synthesizer_outputs_and_metrics():
    catalog = build_mvp_catalog()
    llm = MockLLMAdapter()
    run_id = uuid4()

    gen_agent = IdeaGeneratorAgent(catalog.agent_registry, llm)
    gen_res = _run(
        gen_agent.execute(
            AgentContext(run_id=run_id, step_id="generate", user_input="Campus recycling")
        )
    )
    assert gen_res.status == AgentExecutionStatus.SUCCESS
    assert gen_res.metrics is not None
    assert gen_res.metrics.model_name == "mock-llm-v1"
    assert gen_res.metrics.total_tokens is not None
    GeneratorOutput.model_validate(gen_res.output)

    critic_agent = CriticAgent(catalog.agent_registry, llm)
    critic_res = _run(
        critic_agent.execute(
            AgentContext(
                run_id=run_id,
                step_id="critique",
                user_input="Campus recycling",
                previous_outputs={"generate": gen_res.output},
            )
        )
    )
    assert critic_res.status == AgentExecutionStatus.SUCCESS
    CriticOutput.model_validate(critic_res.output)

    feas_agent = FeasibilityAnalystAgent(catalog.agent_registry, llm)
    feas_res = _run(
        feas_agent.execute(
            AgentContext(
                run_id=run_id,
                step_id="feasibility",
                user_input="Campus recycling",
                previous_outputs={"generate": gen_res.output},
            )
        )
    )
    assert feas_res.status == AgentExecutionStatus.SUCCESS
    FeasibilityOutput.model_validate(feas_res.output)

    synth_agent = SynthesizerAgent(catalog.agent_registry, llm)
    synth_res = _run(
        synth_agent.execute(
            AgentContext(
                run_id=run_id,
                step_id="synthesize",
                user_input="Campus recycling",
                previous_outputs={
                    "generate": gen_res.output,
                    "critique": critic_res.output,
                    "feasibility": feas_res.output,
                },
            )
        )
    )
    assert synth_res.status == AgentExecutionStatus.SUCCESS
    synthesis = SynthesisOutput.model_validate(synth_res.output)
    assert len(synthesis.recommended_ideas) >= 1


def test_agent_returns_sanitized_failed_result_on_llm_error():
    catalog = build_mvp_catalog()
    llm = MockLLMAdapter(
        errors={
            BRAINSTORM_CRITIC_ID: LLMAdapterError(
                "Rate limit exceeded.",
                error_code=ErrorCode.RATE_LIMIT_ERROR,
                retryable=True,
            )
        }
    )
    critic = CriticAgent(catalog.agent_registry, llm)
    run_id = uuid4()
    result = _run(
        critic.execute(
            AgentContext(
                run_id=run_id,
                step_id="critique",
                user_input="Test",
                previous_outputs={"generate": {"topic": "Test", "ideas": []}},
            )
        )
    )
    assert result.status == AgentExecutionStatus.FAILED
    assert result.error is not None
    assert result.error.error_code == ErrorCode.RATE_LIMIT_ERROR
    assert result.error.retryable is True
    assert result.error.run_id == run_id
    assert result.error.step_id == "critique"
    assert result.error.agent_id == BRAINSTORM_CRITIC_ID


def test_agent_returns_failed_result_when_required_dependency_missing():
    catalog = build_mvp_catalog()
    llm = MockLLMAdapter()
    feas = FeasibilityAnalystAgent(catalog.agent_registry, llm)
    result = _run(
        feas.execute(
            AgentContext(run_id=uuid4(), step_id="feasibility", user_input="Test")
        )
    )
    assert result.status == AgentExecutionStatus.FAILED
    assert result.error is not None
    assert result.error.error_code == ErrorCode.AGENT_EXECUTION_FAILED
    assert result.error.retryable is False
    assert BRAINSTORM_FEASIBILITY_ID == result.agent_id
    assert BRAINSTORM_GENERATOR_ID != result.agent_id
    assert BRAINSTORM_SYNTHESIZER_ID != result.agent_id
