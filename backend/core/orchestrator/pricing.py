"""Configurable provider/model pricing catalogue and cost estimation helpers.

All LLM prices are expressed in USD per 1,000,000 tokens (explicit units).
Missing pricing returns ``cost_known=False`` and ``estimated_cost_usd=None``;
unknown pricing is never coerced to zero.
"""

import json
import math
import os
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field


class ModelPricing(BaseModel):
    """Token pricing for a specific provider and model in USD per 1M tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    input_price_per_million_usd: float = Field(ge=0.0)
    output_price_per_million_usd: float = Field(ge=0.0)
    source: str = Field(min_length=1)
    verified_at: str | None = None
    is_synthetic: bool = False

    def calculate_cost_usd(self, prompt_tokens: int, completion_tokens: int) -> float:
        """Compute estimated USD cost from prompt and completion token counts."""
        if prompt_tokens < 0 or completion_tokens < 0:
            raise ValueError("Token counts must be non-negative.")
        cost = (
            (prompt_tokens / 1_000_000.0) * self.input_price_per_million_usd
            + (completion_tokens / 1_000_000.0) * self.output_price_per_million_usd
        )
        if not math.isfinite(cost):
            raise ValueError("Computed cost must be finite.")
        return cost


class ToolPricing(BaseModel):
    """Optional per-call pricing for external tools in USD."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    tool_name: str = Field(min_length=1)
    price_per_call_usd: float = Field(ge=0.0)
    source: str = Field(min_length=1)
    verified_at: str | None = None
    is_synthetic: bool = False


@dataclass(frozen=True)
class CostEstimate:
    """Result of a cost estimation lookup distinguishing known vs unknown pricing."""

    estimated_cost_usd: float | None
    cost_known: bool
    is_synthetic: bool
    is_mock: bool
    pricing_source: str | None = None
    reason: str | None = None


# Official OpenAI API standard pricing verified from openai.com on 2026-12-29.
VERIFIED_DEFAULT_LLM_PRICING: tuple[ModelPricing, ...] = (
    ModelPricing(
        provider="groq",
        model="openai/gpt-oss-120b",
        input_price_per_million_usd=0.33,
        output_price_per_million_usd=0.71,
        source="https://console.groq.com/docs/model/openai/gpt-oss-120b",
    ),
    ModelPricing(
        provider="groq",
        model="openai/gpt-oss-20b",
        input_price_per_million_usd=0.17,
        output_price_per_million_usd=0.36,
        source="https://console.groq.com/docs/model/openai/gpt-oss-20b",
    ),
    ModelPricing(
        provider="openai",
        model="gpt-4o-mini",
        input_price_per_million_usd=0.15,
        output_price_per_million_usd=0.60,
        source="https://openai.com/api/pricing/",
        verified_at="2026-12-29",
        is_synthetic=False,
    ),
)


class PricingCatalog:
    """Lookup table for LLM and external tool unit rates."""

    def __init__(
        self,
        *,
        models: tuple[ModelPricing, ...] | list[ModelPricing] = VERIFIED_DEFAULT_LLM_PRICING,
        tools: tuple[ToolPricing, ...] | list[ToolPricing] = (),
    ) -> None:
        self._models: dict[tuple[str, str], ModelPricing] = {}
        self._by_model_only: dict[str, ModelPricing] = {}
        for item in models:
            key = (item.provider.strip().lower(), item.model.strip())
            self._models[key] = item
            self._by_model_only.setdefault(item.model.strip(), item)
        self._tools: dict[str, ToolPricing] = {
            item.tool_name.strip().lower(): item for item in tools
        }

    @classmethod
    def empty(cls) -> "PricingCatalog":
        """Return an empty catalogue where all costs are unknown unless configured."""
        return cls(models=(), tools=())

    @classmethod
    def synthetic_test_catalog(
        cls,
        *,
        provider: str = "mock",
        model: str = "mock-llm-v1",
        input_price_per_million_usd: float = 1.0,
        output_price_per_million_usd: float = 2.0,
        tool_prices: dict[str, float] | None = None,
    ) -> "PricingCatalog":
        """Build a clearly labeled synthetic pricing catalogue for tests and demos."""
        models = [
            *VERIFIED_DEFAULT_LLM_PRICING,
            ModelPricing(
                provider=provider,
                model=model,
                input_price_per_million_usd=input_price_per_million_usd,
                output_price_per_million_usd=output_price_per_million_usd,
                source="synthetic_test_rate",
                verified_at=None,
                is_synthetic=True,
            ),
        ]
        tools = [
            ToolPricing(
                tool_name=name,
                price_per_call_usd=price,
                source="synthetic_test_rate",
                is_synthetic=True,
            )
            for name, price in (tool_prices or {}).items()
        ]
        return cls(models=models, tools=tools)

    @classmethod
    def from_env(cls) -> "PricingCatalog":
        """Load verified defaults and optional JSON overrides from environment variables."""
        models = list(VERIFIED_DEFAULT_LLM_PRICING)
        tools: list[ToolPricing] = []

        raw_llm = os.getenv("MASE_LLM_PRICING_JSON", "").strip()
        if raw_llm:
            parsed = json.loads(raw_llm)
            if not isinstance(parsed, list):
                raise ValueError("MASE_LLM_PRICING_JSON must be a JSON array.")
            models.extend(ModelPricing.model_validate(item) for item in parsed)

        raw_tools = os.getenv("MASE_TOOL_PRICING_JSON", "").strip()
        if raw_tools:
            parsed_tools = json.loads(raw_tools)
            if not isinstance(parsed_tools, list):
                raise ValueError("MASE_TOOL_PRICING_JSON must be a JSON array.")
            tools.extend(ToolPricing.model_validate(item) for item in parsed_tools)

        return cls(models=models, tools=tools)

    def lookup_llm(self, provider: str | None, model: str | None) -> ModelPricing | None:
        """Return matching ModelPricing or None when pricing is unavailable."""
        if not model:
            return None
        clean_model = model.strip()
        if provider:
            match = self._models.get((provider.strip().lower(), clean_model))
            if match is not None:
                return match
        if provider and provider.strip().lower() == "mock":
            # Never fall back to real provider prices for mock models unless explicitly priced.
            return None
        return self._by_model_only.get(clean_model)

    def estimate_llm_cost(
        self,
        *,
        provider: str | None,
        model: str | None,
        prompt_tokens: int | None,
        completion_tokens: int | None,
    ) -> CostEstimate:
        """Estimate LLM call cost without fabricating zero for unknown rates or usage."""
        is_mock = (provider or "").strip().lower() == "mock"
        if prompt_tokens is None or completion_tokens is None:
            return CostEstimate(
                estimated_cost_usd=None,
                cost_known=False,
                is_synthetic=False,
                is_mock=is_mock,
                reason="missing_token_usage",
            )
        pricing = self.lookup_llm(provider, model)
        if pricing is None:
            return CostEstimate(
                estimated_cost_usd=None,
                cost_known=False,
                is_synthetic=False,
                is_mock=is_mock,
                reason="not_applicable_mock" if is_mock else "missing_pricing",
            )
        return CostEstimate(
            estimated_cost_usd=pricing.calculate_cost_usd(prompt_tokens, completion_tokens),
            cost_known=True,
            is_synthetic=pricing.is_synthetic,
            is_mock=is_mock,
            pricing_source=pricing.source,
        )

    def estimate_tool_cost(self, tool_name: str, count: int = 1) -> CostEstimate:
        """Estimate external tool cost when configured; return unknown otherwise."""
        if count < 0:
            raise ValueError("Tool count must be non-negative.")
        pricing = self._tools.get(tool_name.strip().lower())
        if pricing is None:
            return CostEstimate(
                estimated_cost_usd=None,
                cost_known=False,
                is_synthetic=False,
                is_mock=False,
                reason="missing_tool_pricing",
            )
        return CostEstimate(
            estimated_cost_usd=pricing.price_per_call_usd * count,
            cost_known=True,
            is_synthetic=pricing.is_synthetic,
            is_mock=False,
            pricing_source=pricing.source,
        )
