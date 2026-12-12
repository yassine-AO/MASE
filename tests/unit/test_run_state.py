"""Unit tests for the RunState contract and lifecycle transitions."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.enums import ErrorCode, RunStatus, ServiceType
from backend.schemas.errors import ErrorResponse
from backend.schemas.run import RunState


def test_run_state_valid_lifecycle_and_round_trip() -> None:
    state = RunState(
        service=ServiceType.BRAINSTORM,
        user_input="Generate 3 ideas for student housing.",
        plan_id="brainstorm.standard",
    )

    assert state.status == RunStatus.PENDING
    assert state.started_at is None
    assert state.completed_at is None

    state.transition_to(RunStatus.RUNNING)
    assert state.status == RunStatus.RUNNING
    assert state.started_at is not None
    assert state.completed_at is None

    state.completed_steps.append("step_1")
    state.intermediate_outputs["step_1"] = {"ideas": ["A", "B", "C"]}
    state.final_result = {"summary": "Top 3 ideas"}
    state.transition_to(RunStatus.COMPLETED)

    assert state.status == RunStatus.COMPLETED
    assert state.completed_at is not None

    restored = RunState.model_validate_json(state.model_dump_json())
    assert restored == state


def test_run_state_invalid_transitions_raise_value_error() -> None:
    state = RunState(
        service=ServiceType.RESEARCH,
        user_input="Compare consensus protocols.",
    )

    # Cannot go directly from PENDING to COMPLETED
    assert not state.can_transition_to(RunStatus.COMPLETED)
    with pytest.raises(ValueError, match="Invalid run status transition"):
        state.transition_to(RunStatus.COMPLETED)

    state.transition_to(RunStatus.RUNNING)
    state.transition_to(
        RunStatus.FAILED,
        error=ErrorResponse(error_code=ErrorCode.AGENT_EXECUTION_FAILED, message="Step failed"),
    )

    # Terminal states cannot transition further
    assert not state.can_transition_to(RunStatus.RUNNING)
    with pytest.raises(ValueError, match="Invalid run status transition"):
        state.transition_to(RunStatus.RUNNING)


def test_run_state_instances_do_not_share_mutable_data() -> None:
    state_a = RunState(service=ServiceType.BRAINSTORM, user_input="Prompt A")
    state_b = RunState(service=ServiceType.BRAINSTORM, user_input="Prompt B")

    state_a.completed_steps.append("step_1")
    state_a.intermediate_outputs["step_1"] = {"k": "v"}
    state_a.errors.append(
        ErrorResponse(error_code=ErrorCode.TIMEOUT_ERROR, message="Timed out")
    )

    assert state_b.completed_steps == []
    assert state_b.intermediate_outputs == {}
    assert state_b.errors == []
    assert state_a.run_id != state_b.run_id


def test_run_state_rejects_naive_timestamps_and_extra_fields() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        RunState(
            service=ServiceType.DOCUMENT_ANALYZER,
            user_input="Summarize PDF",
            created_at=datetime(2026, 12, 11, 9, 0, 0),
        )

    with pytest.raises(ValidationError):
        RunState(
            run_id=uuid4(),
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            unknown_attr="bad",  # type: ignore[call-arg]
        )


def test_run_state_lifecycle_invariants_and_json_validation() -> None:
    now = datetime.now(timezone.utc)

    # COMPLETED without final_result or timestamps is rejected
    with pytest.raises(ValidationError, match="COMPLETED run must have"):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            status=RunStatus.COMPLETED,
        )

    # RUNNING without started_at is rejected
    with pytest.raises(ValidationError, match="RUNNING run must have started_at"):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            status=RunStatus.RUNNING,
        )

    # FAILED without errors is rejected
    with pytest.raises(ValidationError, match="FAILED run must include"):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            status=RunStatus.FAILED,
            created_at=now,
            updated_at=now,
            completed_at=now,
        )

    # Timestamp ordering: completed_at < started_at is rejected
    with pytest.raises(ValidationError, match="completed_at cannot be earlier"):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            status=RunStatus.COMPLETED,
            created_at=now,
            updated_at=now,
            started_at=now,
            completed_at=now - timedelta(seconds=5),
            final_result={"ok": True},
        )

    # transition_to(COMPLETED) without final_result raises ValueError
    run = RunState(service=ServiceType.BRAINSTORM, user_input="Test")
    run.transition_to(RunStatus.RUNNING)
    with pytest.raises(ValidationError, match="COMPLETED run must have final_result"):
        run.transition_to(RunStatus.COMPLETED)

    # transition_to(FAILED) without error raises ValueError
    with pytest.raises(ValidationError, match="FAILED run must include"):
        run.transition_to(RunStatus.FAILED)

    # Non-JSON-serializable intermediate output is rejected
    with pytest.raises(ValidationError):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            intermediate_outputs={"s1": object()},  # type: ignore[dict-item]
        )

    # Whitespace-only user_input is rejected
    with pytest.raises(ValidationError):
        RunState(service=ServiceType.BRAINSTORM, user_input="   ")


def test_run_state_atomic_transition_and_direct_status_assignment_blocked() -> None:
    run = RunState(service=ServiceType.BRAINSTORM, user_input="Test")
    run.transition_to(RunStatus.RUNNING)
    snapshot_updated_at = run.updated_at

    # Invalid final_result during transition is rejected and preserves original state
    with pytest.raises(ValidationError):
        run.transition_to(
            RunStatus.COMPLETED,
            final_result={"invalid": object()},  # type: ignore[dict-item]
        )
    assert run.status == RunStatus.RUNNING
    assert run.final_result is None
    assert run.completed_at is None
    assert run.updated_at == snapshot_updated_at

    # Direct assignment of invalid status or bypassing lifecycle is blocked
    with pytest.raises(AttributeError, match="cannot be assigned directly"):
        run.status = "nonsense"  # type: ignore[assignment]
    with pytest.raises(AttributeError, match="cannot be assigned directly"):
        run.status = RunStatus.COMPLETED
    assert run.status == RunStatus.RUNNING

    # Valid completion transition + JSON round-trip
    run.transition_to(RunStatus.COMPLETED, final_result={"ideas": ["Carpool pass"]})
    assert run.status == RunStatus.COMPLETED
    assert run.started_at is not None
    assert run.completed_at is not None
    assert run.updated_at >= run.started_at
    assert run.updated_at >= run.completed_at
    restored = RunState.model_validate_json(run.model_dump_json())
    assert restored == run

    # Valid failure transition + JSON round-trip
    failed_run = RunState(service=ServiceType.RESEARCH, user_input="Compare L1s")
    failed_run.transition_to(RunStatus.RUNNING)
    err = ErrorResponse(error_code=ErrorCode.TIMEOUT_ERROR, message="Timed out")
    failed_run.transition_to(RunStatus.FAILED, error=err)
    assert failed_run.status == RunStatus.FAILED
    assert failed_run.errors == [err]
    assert RunState.model_validate_json(failed_run.model_dump_json()) == failed_run


def test_run_state_rejects_updated_at_earlier_than_started_or_completed() -> None:
    now = datetime.now(timezone.utc)
    with pytest.raises(ValidationError, match="updated_at cannot be earlier than started_at"):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            status=RunStatus.RUNNING,
            created_at=now - timedelta(seconds=10),
            started_at=now,
            updated_at=now - timedelta(seconds=2),
        )

    with pytest.raises(ValidationError, match="updated_at cannot be earlier than completed_at"):
        RunState(
            service=ServiceType.BRAINSTORM,
            user_input="Test",
            status=RunStatus.COMPLETED,
            created_at=now - timedelta(seconds=10),
            started_at=now - timedelta(seconds=5),
            completed_at=now,
            updated_at=now - timedelta(seconds=1),
            final_result={"ok": True},
        )
