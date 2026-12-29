"""Configurable execution, retry, timeout, and resource budget limits per run."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExecutionPolicy(BaseModel):
    """Per-run execution policy governing timeouts, retries, and resource budgets.

    Defaults are calibrated for local development and the academic MVP:
    - ``timeout_seconds`` (30.0 s): max duration of one agent attempt.
    - ``run_timeout_seconds`` (300.0 s): max total wall-clock duration of a run.
    - ``max_retries`` (2): additional attempts after an initial retryable failure.
    - ``retry_delay_seconds`` (0.1 s): fixed wait before retrying a failed attempt.
    - ``max_llm_calls`` (30): covers up to 22-batch PDF analysis or multi-stage plans.
    - ``max_tokens`` (100_000): bounds total prompt + completion tokens per run.
    - ``max_cost_usd`` (None): optional financial cap in USD (requires known pricing).
    - ``max_tool_calls`` (30): bounds external/tracked tool invocations per run.
    - ``strict_budget`` (True): blocks calls conservatively when usage/pricing is missing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    timeout_seconds: float = Field(default=30.0, gt=0)
    run_timeout_seconds: float | None = Field(default=300.0, gt=0)
    max_retries: int = Field(default=2, ge=0)
    retry_delay_seconds: float = Field(default=0.1, ge=0)
    max_llm_calls: int | None = Field(default=30, ge=0)
    max_tokens: int | None = Field(default=100_000, ge=0)
    max_cost_usd: float | None = Field(default=None, ge=0.0)
    max_tool_calls: int | None = Field(default=30, ge=0)
    strict_budget: bool = Field(default=True)

    @model_validator(mode="after")
    def validate_coherence(self) -> "ExecutionPolicy":
        """Reject explicitly incoherent timeout combinations."""
        if (
            self.run_timeout_seconds is not None
            and "run_timeout_seconds" in self.model_fields_set
            and "timeout_seconds" in self.model_fields_set
            and self.run_timeout_seconds < self.timeout_seconds
        ):
            raise ValueError(
                "run_timeout_seconds must be greater than or equal to timeout_seconds."
            )
        return self
