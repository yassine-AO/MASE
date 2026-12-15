"""Working memory tests using the Task 03 Brainstorm plans."""

import asyncio

import pytest

from backend.core.memory import RunMemory
from backend.core.registry import BRAINSTORM_ADVANCED_PLAN_ID, build_mvp_catalog
from backend.schemas.agent import AgentResult
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, RunStatus
from backend.schemas.errors import ErrorResponse
from backend.schemas.run import RunState


@pytest.fixture
def plan():
    return build_mvp_catalog().plan_registry.get(BRAINSTORM_ADVANCED_PLAN_ID)


def running(plan, prompt="ideas"):
    memory = RunMemory(RunState(service=plan.service, user_input=prompt), plan)
    memory.start()
    return memory


def success(context):
    plan = build_mvp_catalog().plan_registry.get(BRAINSTORM_ADVANCED_PLAN_ID)
    step = next(step for step in plan.steps if step.step_id == context.step_id)
    return AgentResult(
        agent_id=step.agent_id,
        step_id=context.step_id,
        status=AgentExecutionStatus.SUCCESS,
        output={"items": [context.user_input]},
    )


def record(memory, step_id):
    context = memory.context_for(step_id)
    memory.record_success(context, success(context))


def test_transitive_context_excludes_siblings_and_ignores_plan_order(plan):
    plan.steps.reverse()
    memory = running(plan)
    assert memory.context_for("generate").previous_outputs == {}
    record(memory, "generate")
    record(memory, "feasibility")
    assert set(memory.context_for("critique").previous_outputs) == {"generate"}
    with pytest.raises(ValueError, match="dependencies"):
        memory.context_for("synthesize")
    record(memory, "critique")
    context = memory.context_for("synthesize")
    assert set(context.previous_outputs) == {"generate", "critique", "feasibility"}
    result = success(context)
    result.output = {"summary": "done"}
    memory.record_success(context, result)
    memory.complete()
    state = memory.snapshot()
    assert state.status == RunStatus.COMPLETED
    assert state.final_result == {"summary": "done"}
    assert state.completed_steps == ["generate", "feasibility", "critique", "synthesize"]


def test_nested_data_is_isolated_at_every_boundary(plan):
    initial = RunState(service=plan.service, user_input="original")
    memory = RunMemory(initial, plan)
    initial.user_input = "changed"
    plan.steps.clear()
    memory.start()
    context = memory.context_for("generate")
    result = success(context)
    memory.record_success(context, result)
    result.output["items"].clear()
    memory.snapshot().intermediate_outputs["generate"]["items"].clear()
    memory.context_for("critique").previous_outputs["generate"]["items"].clear()
    assert memory.context_for("feasibility").previous_outputs == {
        "generate": {"items": ["original"]}
    }


def test_concurrent_runs_cannot_exchange_contexts(plan):
    async def exercise():
        barrier = asyncio.Barrier(2)
        first, second = running(plan, "A"), running(plan, "B")

        async def execute(memory, other):
            context = memory.context_for("generate")
            await barrier.wait()
            result = success(context)
            with pytest.raises(ValueError, match="run or step"):
                other.record_success(context, result)
            memory.record_success(context, result)
            await barrier.wait()
            return memory.context_for("critique")

        return await asyncio.gather(execute(first, second), execute(second, first))

    a, b = asyncio.run(asyncio.wait_for(exercise(), timeout=5))
    assert a.run_id != b.run_id
    assert a.previous_outputs == {"generate": {"items": ["A"]}}
    assert b.previous_outputs == {"generate": {"items": ["B"]}}


@pytest.mark.parametrize("field", ["agent_id", "step_id", "status", "output"])
def test_invalid_results_leave_state_unchanged(plan, field):
    memory = running(plan)
    context = memory.context_for("generate")
    result = success(context)
    invalid = {
        "agent_id": "wrong",
        "step_id": "critique",
        "status": AgentExecutionStatus.FAILED,
        "output": {"invalid": float("nan")},
    }
    setattr(result, field, invalid[field])
    before = memory.snapshot()
    with pytest.raises(ValueError):
        memory.record_success(context, result)
    assert memory.snapshot() == before


def test_duplicate_and_premature_completion_rejected(plan):
    memory = running(plan)
    context = memory.context_for("generate")
    memory.record_success(context, success(context))
    with pytest.raises(ValueError, match="already completed"):
        memory.record_success(context, success(context))
    with pytest.raises(ValueError, match="All steps"):
        memory.complete()
    assert memory.snapshot().completed_steps == ["generate"]


@pytest.mark.parametrize("terminal", [RunStatus.CANCELLED, RunStatus.FAILED])
def test_terminal_runs_keep_progress_and_reject_late_results(plan, terminal):
    memory = running(plan)
    record(memory, "generate")
    context = memory.context_for("critique")
    if terminal == RunStatus.FAILED:
        error = ErrorResponse(error_code=ErrorCode.TIMEOUT_ERROR, message="Timeout")
        memory.fail(error)
        assert memory.snapshot().errors == [error]
    else:
        memory.cancel()
    with pytest.raises(ValueError, match="not active"):
        memory.record_success(context, success(context))
    assert memory.snapshot().status == terminal
    assert memory.snapshot().completed_steps == ["generate"]


def test_mismatched_plan_rejected(plan):
    state = RunState(service=plan.service, user_input="ideas", plan_id="another-plan")
    with pytest.raises(ValueError, match="do not match"):
        RunMemory(state, plan)
