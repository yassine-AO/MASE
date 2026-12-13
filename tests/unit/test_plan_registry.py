"""Unit tests for PlanRegistry."""

import traceback

import pytest

from backend.core.registry.agent_registry import AgentRegistry
from backend.core.registry.exceptions import (
    AgentNotFoundError,
    CrossServiceAgentError,
    DuplicatePlanError,
    InvalidPlanError,
    PlanNotFoundError,
)
from backend.core.registry.plan_registry import PlanRegistry
from backend.schemas.agent import AgentDefinition
from backend.schemas.enums import ErrorCode, ServiceType
from backend.schemas.plan import ExecutionPlan, ExecutionStep


def _build_agent_registry() -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(
        AgentDefinition(
            agent_id="brainstorm.generator",
            name="Generator",
            description="Generates ideas.",
            service=ServiceType.BRAINSTORM,
            capabilities=["idea_generation"],
            required_tools=["llm"],
        )
    )
    registry.register(
        AgentDefinition(
            agent_id="brainstorm.synthesizer",
            name="Synthesizer",
            description="Synthesizes ideas.",
            service=ServiceType.BRAINSTORM,
            capabilities=["synthesis"],
            required_tools=["llm"],
        )
    )
    registry.register(
        AgentDefinition(
            agent_id="research.searcher",
            name="Searcher",
            description="Searches sources.",
            service=ServiceType.RESEARCH,
            capabilities=["search"],
            required_tools=["web_search"],
        )
    )
    return registry


def _make_valid_plan(plan_id: str = "brainstorm.simple.v1") -> ExecutionPlan:
    return ExecutionPlan(
        plan_id=plan_id,
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="generate", agent_id="brainstorm.generator"),
            ExecutionStep(
                step_id="synthesize",
                agent_id="brainstorm.synthesizer",
                depends_on=["generate"],
            ),
        ],
        final_step_id="synthesize",
    )


def test_register_and_get_valid_plan() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    plan = _make_valid_plan()

    plan_registry.register(plan)

    assert plan_registry.contains("brainstorm.simple.v1") is True
    retrieved = plan_registry.get("brainstorm.simple.v1")
    assert retrieved == plan
    assert retrieved is not plan


def test_duplicate_plan_rejection() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    plan_registry.register(_make_valid_plan())

    with pytest.raises(DuplicatePlanError) as exc_info:
        plan_registry.register(_make_valid_plan())

    assert exc_info.value.error_code == ErrorCode.INVALID_PLAN
    assert exc_info.value.reason == "DUPLICATE_PLAN"


def test_unknown_plan_rejection() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())

    assert plan_registry.contains("missing.plan") is False
    with pytest.raises(PlanNotFoundError) as exc_info:
        plan_registry.get("missing.plan")

    assert exc_info.value.error_code == ErrorCode.INVALID_PLAN
    assert exc_info.value.reason == "PLAN_NOT_FOUND"


def test_unknown_referenced_agent_rejection() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    bad_plan = ExecutionPlan(
        plan_id="brainstorm.missing_agent",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="s1", agent_id="brainstorm.nonexistent"),
        ],
        final_step_id="s1",
    )

    with pytest.raises(AgentNotFoundError) as exc_info:
        plan_registry.register(bad_plan)

    assert exc_info.value.error_code == ErrorCode.AGENT_NOT_FOUND
    assert plan_registry.contains("brainstorm.missing_agent") is False


def test_cross_service_agent_rejection() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    cross_plan = ExecutionPlan(
        plan_id="brainstorm.cross_service",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="s1", agent_id="research.searcher"),
        ],
        final_step_id="s1",
    )

    with pytest.raises(CrossServiceAgentError) as exc_info:
        plan_registry.register(cross_plan)

    assert exc_info.value.error_code == ErrorCode.INVALID_PLAN
    assert exc_info.value.reason == "CROSS_SERVICE_AGENT"
    assert plan_registry.contains("brainstorm.cross_service") is False


def test_rejects_mutated_structurally_invalid_plan() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    mutated = _make_valid_plan("brainstorm.mutated")
    # Mutate after construction to create a cycle
    mutated.steps[0].depends_on.append("synthesize")

    with pytest.raises(InvalidPlanError) as exc_info:
        plan_registry.register(mutated)

    assert exc_info.value.error_code == ErrorCode.INVALID_PLAN
    assert plan_registry.contains("brainstorm.mutated") is False


def test_rejects_disconnected_auxiliary_step_under_provisional_policy() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    disconnected_plan = ExecutionPlan(
        plan_id="brainstorm.disconnected",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="generate", agent_id="brainstorm.generator"),
            ExecutionStep(
                step_id="auxiliary",
                agent_id="brainstorm.generator",
                depends_on=[],
            ),
            ExecutionStep(
                step_id="synthesize",
                agent_id="brainstorm.synthesizer",
                depends_on=["generate"],
            ),
        ],
        final_step_id="synthesize",
    )

    with pytest.raises(InvalidPlanError) as exc_info:
        plan_registry.register(disconnected_plan)

    assert exc_info.value.reason == "DISCONNECTED_STEP"
    assert plan_registry.contains("brainstorm.disconnected") is False


def test_allows_multiple_steps_referencing_same_agent() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    multi_step_same_agent = ExecutionPlan(
        plan_id="brainstorm.multi_gen",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="gen_a", agent_id="brainstorm.generator"),
            ExecutionStep(
                step_id="gen_b",
                agent_id="brainstorm.generator",
                depends_on=["gen_a"],
            ),
            ExecutionStep(
                step_id="synthesize",
                agent_id="brainstorm.synthesizer",
                depends_on=["gen_b"],
            ),
        ],
        final_step_id="synthesize",
    )

    plan_registry.register(multi_step_same_agent)
    assert plan_registry.contains("brainstorm.multi_gen") is True


def test_defensive_copying_on_register_and_retrieval() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    original = _make_valid_plan()
    plan_registry.register(original)

    original.steps.clear()
    stored = plan_registry.get("brainstorm.simple.v1")
    assert len(stored.steps) == 2

    stored.steps[0].depends_on.append("tampered")
    fresh = plan_registry.get("brainstorm.simple.v1")
    assert fresh.steps[0].depends_on == []


def test_service_filtering_and_deterministic_listing_order() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    plan_registry.register(_make_valid_plan("brainstorm.z"))
    plan_registry.register(_make_valid_plan("brainstorm.a"))
    plan_registry.register(
        ExecutionPlan(
            plan_id="research.basic",
            service=ServiceType.RESEARCH,
            steps=[ExecutionStep(step_id="search", agent_id="research.searcher")],
            final_step_id="search",
        )
    )

    assert [p.plan_id for p in plan_registry.list_plans()] == [
        "brainstorm.a",
        "brainstorm.z",
        "research.basic",
    ]
    assert [p.plan_id for p in plan_registry.list_plans(service=ServiceType.BRAINSTORM)] == [
        "brainstorm.a",
        "brainstorm.z",
    ]
    assert [p.plan_id for p in plan_registry.list_plans(service=ServiceType.DOCUMENT_ANALYZER)] == []


def test_plan_validation_and_lookup_errors_do_not_leak_sensitive_markers() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    marker = "SYNTHETIC_SECRET_MARKER_PLAN_8822"

    # Case 1: Mutated ExecutionPlan with sensitive marker in step_id/plan_id and self-dependency
    mutated = _make_valid_plan()
    mutated.plan_id = marker
    mutated.steps[0].step_id = marker
    mutated.steps[0].depends_on.append(marker)

    with pytest.raises(InvalidPlanError) as exc_info:
        plan_registry.register(mutated)

    err_response = exc_info.value.to_error_response()
    serialized = err_response.model_dump_json()
    assert marker not in serialized
    assert "errors.pydantic.dev" not in serialized
    assert err_response.error_code == ErrorCode.INVALID_PLAN
    assert err_response.details is not None
    assert err_response.details["error_count"] >= 1
    assert isinstance(err_response.details["validation_errors"], list)

    # Case 2: Disconnected step with sensitive marker in step_id/plan_id
    disconnected = ExecutionPlan(
        plan_id=f"plan_{marker}",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="generate", agent_id="brainstorm.generator"),
            ExecutionStep(step_id=f"aux_{marker}", agent_id="brainstorm.generator"),
            ExecutionStep(
                step_id="synthesize",
                agent_id="brainstorm.synthesizer",
                depends_on=["generate"],
            ),
        ],
        final_step_id="synthesize",
    )
    with pytest.raises(InvalidPlanError) as disc_exc:
        plan_registry.register(disconnected)
    assert marker not in disc_exc.value.to_error_response().model_dump_json()

    # Case 3: Unknown agent reference with sensitive marker in step/agent IDs
    unknown_agent_plan = ExecutionPlan(
        plan_id=f"plan_{marker}",
        service=ServiceType.BRAINSTORM,
        steps=[ExecutionStep(step_id=f"step_{marker}", agent_id=f"agent_{marker}")],
        final_step_id=f"step_{marker}",
    )
    with pytest.raises(AgentNotFoundError) as agent_exc:
        plan_registry.register(unknown_agent_plan)
    agent_json = agent_exc.value.to_error_response().model_dump_json()
    assert marker not in agent_json
    assert agent_exc.value.error_code == ErrorCode.AGENT_NOT_FOUND

    # Case 4: Cross-service agent reference with sensitive marker in plan_id/step_id
    cross_plan = ExecutionPlan(
        plan_id=f"plan_{marker}",
        service=ServiceType.BRAINSTORM,
        steps=[ExecutionStep(step_id=f"step_{marker}", agent_id="research.searcher")],
        final_step_id=f"step_{marker}",
    )
    with pytest.raises(CrossServiceAgentError) as cross_exc:
        plan_registry.register(cross_plan)
    assert marker not in cross_exc.value.to_error_response().model_dump_json()

    # Case 5: Unknown plan lookup with sensitive marker
    with pytest.raises(PlanNotFoundError) as get_exc:
        plan_registry.get(marker)
    assert marker not in get_exc.value.to_error_response().model_dump_json()

    # Case 6: Non-string plan lookup with sensitive marker
    with pytest.raises(PlanNotFoundError) as bad_get_exc:
        plan_registry.get({"secret": marker})  # type: ignore[arg-type]
    assert marker not in bad_get_exc.value.to_error_response().model_dump_json()


def test_duplicate_plan_extra_field_and_traceback_do_not_leak_sensitive_markers() -> None:
    plan_registry = PlanRegistry(_build_agent_registry())
    marker = "SYNTHETIC_SECRET_MARKER_PLAN_EXTRA_6602"

    # Case 1: Duplicate plan_id containing sensitive marker
    plan_registry.register(_make_valid_plan(plan_id=marker))
    with pytest.raises(DuplicatePlanError) as dup_exc:
        plan_registry.register(_make_valid_plan(plan_id=marker))
    dup_json = dup_exc.value.to_error_response().model_dump_json()
    assert marker not in dup_json
    assert marker not in str(dup_exc.value)
    assert dup_exc.value.error_code == ErrorCode.INVALID_PLAN
    assert dup_exc.value.reason == "DUPLICATE_PLAN"

    # Case 2: Mutated step dict with extra-field name containing sensitive marker & unchained traceback
    extra_plan = _make_valid_plan(plan_id=f"plan_{marker}")
    extra_plan.steps[0] = {  # type: ignore[call-overload,assignment]
        "step_id": "generate",
        "agent_id": "brainstorm.generator",
        "description": f"desc_{marker}",
        f"extra_{marker}": f"val_{marker}",
    }
    with pytest.raises(InvalidPlanError) as val_exc:
        plan_registry.register(extra_plan)

    val_err = val_exc.value
    assert val_err.__cause__ is None
    assert val_err.__suppress_context__ is True
    formatted_tb = "".join(traceback.format_exception(val_err))
    assert marker not in formatted_tb

    err_response = val_err.to_error_response()
    assert marker not in err_response.model_dump_json()
    assert err_response.details is not None
    locs = [entry["loc"] for entry in err_response.details["validation_errors"]]  # type: ignore[index]
    assert ["steps", "0", "<redacted_field>"] in locs
