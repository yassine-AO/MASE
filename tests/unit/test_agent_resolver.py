"""Executable bindings for the real Brainstorm catalogue."""

import asyncio
from uuid import uuid4

import pytest

from backend.agents import BaseAgent
from backend.core.orchestrator import AgentResolver
from backend.core.registry import (
    BRAINSTORM_GENERATOR_ID,
    AgentNotFoundError,
    DuplicateAgentError,
    InvalidAgentError,
    build_mvp_catalog,
)
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult
from backend.schemas.enums import AgentExecutionStatus, ErrorCode


class MockGenerator(BaseAgent):
    def __init__(self, definition: AgentDefinition) -> None:
        self._definition = definition

    @property
    def definition(self) -> AgentDefinition:
        return self._definition

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            agent_id=self.agent_id,
            step_id=context.step_id,
            status=AgentExecutionStatus.SUCCESS,
            output={"idea": context.user_input},
        )


@pytest.fixture
def binding():
    registry = build_mvp_catalog().agent_registry
    return AgentResolver(registry), MockGenerator(registry.get(BRAINSTORM_GENERATOR_ID))


def test_resolved_agent_executes_with_step_context(binding):
    resolver, agent = binding
    resolver.register(agent)
    context = AgentContext(run_id=uuid4(), step_id="generate", user_input="Recycling")
    result = asyncio.run(resolver.resolve(BRAINSTORM_GENERATOR_ID).execute(context))
    assert result.step_id == "generate"
    assert result.agent_id == BRAINSTORM_GENERATOR_ID
    assert result.output == {"idea": "Recycling"}


def test_duplicate_cannot_replace_existing_instance(binding):
    resolver, agent = binding
    resolver.register(agent)
    with pytest.raises(DuplicateAgentError):
        resolver.register(MockGenerator(agent.definition))
    assert resolver.resolve(agent.agent_id) is agent


def test_instances_are_local_to_each_resolver():
    registry = build_mvp_catalog().agent_registry
    first, second = AgentResolver(registry), AgentResolver(registry)
    first.register(MockGenerator(registry.get(BRAINSTORM_GENERATOR_ID)))
    with pytest.raises(AgentNotFoundError) as exc:
        second.resolve(BRAINSTORM_GENERATOR_ID)
    assert exc.value.reason == "MISSING_AGENT_IMPLEMENTATION"
    assert exc.value.to_error_response().error_code == ErrorCode.AGENT_NOT_FOUND


def test_unknown_agent_is_rejected_without_exposing_input(binding):
    resolver, agent = binding
    agent.definition.agent_id = "private-unknown-id"
    with pytest.raises(AgentNotFoundError) as exc:
        resolver.register(agent)
    assert "private-unknown-id" not in exc.value.to_error_response().model_dump_json()


def test_metadata_alone_is_not_executable(binding):
    resolver, agent = binding
    with pytest.raises(InvalidAgentError):
        resolver.register(agent.definition)


@pytest.mark.parametrize("after_registration", [False, True])
def test_mismatched_metadata_is_rejected(binding, after_registration):
    resolver, agent = binding
    if after_registration:
        resolver.register(agent)
    agent.definition.capabilities.append("private-capability")
    with pytest.raises(InvalidAgentError) as exc:
        if after_registration:
            resolver.resolve(BRAINSTORM_GENERATOR_ID)
        else:
            resolver.register(agent)
    assert exc.value.reason == "AGENT_DEFINITION_MISMATCH"
    assert "private-capability" not in exc.value.to_error_response().model_dump_json()
