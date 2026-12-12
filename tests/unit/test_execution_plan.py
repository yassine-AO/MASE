"""Unit tests for ExecutionPlan and ExecutionStep validation."""

import pytest
from pydantic import ValidationError

from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan, ExecutionStep


def test_sequential_execution_plan_valid_and_round_trip() -> None:
    plan = ExecutionPlan(
        plan_id="brainstorm.sequential",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="ideate", agent_id="brainstorm.ideator"),
            ExecutionStep(
                step_id="critique",
                agent_id="brainstorm.critic",
                depends_on=["ideate"],
            ),
            ExecutionStep(
                step_id="refine",
                agent_id="brainstorm.refiner",
                depends_on=["critique"],
            ),
        ],
        final_step_id="refine",
    )

    restored = ExecutionPlan.model_validate_json(plan.model_dump_json())
    assert restored == plan


def test_parallel_execution_plan_valid() -> None:
    plan = ExecutionPlan(
        plan_id="brainstorm.parallel",
        service=ServiceType.BRAINSTORM,
        steps=[
            ExecutionStep(step_id="ideate_a", agent_id="brainstorm.ideator_a"),
            ExecutionStep(step_id="ideate_b", agent_id="brainstorm.ideator_b"),
            ExecutionStep(
                step_id="synthesize",
                agent_id="brainstorm.refiner",
                depends_on=["ideate_a", "ideate_b"],
            ),
        ],
        final_step_id="synthesize",
    )

    assert len(plan.steps) == 3
    assert plan.final_step_id == "synthesize"


def test_rejects_empty_execution_plan() -> None:
    with pytest.raises(ValidationError):
        ExecutionPlan(
            plan_id="empty",
            service=ServiceType.BRAINSTORM,
            steps=[],
            final_step_id="s1",
        )


def test_rejects_duplicate_step_ids() -> None:
    with pytest.raises(ValidationError, match="Duplicate step_id"):
        ExecutionPlan(
            plan_id="dup",
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(step_id="s1", agent_id="a1"),
                ExecutionStep(step_id="s1", agent_id="a2"),
            ],
            final_step_id="s1",
        )


def test_rejects_unknown_dependency_reference() -> None:
    with pytest.raises(ValidationError, match="unknown step"):
        ExecutionPlan(
            plan_id="unknown_dep",
            service=ServiceType.RESEARCH,
            steps=[
                ExecutionStep(
                    step_id="s1",
                    agent_id="a1",
                    depends_on=["does_not_exist"],
                )
            ],
            final_step_id="s1",
        )


def test_rejects_self_dependency() -> None:
    with pytest.raises(ValidationError, match="cannot depend on itself"):
        ExecutionPlan(
            plan_id="self_dep",
            service=ServiceType.RESEARCH,
            steps=[
                ExecutionStep(step_id="s1", agent_id="a1", depends_on=["s1"]),
            ],
            final_step_id="s1",
        )


def test_rejects_circular_dependencies() -> None:
    with pytest.raises(ValidationError, match="circular dependency"):
        ExecutionPlan(
            plan_id="cycle_2",
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(step_id="s1", agent_id="a1", depends_on=["s2"]),
                ExecutionStep(step_id="s2", agent_id="a2", depends_on=["s1"]),
            ],
            final_step_id="s2",
        )

    with pytest.raises(ValidationError, match="circular dependency"):
        ExecutionPlan(
            plan_id="cycle_3",
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(step_id="s1", agent_id="a1", depends_on=["s3"]),
                ExecutionStep(step_id="s2", agent_id="a2", depends_on=["s1"]),
                ExecutionStep(step_id="s3", agent_id="a3", depends_on=["s2"]),
            ],
            final_step_id="s3",
        )


def test_rejects_invalid_final_step_id() -> None:
    with pytest.raises(ValidationError, match="final_step_id"):
        ExecutionPlan(
            plan_id="bad_final",
            service=ServiceType.DOCUMENT_ANALYZER,
            steps=[ExecutionStep(step_id="extract", agent_id="doc.extractor")],
            final_step_id="missing_final",
        )


def test_rejects_duplicate_dependencies_and_non_terminal_final_step() -> None:
    with pytest.raises(ValidationError, match="duplicate dependency"):
        ExecutionPlan(
            plan_id="dup_deps",
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(step_id="s1", agent_id="a1"),
                ExecutionStep(step_id="s2", agent_id="a2", depends_on=["s1", "s1"]),
            ],
            final_step_id="s2",
        )

    with pytest.raises(ValidationError, match="must be terminal"):
        ExecutionPlan(
            plan_id="non_terminal_final",
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(step_id="s1", agent_id="a1"),
                ExecutionStep(step_id="s2", agent_id="a2", depends_on=["s1"]),
            ],
            final_step_id="s1",
        )


def test_permits_disconnected_auxiliary_step_and_rejects_whitespace_ids() -> None:
    plan = ExecutionPlan(
        plan_id="with_aux",
        service=ServiceType.RESEARCH,
        steps=[
            ExecutionStep(step_id="main", agent_id="research.main"),
            ExecutionStep(step_id="aux", agent_id="research.aux"),
        ],
        final_step_id="main",
    )
    assert len(plan.steps) == 2

    with pytest.raises(ValidationError):
        ExecutionPlan(
            plan_id="   ",
            service=ServiceType.BRAINSTORM,
            steps=[ExecutionStep(step_id="s1", agent_id="a1")],
            final_step_id="s1",
        )
