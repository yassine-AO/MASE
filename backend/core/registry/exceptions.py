"""Domain exceptions for the MASE V2 Agent and Plan Registries."""

from pydantic import JsonValue, ValidationError

from backend.schemas.enums import ErrorCode
from backend.schemas.errors import ErrorResponse


def sanitize_validation_errors(
    exc: ValidationError,
    *,
    allowed_fields: frozenset[str] | None = None,
) -> dict[str, JsonValue]:
    """Extract sanitized error metadata from a Pydantic ValidationError.

    Excludes input values, context, documentation URLs, raw exception messages,
    and untrusted extra-field names outside ``allowed_fields``.
    """
    raw_errors = exc.errors(
        include_url=False,
        include_context=False,
        include_input=False,
    )
    sanitized_items: list[JsonValue] = []
    for err in raw_errors:
        sanitized_loc: list[JsonValue] = []
        for part in err.get("loc", ()):
            if isinstance(part, int):
                sanitized_loc.append(str(part))
            elif (
                isinstance(part, str)
                and allowed_fields is not None
                and part in allowed_fields
            ):
                sanitized_loc.append(part)
            else:
                sanitized_loc.append("<redacted_field>")
        sanitized_items.append(
            {
                "type": str(err["type"]),
                "loc": sanitized_loc,
            }
        )
    return {
        "error_count": exc.error_count(),
        "validation_errors": sanitized_items,
    }


class RegistryError(Exception):
    """Base exception for all registry domain errors."""

    error_code: ErrorCode = ErrorCode.VALIDATION_ERROR
    reason: str = "REGISTRY_ERROR"

    def __init__(
        self,
        message: str,
        *,
        error_code: ErrorCode | None = None,
        reason: str | None = None,
        agent_id: str | None = None,
        details: dict[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if error_code is not None:
            self.error_code = error_code
        if reason is not None:
            self.reason = reason
        self.agent_id = agent_id
        self.details = dict(details) if details is not None else {}

    def to_error_response(self) -> ErrorResponse:
        """Convert this exception into a safe, structured ErrorResponse."""
        safe_agent_id = (
            self.agent_id.strip()
            if isinstance(self.agent_id, str) and self.agent_id.strip()
            else None
        )
        payload_details: dict[str, JsonValue] = {"reason": self.reason, **self.details}
        return ErrorResponse(
            error_code=self.error_code,
            message=self.message,
            agent_id=safe_agent_id,
            retryable=False,
            details=payload_details,
        )


class InvalidAgentError(RegistryError):
    """Raised when an AgentDefinition fails validation or is malformed."""

    error_code = ErrorCode.VALIDATION_ERROR
    reason = "INVALID_AGENT"


class DuplicateAgentError(RegistryError):
    """Raised when attempting to register an agent_id that already exists."""

    error_code = ErrorCode.VALIDATION_ERROR
    reason = "DUPLICATE_AGENT"


class AgentNotFoundError(RegistryError):
    """Raised when a requested agent_id is not present in the AgentRegistry."""

    error_code = ErrorCode.AGENT_NOT_FOUND
    reason = "AGENT_NOT_FOUND"


class InvalidPlanError(RegistryError):
    """Raised when an ExecutionPlan fails structural or registry validation."""

    error_code = ErrorCode.INVALID_PLAN
    reason = "INVALID_PLAN"


class CrossServiceAgentError(InvalidPlanError):
    """Raised when a plan step references an agent belonging to a different service."""

    error_code = ErrorCode.INVALID_PLAN
    reason = "CROSS_SERVICE_AGENT"


class DuplicatePlanError(RegistryError):
    """Raised when attempting to register a plan_id that already exists."""

    error_code = ErrorCode.INVALID_PLAN
    reason = "DUPLICATE_PLAN"


class PlanNotFoundError(RegistryError):
    """Raised when a requested plan_id is not present in the PlanRegistry."""

    error_code = ErrorCode.INVALID_PLAN
    reason = "PLAN_NOT_FOUND"
