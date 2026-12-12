"""Standardized error response schema for MASE V2."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

from backend.schemas.enums import ErrorCode, NonEmptyStr


class ErrorResponse(BaseModel):
    """Safe, structured error payload without credentials or raw tracebacks."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    error_code: ErrorCode
    message: NonEmptyStr
    run_id: UUID | None = None
    step_id: NonEmptyStr | None = None
    agent_id: NonEmptyStr | None = None
    retryable: bool = False
    details: dict[str, JsonValue] | None = None
