"""Configurable limits for individual agent attempts."""

from pydantic import BaseModel, ConfigDict, Field


class ExecutionPolicy(BaseModel):
    """Retries are additional attempts after the first, with a fixed delay."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    timeout_seconds: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=2, ge=0)
    retry_delay_seconds: float = Field(default=0.1, ge=0)
