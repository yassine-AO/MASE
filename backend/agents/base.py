"""Abstract base interface for all specialized MASE V2 agents."""

from abc import ABC, abstractmethod

from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult


class BaseAgent(ABC):
    """Provider- and service-agnostic interface for MASE V2 agents."""

    @property
    @abstractmethod
    def definition(self) -> AgentDefinition:
        """Return the static metadata describing this agent."""

    @property
    def agent_id(self) -> str:
        """Return the unique identifier of this agent."""
        return self.definition.agent_id

    @abstractmethod
    async def execute(self, context: AgentContext) -> AgentResult:
        """Execute one step asynchronously and return a structured AgentResult."""
