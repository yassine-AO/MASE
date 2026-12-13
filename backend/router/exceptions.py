"""Domain exceptions for the MASE V2 deterministic RuleRouter."""

from pydantic import JsonValue

from backend.schemas.enums import ErrorCode
from backend.schemas.errors import ErrorResponse


class RouterError(Exception):
    """Base exception for all routing domain errors."""

    error_code: ErrorCode = ErrorCode.VALIDATION_ERROR
    reason: str = "ROUTER_ERROR"

    def __init__(
        self,
        message: str,
        *,
        error_code: ErrorCode | None = None,
        reason: str | None = None,
        details: dict[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if error_code is not None:
            self.error_code = error_code
        if reason is not None:
            self.reason = reason
        self.details = dict(details) if details is not None else {}

    def to_error_response(self) -> ErrorResponse:
        """Convert this exception into a safe, structured ErrorResponse."""
        payload_details: dict[str, JsonValue] = {"reason": self.reason, **self.details}
        return ErrorResponse(
            error_code=self.error_code,
            message=self.message,
            retryable=False,
            details=payload_details,
        )


class InvalidRoutingInputError(RouterError):
    """Raised when the router receives an invalid prompt or invalid argument type."""

    error_code = ErrorCode.VALIDATION_ERROR
    reason = "INVALID_INPUT"


class UnknownServiceError(RouterError):
    """Raised when the requested service string does not match any ServiceType."""

    error_code = ErrorCode.VALIDATION_ERROR
    reason = "UNKNOWN_SERVICE"


class ServiceUnavailableError(RouterError):
    """Raised when a recognized ServiceType has no active routing policy."""

    error_code = ErrorCode.VALIDATION_ERROR
    reason = "SERVICE_UNAVAILABLE"


class RoutingConfigurationError(RouterError):
    """Raised when the routing policy references a missing or inconsistent plan."""

    error_code = ErrorCode.INVALID_PLAN
    reason = "ROUTING_CATALOG_MISCONFIGURATION"
