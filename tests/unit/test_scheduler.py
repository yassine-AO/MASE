"""Scheduling invariants across catalogue plans and independent branches."""

from itertools import permutations

import pytest

from backend.core.orchestrator import DependencyScheduler
from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
    InvalidPlanError,
    build_mvp_catalog,
)
from backend.schemas.plan import ExecutionPlan, ExecutionStep


def load_plan(plan_id=BRAINSTORM_ADVANCED_PLAN_ID):
    return build_mvp_catalog().plan_registry.get(plan_id)


def claim_ids(scheduler):
    return tuple(step.step_id for step in scheduler.claim_ready())


@pytest.mark.parametrize(
    "plan_id, expected",
    [
        (BRAINSTORM_SIMPLE_PLAN_ID, [("generate",), ("synthesize",)]),
        (BRAINSTORM_STANDARD_PLAN_ID, [("generate",), ("critique",), ("synthesize",)]),
        (BRAINSTORM_ADVANCED_PLAN_ID, [("generate",), ("critique", "feasibility"), ("synthesize",)]),
    ],
)
def test_all_catalogue_step_permutations(plan_id, expected):
    plan = load_plan(plan_id)
    for order in permutations(plan.steps):
        plan.steps = list(order)
        scheduler = DependencyScheduler(plan)
        for ready in expected:
            assert claim_ids(scheduler) == ready
            assert scheduler.claim_ready() == ()
            assert not scheduler.is_complete
            for step_id in ready:
                scheduler.mark_succeeded(step_id)
        assert scheduler.is_complete
        assert scheduler.claim_ready() == ()


@pytest.mark.parametrize("first, second", [("critique", "feasibility"), ("feasibility", "critique")])
def test_join_waits_for_both_branches(first, second):
    scheduler = DependencyScheduler(load_plan())
    assert claim_ids(scheduler) == ("generate",)
    scheduler.mark_succeeded("generate")
    assert set(claim_ids(scheduler)) == {first, second}
    scheduler.mark_succeeded(first)
    assert scheduler.claim_ready() == ()
    assert not scheduler.is_complete
    scheduler.mark_succeeded(second)
    assert claim_ids(scheduler) == ("synthesize",)


def test_release_successor_immediately_and_wait_for_auxiliary_work():
    plan = ExecutionPlan(
        plan_id="independent",
        service="brainstorm",
        steps=[
            ExecutionStep(step_id="slow", agent_id="shared"),
            ExecutionStep(step_id="fast", agent_id="shared"),
            ExecutionStep(step_id="final", agent_id="shared", depends_on=["fast"]),
        ],
        final_step_id="final",
    )
    scheduler = DependencyScheduler(plan)
    assert claim_ids(scheduler) == ("fast", "slow")
    scheduler.mark_succeeded("fast")
    assert claim_ids(scheduler) == ("final",)
    scheduler.mark_succeeded("final")
    assert not scheduler.is_complete
    scheduler.mark_succeeded("slow")
    assert scheduler.is_complete


def test_rejected_completions_do_not_advance_graph():
    scheduler = DependencyScheduler(load_plan())
    for step_id in ("unknown", "generate", "synthesize"):
        with pytest.raises(ValueError, match="active step"):
            scheduler.mark_succeeded(step_id)
    assert claim_ids(scheduler) == ("generate",)
    scheduler.mark_succeeded("generate")
    with pytest.raises(ValueError, match="active step"):
        scheduler.mark_succeeded("generate")
    assert claim_ids(scheduler) == ("critique", "feasibility")


def test_runs_and_plan_snapshots_are_independent():
    plan = load_plan()
    a, b = DependencyScheduler(plan), DependencyScheduler(plan)
    plan.steps.clear()
    root, = a.claim_ready()
    root.step_id = "changed"
    a.mark_succeeded("generate")
    assert claim_ids(a) == ("critique", "feasibility")
    assert claim_ids(b) == ("generate",)


@pytest.mark.parametrize("dependency", ["private-unknown", "critique"])
def test_revalidate_unknown_dependencies_and_cycles(dependency):
    plan = load_plan()
    generate = next(step for step in plan.steps if step.step_id == "generate")
    generate.depends_on.append(dependency)
    with pytest.raises(InvalidPlanError) as exc:
        DependencyScheduler(plan)
    assert dependency not in exc.value.to_error_response().model_dump_json()
