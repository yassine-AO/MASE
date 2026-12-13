"""In-memory AgentRegistry for validated AgentDefinition metadata."""

from pydantic import ValidationError

from backend.core.registry.exceptions import (
    AgentNotFoundError,
    DuplicateAgentError,
    InvalidAgentError,
    sanitize_validation_errors,
)
from backend.schemas.agent import AgentDefinition
from backend.schemas.enums import ServiceType


_AGENT_ALLOWED_LOC_FIELDS = frozenset(
    {"agent_id", "name", "description", "service", "capabilities", "required_tools"}
)


def _clone_validated_agent(definition: AgentDefinition) -> AgentDefinition:
    """Revalidate and deep-clone an AgentDefinition to prevent shared mutation."""
    return AgentDefinition.model_validate(
        definition.model_dump(mode="python", warnings=False)
    )


def _normalize_service_filter(service: ServiceType | None) -> ServiceType | None:
    """Validate an optional ServiceType filter strictly."""
    if service is None:
        return None
    if isinstance(service, ServiceType):
        return service
    raise InvalidAgentError(
        f"Invalid service filter type: {type(service).__name__}. Expected ServiceType.",
        reason="INVALID_SERVICE_FILTER",
        details={"received_type": type(service).__name__},
    )


class AgentRegistry:
    """Registry storing static AgentDefinition metadata with defensive isolation."""

    def __init__(self) -> None:
        self._agents: dict[str, AgentDefinition] = {}

    def register(self, definition: AgentDefinition) -> None:
        """Validate and register an AgentDefinition by its unique agent_id."""
        if not isinstance(definition, AgentDefinition):
            raise InvalidAgentError(
                f"Expected AgentDefinition instance, got {type(definition).__name__}.",
                details={"received_type": type(definition).__name__},
            )

        try:
            validated = _clone_validated_agent(definition)
        except ValidationError as exc:
            raise InvalidAgentError(
                f"AgentDefinition failed validation: {exc.error_count()} error(s).",
                details=sanitize_validation_errors(
                    exc, allowed_fields=_AGENT_ALLOWED_LOC_FIELDS
                ),
            ) from None

        if validated.agent_id in self._agents:
            raise DuplicateAgentError(
                "An agent with the same identifier is already registered.",
                details={"agent_id_length": len(validated.agent_id)},
            )

        self._agents[validated.agent_id] = validated

    def get(self, agent_id: str) -> AgentDefinition:
        """Return a defensive copy of the registered AgentDefinition for agent_id."""
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise AgentNotFoundError(
                "Agent ID must be a non-empty string.",
                details={"received_type": type(agent_id).__name__},
            )

        definition = self._agents.get(agent_id)
        if definition is None:
            raise AgentNotFoundError(
                "Requested agent is not registered.",
                details={"agent_id_length": len(agent_id)},
            )

        return _clone_validated_agent(definition)

    def contains(self, agent_id: str) -> bool:
        """Return True if an agent with agent_id is registered."""
        if not isinstance(agent_id, str) or not agent_id:
            return False
        return agent_id in self._agents

    def list_agents(
        self,
        service: ServiceType | None = None,
    ) -> list[AgentDefinition]:
        """Return defensive copies of registered agents in deterministic ID order."""
        service_filter = _normalize_service_filter(service)
        agents = [
            _clone_validated_agent(definition)
            for agent_id, definition in sorted(self._agents.items(), key=lambda item: item[0])
            if service_filter is None or definition.service == service_filter
        ]
        return agents
