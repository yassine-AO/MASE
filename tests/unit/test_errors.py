"""Unit tests for the ErrorResponse contract."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.enums import ErrorCode
from backend.schemas.errors import ErrorResponse


def test_error_response_valid_creation_and_round_trip() -> None:
    run_id = uuid4()
    err = ErrorResponse(
        error_code=ErrorCode.RATE_LIMIT_ERROR,
        message="Upstream LLM rate limit reached. Please retry shortly.",
        run_id=run_id,
        step_id="step_1",
        agent_id="brainstorm.ideator",
        retryable=True,
        details={"retry_after_seconds": 5},
    )

    restored = ErrorResponse.model_validate_json(err.model_dump_json())
    assert restored == err


def test_error_response_rejects_invalid_code_empty_message_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ErrorResponse(
            error_code="NOT_A_CODE",  # type: ignore[arg-type]
            message="Something failed",
        )

    with pytest.raises(ValidationError):
        ErrorResponse(
            error_code=ErrorCode.INTERNAL_ERROR,
            message="",
        )

    with pytest.raises(ValidationError):
        ErrorResponse(
            error_code=ErrorCode.INTERNAL_ERROR,
            message="Failure",
            raw_traceback="secret",  # type: ignore[call-arg]
        )


def test_error_response_rejects_whitespace_and_non_json_details() -> None:
    with pytest.raises(ValidationError):
        ErrorResponse(error_code=ErrorCode.VALIDATION_ERROR, message="   ")

    with pytest.raises(ValidationError):
        ErrorResponse(
            error_code=ErrorCode.VALIDATION_ERROR,
            message="Invalid",
            step_id="  ",
        )

    with pytest.raises(ValidationError):
        ErrorResponse(
            error_code=ErrorCode.INTERNAL_ERROR,
            message="Failure",
            details={"bad": object()},  # type: ignore[dict-item]
        )
