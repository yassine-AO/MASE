"""Unit tests for AgentRegistry."""

import traceback

import pytest

from pydantic import ValidationError

from backend.core.registry.agent_registry import (
    _AGENT_ALLOWED_LOC_FIELDS,
    AgentRegistry,
)
from backend.core.registry.exceptions import (
    AgentNotFoundError,
    DuplicateAgentError,
    InvalidAgentError,
    sanitize_validation_errors,
)
from backend.schemas.agent import AgentDefinition
from backend.schemas.enums import ErrorCode, ServiceType


def _make_agent(
    agent_id: str = "brainstorm.generator",
    service: ServiceType = ServiceType.BRAINSTORM,
    name: str = "Idea Generator",
) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        name=name,
        description="Generates ideas for a user request.",
        service=service,
        capabilities=["idea_generation"],
        required_tools=["llm"],
    )


def test_register_and_get_agent_definition() -> None:
    registry = AgentRegistry()
    definition = _make_agent()

    registry.register(definition)

    assert registry.contains("brainstorm.generator") is True
    retrieved = registry.get("brainstorm.generator")
    assert retrieved == definition
    assert retrieved is not definition


def test_contains_returns_false_for_unknown_or_invalid_id() -> None:
    registry = AgentRegistry()
    assert registry.contains("unknown.agent") is False
    assert registry.contains("") is False


def test_get_unknown_agent_raises_agent_not_found() -> None:
    registry = AgentRegistry()

    with pytest.raises(AgentNotFoundError) as exc_info:
        registry.get("missing.agent")

    assert exc_info.value.error_code == ErrorCode.AGENT_NOT_FOUND
    assert exc_info.value.reason == "AGENT_NOT_FOUND"
    assert exc_info.value.to_error_response().error_code == ErrorCode.AGENT_NOT_FOUND


def test_get_empty_or_whitespace_agent_id_raises_agent_not_found() -> None:
    registry = AgentRegistry()

    with pytest.raises(AgentNotFoundError):
        registry.get("   ")


def test_duplicate_registration_is_rejected() -> None:
    registry = AgentRegistry()
    registry.register(_make_agent("brainstorm.generator"))

    with pytest.raises(DuplicateAgentError) as exc_info:
        registry.register(_make_agent("brainstorm.generator", name="Duplicate"))

    assert exc_info.value.error_code == ErrorCode.VALIDATION_ERROR
    assert exc_info.value.reason == "DUPLICATE_AGENT"
    assert registry.get("brainstorm.generator").name == "Idea Generator"


def test_list_agents_deterministic_order_and_service_filter() -> None:
    registry = AgentRegistry()
    registry.register(_make_agent("research.searcher", service=ServiceType.RESEARCH, name="Searcher"))
    registry.register(_make_agent("brainstorm.synthesizer", service=ServiceType.BRAINSTORM, name="Synthesizer"))
    registry.register(_make_agent("brainstorm.critic", service=ServiceType.BRAINSTORM, name="Critic"))
    registry.register(_make_agent("doc.parser", service=ServiceType.DOCUMENT_ANALYZER, name="Parser"))

    all_agents = registry.list_agents()
    assert [a.agent_id for a in all_agents] == [
        "brainstorm.critic",
        "brainstorm.synthesizer",
        "doc.parser",
        "research.searcher",
    ]

    brainstorm_agents = registry.list_agents(service=ServiceType.BRAINSTORM)
    assert [a.agent_id for a in brainstorm_agents] == [
        "brainstorm.critic",
        "brainstorm.synthesizer",
    ]
    assert [a.agent_id for a in registry.list_agents(service=ServiceType.RESEARCH)] == [
        "research.searcher",
    ]


def test_list_agents_rejects_invalid_service_filter() -> None:
    registry = AgentRegistry()
    with pytest.raises(InvalidAgentError):
        registry.list_agents(service="brainstorm")  # type: ignore[arg-type]


def test_mutating_original_definition_does_not_affect_registry() -> None:
    registry = AgentRegistry()
    original = _make_agent()
    registry.register(original)

    original.capabilities.append("mutated_capability")
    original.name = "Mutated Name"

    stored = registry.get("brainstorm.generator")
    assert stored.name == "Idea Generator"
    assert stored.capabilities == ["idea_generation"]


def test_mutating_returned_definition_does_not_affect_registry() -> None:
    registry = AgentRegistry()
    registry.register(_make_agent())

    returned = registry.get("brainstorm.generator")
    returned.capabilities.append("tampered")
    returned.required_tools.clear()
    returned.name = "Tampered"

    fresh = registry.get("brainstorm.generator")
    assert fresh.name == "Idea Generator"
    assert fresh.capabilities == ["idea_generation"]
    assert fresh.required_tools == ["llm"]

    listed = registry.list_agents()
    listed[0].capabilities.append("tampered_list")
    assert registry.get("brainstorm.generator").capabilities == ["idea_generation"]


def test_independent_registry_instances_are_isolated() -> None:
    reg_a = AgentRegistry()
    reg_b = AgentRegistry()

    reg_a.register(_make_agent("brainstorm.a"))

    assert reg_a.contains("brainstorm.a") is True
    assert reg_b.contains("brainstorm.a") is False
    assert reg_b.list_agents() == []


def test_rejects_invalid_mutated_agent_definition() -> None:
    registry = AgentRegistry()
    mutated = _make_agent()
    # Mutate in-place after construction to bypass initial validation
    mutated.agent_id = "   "
    mutated.capabilities.append("")

    with pytest.raises(InvalidAgentError) as exc_info:
        registry.register(mutated)

    assert exc_info.value.error_code == ErrorCode.VALIDATION_ERROR
    assert exc_info.value.reason == "INVALID_AGENT"
    assert registry.list_agents() == []


def test_rejects_non_agent_definition_object() -> None:
    registry = AgentRegistry()
    with pytest.raises(InvalidAgentError):
        registry.register({"agent_id": "fake"})  # type: ignore[arg-type]


def test_validation_and_lookup_errors_do_not_leak_sensitive_markers() -> None:
    registry = AgentRegistry()
    marker = "SYNTHETIC_SECRET_MARKER_AGENT_9911"

    # Case 1: Mutated invalid AgentDefinition containing a sensitive marker in another field
    # and an invalid type in service/capabilities
    mutated = _make_agent()
    mutated.description = marker
    mutated.service = "INVALID_SERVICE_" + marker  # type: ignore[assignment]
    mutated.capabilities.append("   ")

    with pytest.raises(InvalidAgentError) as exc_info:
        registry.register(mutated)

    err_response = exc_info.value.to_error_response()
    serialized = err_response.model_dump_json()
    assert marker not in serialized
    assert "errors.pydantic.dev" not in serialized
    assert err_response.error_code == ErrorCode.VALIDATION_ERROR
    assert err_response.details is not None
    assert err_response.details["error_count"] >= 1
    assert isinstance(err_response.details["validation_errors"], list)

    # Case 2: Untrusted lookup ID containing a sensitive marker
    with pytest.raises(AgentNotFoundError) as not_found_exc:
        registry.get(marker)

    not_found_json = not_found_exc.value.to_error_response().model_dump_json()
    assert marker not in not_found_json
    assert not_found_exc.value.error_code == ErrorCode.AGENT_NOT_FOUND

    # Case 3: Non-string or whitespace lookup containing a sensitive marker
    with pytest.raises(AgentNotFoundError) as bad_type_exc:
        registry.get({"secret": marker})  # type: ignore[arg-type]

    bad_type_json = bad_type_exc.value.to_error_response().model_dump_json()
    assert marker not in bad_type_json


def test_duplicate_extra_field_and_traceback_do_not_leak_sensitive_markers() -> None:
    registry = AgentRegistry()
    marker = "SYNTHETIC_SECRET_MARKER_AGENT_EXTRA_5501"

    # Case 1: Duplicate agent_id containing sensitive marker
    agent_a = _make_agent(agent_id=marker)
    registry.register(agent_a)
    with pytest.raises(DuplicateAgentError) as dup_exc:
        registry.register(_make_agent(agent_id=marker))
    dup_json = dup_exc.value.to_error_response().model_dump_json()
    assert marker not in dup_json
    assert marker not in str(dup_exc.value)
    assert dup_exc.value.error_code == ErrorCode.VALIDATION_ERROR
    assert dup_exc.value.reason == "DUPLICATE_AGENT"

    # Case 2: Mutated invalid agent containing sensitive marker & unchained traceback check
    mutated_agent = _make_agent(agent_id="brainstorm.mutated")
    mutated_agent.description = marker
    mutated_agent.agent_id = "   "
    with pytest.raises(InvalidAgentError) as val_exc:
        registry.register(mutated_agent)

    val_err = val_exc.value
    assert val_err.__cause__ is None
    assert val_err.__suppress_context__ is True
    formatted_tb = "".join(traceback.format_exception(val_err))
    assert marker not in formatted_tb

    err_response = val_err.to_error_response()
    assert marker not in err_response.model_dump_json()

    # Case 3: Extra-field name containing sensitive marker is redacted in validation locations
    with pytest.raises(ValidationError) as raw_exc:
        AgentDefinition.model_validate(
            {
                "agent_id": "brainstorm.extra",
                "name": "Extra",
                "description": f"desc_{marker}",
                "service": "brainstorm",
                f"extra_{marker}": f"val_{marker}",
            }
        )
    sanitized = sanitize_validation_errors(
        raw_exc.value, allowed_fields=_AGENT_ALLOWED_LOC_FIELDS
    )
    assert marker not in str(sanitized)
    locs = [entry["loc"] for entry in sanitized["validation_errors"]]  # type: ignore[index]
    assert ["<redacted_field>"] in locs
