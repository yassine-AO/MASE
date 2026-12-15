"""Bind executable agents to the static Task 03 catalogue."""

from backend.agents import BaseAgent
from backend.core.registry import (
    AgentNotFoundError,
    AgentRegistry,
    DuplicateAgentError,
    InvalidAgentError,
)
from backend.schemas.agent import AgentDefinition


class AgentResolver:
    """Resolve registered instances without storing runtime state in the catalogue.

    Configure before scheduling runs. Instances are reused, so agents must keep
    run-specific data in the supplied AgentContext.
    """

    def __init__(self, registry: AgentRegistry) -> None:
        self._registry = registry
        self._agents: dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        """Bind a matching implementation once, without replacing existing agents."""
        if not isinstance(agent, BaseAgent):
            raise InvalidAgentError("Expected a BaseAgent instance.")
        definition = agent.definition
        if not isinstance(definition, AgentDefinition):
            raise InvalidAgentError("Expected an AgentDefinition.")
        agent_id = definition.agent_id
        self._validate(agent, definition, self._registry.get(agent_id))
        if agent_id in self._agents:
            raise DuplicateAgentError("An implementation is already registered.")
        self._agents[agent_id] = agent

    def resolve(self, agent_id: str) -> BaseAgent:
        """Reject missing implementations and metadata changed since registration."""
        expected = self._registry.get(agent_id)
        agent = self._agents.get(agent_id)
        if agent is None:
            raise AgentNotFoundError(
                "No implementation is registered for this agent.",
                reason="MISSING_AGENT_IMPLEMENTATION",
            )
        self._validate(agent, agent.definition, expected)
        return agent

    @staticmethod
    def _validate(
        agent: BaseAgent, definition: AgentDefinition, expected: AgentDefinition
    ) -> None:
        if definition != expected or agent.agent_id != expected.agent_id:
            raise InvalidAgentError(
                "Executable agent does not match the registered definition.",
                reason="AGENT_DEFINITION_MISMATCH",
            )
