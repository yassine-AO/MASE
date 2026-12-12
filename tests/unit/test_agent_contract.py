"""Unit tests for the BaseAgent interface and agent schemas."""

import asyncio
import math
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.agents.base import BaseAgent
from backend.schemas.agent import (
    AgentContext,
    AgentDefinition,
    AgentResult,
    ExecutionMetrics,
)
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, ServiceType
from backend.schemas.errors import ErrorResponse


class MinimalBrainstormAgent(BaseAgent):
    """Minimal concrete agent used to verify BaseAgent compliance."""

    @property
    def definition(self) -> AgentDefinition:
        return AgentDefinition(
            agent_id="brainstorm.ideator",
            name="Brainstorm Ideator",
            description="Generates initial ideas for a user prompt.",
            service=ServiceType.BRAINSTORM,
            capabilities=["idea_generation"],
            required_tools=["llm"],
        )

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            agent_id=self.agent_id,
            step_id=context.step_id,
            output={"ideas": [f"Idea for: {context.user_input}"]},
            status=AgentExecutionStatus.SUCCESS,
            metrics=ExecutionMetrics(
                duration_ms=12.5,
                model_name="mock-model",
                prompt_tokens=10,
                completion_tokens=20,
                total_tokens=30,
                estimated_cost_usd=0.0001,
            ),
        )


def test_base_agent_cannot_be_instantiated_directly() -> None:
    with pytest.raises(TypeError):
        BaseAgent()  # type: ignore[abstract]


def test_minimal_agent_executes_and_returns_valid_result() -> None:
    agent = MinimalBrainstormAgent()
    run_id = uuid4()
    context = AgentContext(
        run_id=run_id,
        step_id="step_1",
        user_input="Propose monetization ideas for a campus carpooling app.",
        previous_outputs={},
    )

    result = asyncio.run(agent.execute(context))

    assert agent.agent_id == "brainstorm.ideator"
    assert result.agent_id == "brainstorm.ideator"
    assert result.step_id == "step_1"
    assert result.status == AgentExecutionStatus.SUCCESS
    assert "ideas" in result.output
    assert result.metrics is not None
    assert result.metrics.total_tokens == 30


def test_agent_schemas_json_round_trip() -> None:
    definition = AgentDefinition(
        agent_id="research.verifier",
        name="Fact Verifier",
        description="Checks factual claims against retrieved sources.",
        service=ServiceType.RESEARCH,
        capabilities=["fact_checking"],
        required_tools=["llm", "web_search"],
    )
    context = AgentContext(
        run_id=uuid4(),
        step_id="step_verify",
        user_input="Verify Layer-1 consensus claims.",
        previous_outputs={"step_search": {"sources": ["https://example.com"]}},
        metadata={"locale": "en"},
    )
    result = AgentResult(
        agent_id=definition.agent_id,
        step_id=context.step_id,
        output={"verified": True},
        status=AgentExecutionStatus.SUCCESS,
    )

    assert AgentDefinition.model_validate_json(definition.model_dump_json()) == definition
    assert AgentContext.model_validate_json(context.model_dump_json()) == context
    assert AgentResult.model_validate_json(result.model_dump_json()) == result


def test_agent_schemas_reject_missing_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        AgentDefinition(
            agent_id="a1",
            name="Agent",
            description="Desc",
            service="unknown_service",  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        AgentContext(
            run_id=uuid4(),
            step_id="s1",
            user_input="Hello",
            unexpected_field="nope",  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        AgentResult(
            agent_id="a1",
            step_id="s1",
            # missing required status
        )  # type: ignore[call-arg]


def test_agent_result_status_consistency_rules() -> None:
    err = ErrorResponse(error_code=ErrorCode.AGENT_EXECUTION_FAILED, message="Boom")

    # FAILED requires an ErrorResponse
    with pytest.raises(ValidationError, match="failed AgentResult must include"):
        AgentResult(
            agent_id="a1",
            step_id="s1",
            status=AgentExecutionStatus.FAILED,
        )

    # SUCCESS must not include an ErrorResponse
    with pytest.raises(ValidationError, match="successful AgentResult must not"):
        AgentResult(
            agent_id="a1",
            step_id="s1",
            status=AgentExecutionStatus.SUCCESS,
            error=err,
        )

    # SKIPPED must have empty output and no error
    skipped_ok = AgentResult(
        agent_id="a1",
        step_id="s1",
        status=AgentExecutionStatus.SKIPPED,
    )
    assert skipped_ok.output == {}
    assert skipped_ok.error is None

    with pytest.raises(ValidationError, match="skipped AgentResult must have an empty"):
        AgentResult(
            agent_id="a1",
            step_id="s1",
            status=AgentExecutionStatus.SKIPPED,
            output={"unexpected": 1},
        )

    with pytest.raises(ValidationError, match="skipped AgentResult must not"):
        AgentResult(
            agent_id="a1",
            step_id="s1",
            status=AgentExecutionStatus.SKIPPED,
            error=err,
        )


def test_execution_metrics_rejects_non_finite_and_inconsistent_tokens() -> None:
    with pytest.raises(ValidationError):
        ExecutionMetrics(duration_ms=math.nan)

    with pytest.raises(ValidationError):
        ExecutionMetrics(estimated_cost_usd=math.inf)

    with pytest.raises(ValidationError, match="total_tokens"):
        ExecutionMetrics(prompt_tokens=10, completion_tokens=20, total_tokens=99)

    # Partial metrics remain valid
    partial = ExecutionMetrics(duration_ms=15.0, prompt_tokens=10)
    assert partial.total_tokens is None


def test_agent_contracts_reject_non_json_and_whitespace_strings() -> None:
    nested_ctx = AgentContext(
        run_id=uuid4(),
        step_id="step_1",
        user_input="  Valid prompt  ",
        previous_outputs={"step_0": {"items": [1, True, None, {"nested": "ok"}]}},
        metadata={"tags": ["a", "b"]},
    )
    assert nested_ctx.user_input == "Valid prompt"

    with pytest.raises(ValidationError):
        AgentContext(
            run_id=uuid4(),
            step_id="step_1",
            user_input="Hello",
            previous_outputs={"bad": object()},  # type: ignore[dict-item]
        )

    with pytest.raises(ValidationError):
        AgentContext(run_id=uuid4(), step_id="   ", user_input="Hello")

    with pytest.raises(ValidationError):
        AgentDefinition(
            agent_id="   ",
            name="Agent",
            description="Desc",
            service=ServiceType.BRAINSTORM,
        )
