"""Shared enumerations, string constraints, and UTC timestamp utilities for MASE V2 contracts."""

from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from pydantic import AfterValidator, StringConstraints


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def _ensure_utc_datetime(value: datetime) -> datetime:
    """Validate that a datetime is timezone-aware and normalize it to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware.")
    return value.astimezone(timezone.utc)


UtcDatetime = Annotated[datetime, AfterValidator(_ensure_utc_datetime)]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ServiceType(str, Enum):
    """Supported user-facing MASE V2 services."""

    BRAINSTORM = "brainstorm"
    RESEARCH = "research"
    DOCUMENT_ANALYZER = "document_analyzer"


class RunStatus(str, Enum):
    """Lifecycle states for an isolated execution run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentExecutionStatus(str, Enum):
    """Outcome status of an individual agent step execution."""

    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class MessageType(str, Enum):
    """Standardized message types exchanged over the Message Bus."""

    TASK_REQUEST = "task.request"
    TASK_RESULT = "task.result"
    CRITIQUE = "critique"
    REFINEMENT = "refinement"
    VERIFICATION = "verification"
    ERROR = "error"
    SYSTEM = "system"


class EventType(str, Enum):
    """Typed lifecycle, agent, message, and tool event identifiers."""

    RUN_CREATED = "run.created"
    RUN_STARTED = "run.started"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"
    PLAN_SELECTED = "plan.selected"
    AGENT_STARTED = "agent.started"
    AGENT_COMPLETED = "agent.completed"
    AGENT_FAILED = "agent.failed"
    MESSAGE_SENT = "message.sent"
    TOOL_CALLED = "tool.called"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"


class ErrorCode(str, Enum):
    """Standardized, non-sensitive error codes across MASE V2."""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    INVALID_PLAN = "INVALID_PLAN"
    INVALID_STATE_TRANSITION = "INVALID_STATE_TRANSITION"
    AGENT_NOT_FOUND = "AGENT_NOT_FOUND"
    AGENT_EXECUTION_FAILED = "AGENT_EXECUTION_FAILED"
    TOOL_EXECUTION_FAILED = "TOOL_EXECUTION_FAILED"
    LLM_PROVIDER_ERROR = "LLM_PROVIDER_ERROR"
    TIMEOUT_ERROR = "TIMEOUT_ERROR"
    GLOBAL_TIMEOUT_ERROR = "GLOBAL_TIMEOUT_ERROR"
    RATE_LIMIT_ERROR = "RATE_LIMIT_ERROR"
    LLM_CALL_LIMIT_EXCEEDED = "LLM_CALL_LIMIT_EXCEEDED"
    TOKEN_BUDGET_EXCEEDED = "TOKEN_BUDGET_EXCEEDED"
    COST_BUDGET_EXCEEDED = "COST_BUDGET_EXCEEDED"
    TOOL_CALL_LIMIT_EXCEEDED = "TOOL_CALL_LIMIT_EXCEEDED"
    SEARCH_CONFIGURATION_ERROR = "SEARCH_CONFIGURATION_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"
