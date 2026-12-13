"""Integration tests for the MVP catalogue and RuleRouter boundary."""

import pytest

from backend.core.registry import build_mvp_catalog
from backend.router import RuleRouter
from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan


@pytest.mark.parametrize(
    ("prompt", "expected_plan_id"),
    [
        ("Give me quick ideas for a student app.", "brainstorm.simple.v1"),
        ("Propose campus app ideas.", "brainstorm.standard.v1"),
        ("Perform a feasibility study for a campus carpooling app.", "brainstorm.advanced.v1"),
    ],
)
def test_end_to_end_routing_and_contract_validation(
    prompt: str,
    expected_plan_id: str,
) -> None:
    catalog = build_mvp_catalog()
    router = RuleRouter(catalog.plan_registry)

    plan = router.route(ServiceType.BRAINSTORM, prompt)
    assert plan.plan_id == expected_plan_id
    assert plan.service == ServiceType.BRAINSTORM

    # Verify every step's agent resolves in AgentRegistry with matching service
    step_ids = {step.step_id for step in plan.steps}
    for step in plan.steps:
        agent_def = catalog.agent_registry.get(step.agent_id)
        assert agent_def.service == plan.service
        for dep in step.depends_on:
            assert dep in step_ids

    # Verify final step is terminal and exists
    assert plan.final_step_id in step_ids
    assert all(plan.final_step_id not in step.depends_on for step in plan.steps)

    # Verify deterministic re-selection
    assert router.route(ServiceType.BRAINSTORM, prompt) == plan

    # Verify Pydantic JSON serialization round-trip
    restored = ExecutionPlan.model_validate_json(plan.model_dump_json())
    assert restored == plan
