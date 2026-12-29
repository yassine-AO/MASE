"""Unit tests for ExecutionPolicy, RunBudgetTracker, cost tracking, timeouts, and concurrency."""

import asyncio
import json
import math
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from backend.adapters.llm import (
    BaseLLMAdapter,
    LLMAdapterError,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    MockLLMAdapter,
    OpenAICompatibleLLMAdapter,
)
from backend.agents import BaseAgent
from backend.core.message_bus import EventStream
from backend.core.orchestrator import (
    AgentResolver,
    BudgetExceededError,
    ExecutionPolicy,
    ModelPricing,
    Orchestrator,
    PricingCatalog,
    RunBudgetTracker,
    ToolPricing,
)
from backend.core.registry import build_mvp_catalog
from backend.router import RuleRouter
from backend.schemas import events
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult, ExecutionMetrics
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, EventType, RunStatus, ServiceType
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import ToolCalledPayload, ToolCompletedPayload
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from backend.schemas.run import RunState
from backend.services.brainstorm import BrainstormService


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


# --- A. Configuration & Policy Validation ---


def test_execution_policy_defaults_and_valid_custom_values():
    default = ExecutionPolicy()
    assert default.timeout_seconds == 30.0
    assert default.run_timeout_seconds == 300.0
    assert default.max_retries == 2
    assert default.retry_delay_seconds == 0.1
    assert default.max_llm_calls == 30
    assert default.max_tokens == 100_000
    assert default.max_cost_usd is None
    assert default.max_tool_calls == 30
    assert default.strict_budget is True

    zero_caps = ExecutionPolicy(
        timeout_seconds=0.5,
        run_timeout_seconds=1.0,
        max_retries=0,
        retry_delay_seconds=0.0,
        max_llm_calls=0,
        max_tokens=0,
        max_cost_usd=0.0,
        max_tool_calls=0,
        strict_budget=False,
    )
    assert zero_caps.max_llm_calls == 0
    assert zero_caps.max_tokens == 0
    assert zero_caps.max_cost_usd == 0.0
    assert zero_caps.max_tool_calls == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_seconds": 0},
        {"timeout_seconds": -1.0},
        {"timeout_seconds": math.inf},
        {"timeout_seconds": math.nan},
        {"run_timeout_seconds": 0},
        {"run_timeout_seconds": -5.0},
        {"run_timeout_seconds": math.inf},
        {"run_timeout_seconds": math.nan},
        {"max_retries": -1},
        {"max_retries": True},
        {"retry_delay_seconds": -0.1},
        {"retry_delay_seconds": math.nan},
        {"max_llm_calls": -1},
        {"max_llm_calls": False},
        {"max_tokens": -100},
        {"max_tokens": True},
        {"max_cost_usd": -0.01},
        {"max_cost_usd": math.inf},
        {"max_cost_usd": math.nan},
        {"max_tool_calls": -1},
        {"timeout_seconds": 20.0, "run_timeout_seconds": 10.0},
        {"unknown_limit": 10},
    ],
)
def test_execution_policy_rejects_invalid_and_incoherent_configs(kwargs):
    with pytest.raises((ValidationError, ValueError)):
        ExecutionPolicy(**kwargs)


# --- B. Pricing & Cost Tracking ---


def test_pricing_formula_and_unknown_cost_behavior():
    pricing = PricingCatalog.synthetic_test_catalog(
        provider="mock",
        model="mock-llm-v1",
        input_price_per_million_usd=2.0,
        output_price_per_million_usd=4.0,
        tool_prices={"tavily_search": 0.005},
    )
    est = pricing.estimate_llm_cost(
        provider="mock",
        model="mock-llm-v1",
        prompt_tokens=1_000,
        completion_tokens=500,
    )
    assert est.cost_known is True
    assert est.is_synthetic is True
    assert est.is_mock is True
    expected = (1_000 / 1_000_000.0) * 2.0 + (500 / 1_000_000.0) * 4.0
    assert est.estimated_cost_usd == pytest.approx(expected)

    # Default catalog does NOT assign artificial zero cost to mock or unknown models.
    default_catalog = PricingCatalog()
    mock_est = default_catalog.estimate_llm_cost(
        provider="mock",
        model="mock-llm-v1",
        prompt_tokens=100,
        completion_tokens=50,
    )
    assert mock_est.cost_known is False
    assert mock_est.estimated_cost_usd is None
    assert mock_est.is_mock is True

    unknown_est = default_catalog.estimate_llm_cost(
        provider="custom",
        model="unknown-model-x",
        prompt_tokens=100,
        completion_tokens=50,
    )
    assert unknown_est.cost_known is False
    assert unknown_est.estimated_cost_usd is None

    # Verified OpenAI gpt-4o-mini rate (verified 2026-12-29: $0.15/1M in, $0.60/1M out).
    verified_est = default_catalog.estimate_llm_cost(
        provider="openai",
        model="gpt-4o-mini",
        prompt_tokens=2_000,
        completion_tokens=1_000,
    )
    assert verified_est.cost_known is True
    assert verified_est.is_synthetic is False
    assert verified_est.estimated_cost_usd == pytest.approx(0.0003 + 0.0006)

    # Unpriced tool is unknown (never declared free).
    assert default_catalog.estimate_tool_cost("tavily_search", 1).estimated_cost_usd is None
    assert pricing.estimate_tool_cost("tavily_search", 2).estimated_cost_usd == pytest.approx(0.01)


# --- C. Budgets: Calls, Tokens, Cost, Retries, Multi-call Agent ---


class _ScriptedLLM(BaseLLMAdapter):
    provider = "synthetic"
    model = "synthetic-model"

    def __init__(self, *, prompt_tokens=20, completion_tokens=10, omit_usage=False, fail_first=0):
        self.calls: list[LLMRequest] = []
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.omit_usage = omit_usage
        self.fail_first = fail_first

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        if len(self.calls) <= self.fail_first:
            raise LLMAdapterError("transient", error_code=ErrorCode.RATE_LIMIT_ERROR, retryable=True)
        usage = (
            None
            if self.omit_usage
            else LLMUsage(
                prompt_tokens=self.prompt_tokens,
                completion_tokens=self.completion_tokens,
                total_tokens=self.prompt_tokens + self.completion_tokens,
            )
        )
        return LLMResponse(
            content='{"ok": true}',
            model="synthetic-model",
            provider="synthetic",
            usage=usage,
            latency_ms=2.0,
        )


class _MultiCallAgent(BaseAgent):
    def __init__(self, definition: AgentDefinition, llm: BaseLLMAdapter, *, num_calls: int, max_tokens: int | None = None):
        self._definition = definition
        self.llm = llm
        self.num_calls = num_calls
        self.max_tokens = max_tokens

    @property
    def definition(self) -> AgentDefinition:
        return self._definition

    async def execute(self, context: AgentContext) -> AgentResult:
        try:
            for _ in range(self.num_calls):
                await self.llm.generate(
                    LLMRequest(
                        messages=[LLMMessage(role="user", content="12345678")],
                        max_tokens=self.max_tokens,
                        metadata={"agent_id": self.agent_id},
                    )
                )
            return AgentResult(
                agent_id=self.agent_id,
                step_id=context.step_id,
                output={"calls": self.num_calls},
                status=AgentExecutionStatus.SUCCESS,
            )
        except LLMAdapterError as exc:
            return AgentResult(
                agent_id=self.agent_id,
                step_id=context.step_id,
                status=AgentExecutionStatus.FAILED,
                error=ErrorResponse(
                    error_code=exc.error_code,
                    message=str(exc),
                    run_id=context.run_id,
                    step_id=context.step_id,
                    agent_id=self.agent_id,
                    retryable=exc.retryable,
                    details=exc.details,
                ),
            )


def _single_step_orchestrator(agent_cls, llm, *, policy, pricing=None, **agent_kwargs):
    catalog = build_mvp_catalog()
    defn = catalog.agent_registry.get("brainstorm.generator")
    resolver = AgentResolver(catalog.agent_registry)
    resolver.register(agent_cls(defn, llm, **agent_kwargs))
    plan = ExecutionPlan(
        plan_id="test.single.v1",
        service=ServiceType.BRAINSTORM,
        steps=[ExecutionStep(step_id="generate", agent_id="brainstorm.generator")],
        final_step_id="generate",
    )
    state = RunState(service=ServiceType.BRAINSTORM, user_input="Budget test")
    stream = EventStream(state.run_id)
    orch = Orchestrator(resolver, policy=policy, pricing=pricing)
    return orch, state, plan, stream


def test_max_llm_calls_exact_match_vs_exceeded_and_multi_call_agent():
    llm_ok = _ScriptedLLM()
    orch, state, plan, stream = _single_step_orchestrator(
        _MultiCallAgent, llm_ok, policy=ExecutionPolicy(max_llm_calls=3), num_calls=3
    )
    res_ok = _run(orch.execute(state, plan, stream=stream))
    assert res_ok.status == RunStatus.COMPLETED
    assert len(llm_ok.calls) == 3
    assert stream.execution_summary is not None
    assert stream.execution_summary.llm_calls == 3
    assert stream.execution_summary.budget.remaining_llm_calls == 0

    llm_over = _ScriptedLLM()
    orch2, state2, plan2, stream2 = _single_step_orchestrator(
        _MultiCallAgent, llm_over, policy=ExecutionPolicy(max_llm_calls=2), num_calls=3
    )
    res_over = _run(orch2.execute(state2, plan2, stream=stream2))
    assert res_over.status == RunStatus.FAILED
    assert res_over.errors[0].error_code == ErrorCode.LLM_CALL_LIMIT_EXCEEDED
    assert not res_over.errors[0].retryable
    assert len(llm_over.calls) == 2
    assert stream2.execution_summary is not None
    assert stream2.execution_summary.llm_calls_blocked == 1


def test_retries_cannot_bypass_llm_call_budget():
    llm = _ScriptedLLM(fail_first=5)
    service = BrainstormService(
        llm=MockLLMAdapter(
            responses={
                "brainstorm.generator": lambda _r: (_ for _ in ()).throw(
                    LLMAdapterError("rate limit", error_code=ErrorCode.RATE_LIMIT_ERROR, retryable=True)
                )
            }
        ),
        policy=ExecutionPolicy(max_retries=5, retry_delay_seconds=0.0, max_llm_calls=2),
    )
    res = _run(service.run("Simple ideas"))
    assert res.run_state.status == RunStatus.FAILED
    assert res.run_state.errors[0].error_code == ErrorCode.LLM_CALL_LIMIT_EXCEEDED
    assert res.execution_summary is not None
    assert res.execution_summary.llm_calls == 2
    assert res.execution_summary.llm_calls_blocked == 1
    assert len(res.execution_summary.attempts) == 3


def test_token_budget_exact_exceeded_clamped_and_missing_usage():
    # Exact match: 2 calls * 30 tokens = 60 == max_tokens(60)
    llm_exact = _ScriptedLLM(prompt_tokens=20, completion_tokens=10)
    orch, state, plan, stream = _single_step_orchestrator(
        _MultiCallAgent, llm_exact, policy=ExecutionPolicy(max_tokens=60), num_calls=2
    )
    res = _run(orch.execute(state, plan, stream=stream))
    assert res.status == RunStatus.COMPLETED
    assert stream.execution_summary.total_tokens == 60
    assert stream.execution_summary.budget.remaining_tokens == 0

    # Clamping request.max_tokens to remaining room before 2nd call
    llm_clamp = _ScriptedLLM(prompt_tokens=20, completion_tokens=10)
    orch_c, state_c, plan_c, stream_c = _single_step_orchestrator(
        _MultiCallAgent,
        llm_clamp,
        policy=ExecutionPolicy(max_tokens=50),
        num_calls=2,
        max_tokens=40,
    )
    res_c = _run(orch_c.execute(state_c, plan_c, stream=stream_c))
    assert res_c.status == RunStatus.FAILED  # 30 + 30 = 60 > 50 after post-call reconciliation
    assert res_c.errors[0].error_code == ErrorCode.TOKEN_BUDGET_EXCEEDED
    assert llm_clamp.calls[1].max_tokens == 18  # 50 - 30 - 2(est_prompt) == 18

    # Missing usage in strict_budget=True blocks 2nd call
    llm_missing_strict = _ScriptedLLM(omit_usage=True)
    orch_ms, state_ms, plan_ms, stream_ms = _single_step_orchestrator(
        _MultiCallAgent, llm_missing_strict, policy=ExecutionPolicy(max_tokens=500, strict_budget=True), num_calls=2
    )
    res_ms = _run(orch_ms.execute(state_ms, plan_ms, stream=stream_ms))
    assert res_ms.status == RunStatus.FAILED
    assert res_ms.errors[0].error_code == ErrorCode.TOKEN_BUDGET_EXCEEDED
    assert res_ms.errors[0].details["reason"] == "unknown_provider_usage"
    assert len(llm_missing_strict.calls) == 1

    # Missing usage in strict_budget=False falls back to estimated tokens
    llm_missing_lenient = _ScriptedLLM(omit_usage=True)
    orch_ml, state_ml, plan_ml, stream_ml = _single_step_orchestrator(
        _MultiCallAgent, llm_missing_lenient, policy=ExecutionPolicy(max_tokens=500, strict_budget=False), num_calls=2
    )
    res_ml = _run(orch_ml.execute(state_ml, plan_ml, stream=stream_ml))
    assert res_ml.status == RunStatus.COMPLETED
    assert stream_ml.execution_summary.usage_reported is False
    assert stream_ml.execution_summary.unknown_usage_calls == 2
    assert stream_ml.execution_summary.estimated_total_tokens > 0


def test_cost_budget_known_synthetic_and_missing_pricing_policy():
    pricing = PricingCatalog.synthetic_test_catalog(
        provider="synthetic",
        model="synthetic-model",
        input_price_per_million_usd=1000.0,  # $0.001 / token
        output_price_per_million_usd=1000.0,
    )
    # Each call: 30 tokens * $0.001 = $0.03
    llm_ok = _ScriptedLLM(prompt_tokens=20, completion_tokens=10)
    orch, state, plan, stream = _single_step_orchestrator(
        _MultiCallAgent,
        llm_ok,
        policy=ExecutionPolicy(max_cost_usd=0.06),
        pricing=pricing,
        num_calls=2,
    )
    res = _run(orch.execute(state, plan, stream=stream))
    assert res.status == RunStatus.COMPLETED
    assert stream.execution_summary.cost_known is True
    assert stream.execution_summary.cost_status == "estimated_synthetic"
    assert stream.execution_summary.estimated_cost_usd == pytest.approx(0.06)

    # Exceeds $0.05 on 2nd call
    llm_over = _ScriptedLLM(prompt_tokens=20, completion_tokens=10)
    orch_o, state_o, plan_o, stream_o = _single_step_orchestrator(
        _MultiCallAgent,
        llm_over,
        policy=ExecutionPolicy(max_cost_usd=0.05),
        pricing=pricing,
        num_calls=2,
    )
    res_o = _run(orch_o.execute(state_o, plan_o, stream=stream_o))
    assert res_o.status == RunStatus.FAILED
    assert res_o.errors[0].error_code == ErrorCode.COST_BUDGET_EXCEEDED

    # Missing pricing blocks conservatively when max_cost_usd is set
    llm_unpriced = _ScriptedLLM()
    orch_u, state_u, plan_u, stream_u = _single_step_orchestrator(
        _MultiCallAgent,
        llm_unpriced,
        policy=ExecutionPolicy(max_cost_usd=1.0),
        pricing=PricingCatalog.empty(),
        num_calls=1,
    )
    res_u = _run(orch_u.execute(state_u, plan_u, stream=stream_u))
    assert res_u.status == RunStatus.FAILED
    assert res_u.errors[0].error_code == ErrorCode.COST_BUDGET_EXCEEDED
    assert res_u.errors[0].details["reason"] == "missing_pricing"
    assert len(llm_unpriced.calls) == 0


def test_tool_call_limit_enforced_via_event_stream():
    class _ToolAgent(BaseAgent):
        def __init__(self, definition, stream: EventStream):
            self._definition = definition
            self.stream = stream

        @property
        def definition(self):
            return self._definition

        async def execute(self, context: AgentContext) -> AgentResult:
            for idx in range(3):
                self.stream.publish(
                    ToolCalledPayload(
                        tool_name="mock_search",
                        agent_id=self.agent_id,
                        step_id=context.step_id,
                        arguments={"i": idx},
                    )
                )
                self.stream.publish(
                    ToolCompletedPayload(
                        tool_name="mock_search",
                        agent_id=self.agent_id,
                        step_id=context.step_id,
                        result={"ok": True},
                    )
                )
            return AgentResult(
                agent_id=self.agent_id,
                step_id=context.step_id,
                output={"done": True},
                status=AgentExecutionStatus.SUCCESS,
            )

    catalog = build_mvp_catalog()
    defn = catalog.agent_registry.get("brainstorm.generator")
    resolver = AgentResolver(catalog.agent_registry)
    state = RunState(service=ServiceType.BRAINSTORM, user_input="Tool limit")
    stream = EventStream(state.run_id)
    resolver.register(_ToolAgent(defn, stream))
    plan = ExecutionPlan(
        plan_id="test.tool.v1",
        service=ServiceType.BRAINSTORM,
        steps=[ExecutionStep(step_id="generate", agent_id="brainstorm.generator")],
        final_step_id="generate",
    )
    orch = Orchestrator(resolver, policy=ExecutionPolicy(max_tool_calls=2))
    res = _run(orch.execute(state, plan, stream=stream))
    assert res.status == RunStatus.FAILED
    assert res.errors[0].error_code == ErrorCode.TOOL_CALL_LIMIT_EXCEEDED
    assert stream.execution_summary.tool_calls == 2
    assert stream.execution_summary.tool_calls_blocked == 1


# --- D. Timeouts & Retry Prevention ---


def test_global_run_timeout_and_retry_prevention():
    class _SlowAdapter(MockLLMAdapter):
        async def generate(self, request):
            await asyncio.sleep(0.15)
            return await super().generate(request)

    service = BrainstormService(
        llm=_SlowAdapter(),
        policy=ExecutionPolicy(timeout_seconds=0.2, run_timeout_seconds=0.2, max_retries=0),
    )
    res = _run(service.run("Critique this slow run"))
    assert res.run_state.status == RunStatus.FAILED
    assert res.run_state.errors[0].error_code == ErrorCode.GLOBAL_TIMEOUT_ERROR
    assert sum(e.event_type == EventType.RUN_FAILED for e in res.trace) == 1

    # Retry prevented when retry_delay_seconds >= remaining global run timeout
    attempts = 0

    def fail_once(_):
        nonlocal attempts
        attempts += 1
        raise LLMAdapterError("retryable", error_code=ErrorCode.RATE_LIMIT_ERROR, retryable=True)

    service_retry = BrainstormService(
        llm=MockLLMAdapter(responses={"brainstorm.generator": fail_once}),
        policy=ExecutionPolicy(
            timeout_seconds=0.2,
            run_timeout_seconds=0.2,
            max_retries=2,
            retry_delay_seconds=1.0,
        ),
    )
    res_retry = _run(service_retry.run("Quick ideas"))
    assert attempts == 1
    assert res_retry.run_state.status == RunStatus.FAILED
    assert res_retry.run_state.errors[0].error_code == ErrorCode.GLOBAL_TIMEOUT_ERROR


# --- E. Metrics Aggregation & Concurrency Isolation ---


def test_metrics_no_double_count_and_parallel_agent_vs_wall_duration():
    class _ParallelSlowMock(MockLLMAdapter):
        async def generate(self, request):
            await asyncio.sleep(0.05)
            return await super().generate(request)

    pricing = PricingCatalog.synthetic_test_catalog(
        provider="mock",
        model="mock-llm-v1",
        input_price_per_million_usd=1.0,
        output_price_per_million_usd=2.0,
    )
    service = BrainstormService(llm=_ParallelSlowMock(), pricing=pricing)
    res = _run(service.run("Étude de faisabilité pour un campus"))
    summary = res.execution_summary
    assert summary is not None
    assert summary.llm_calls == 4
    assert len(summary.by_step) == 4
    assert len(summary.by_agent) == 4
    assert sum(s.llm_calls for s in summary.by_step.values()) == summary.llm_calls
    assert sum(s.total_tokens for s in summary.by_step.values()) == summary.total_tokens
    assert summary.agent_duration_ms >= summary.duration_ms * 0.9
    assert summary.cost_known is True
    assert summary.estimated_cost_usd is not None and summary.estimated_cost_usd > 0


def test_concurrent_runs_have_isolated_budgets_and_single_terminal_event():
    async def exercise():
        service = BrainstormService(llm=MockLLMAdapter())
        limited, unlimited = await asyncio.gather(
            service.run(
                "Topic A",
                policy=ExecutionPolicy(max_llm_calls=1),
            ),
            service.run(
                "Topic B",
                policy=ExecutionPolicy(max_llm_calls=10),
            ),
        )
        assert limited.run_state.status == RunStatus.FAILED
        assert limited.run_state.errors[0].error_code == ErrorCode.LLM_CALL_LIMIT_EXCEEDED
        assert unlimited.run_state.status == RunStatus.COMPLETED
        assert unlimited.execution_summary.llm_calls == 3
        assert sum(
            e.event_type in {EventType.RUN_COMPLETED, EventType.RUN_FAILED, EventType.RUN_CANCELLED}
            for e in limited.trace
        ) == 1
        assert sum(
            e.event_type in {EventType.RUN_COMPLETED, EventType.RUN_FAILED, EventType.RUN_CANCELLED}
            for e in unlimited.trace
        ) == 1

    _run(exercise())


# --- F. Post-Audit Regression Tests (Corrections 1, 2, 3, 4) ---


def test_correction1_unbounded_request_gets_explicit_max_tokens_and_matching_reservation():
    """Audit case: request without max_tokens under tight token + cost budgets."""
    # Case 1a: input=$1/1M, output=$1/1M -> est_prompt=2 ($0.000002), 1 completion token ($0.000001) fits $0.000003
    pricing_equal = PricingCatalog.synthetic_test_catalog(
        provider="openai",
        model="synthetic-tight",
        input_price_per_million_usd=1.0,
        output_price_per_million_usd=1.0,
    )
    policy = ExecutionPolicy(max_tokens=3, max_cost_usd=0.000003, strict_budget=True)
    tracker = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.BRAINSTORM,
        plan_id="test.v1",
        policy=policy,
        pricing=pricing_equal,
    )
    req = LLMRequest(messages=[LLMMessage(role="user", content="12345678")])
    res = _run(tracker.reserve_llm_call(req, provider="openai", model="synthetic-tight"))
    assert res.effective_max_tokens == 1
    assert res.reserved_tokens == 3
    assert res.reserved_cost_usd == pytest.approx(0.000003)

    # Case 1b: input=$1/1M, output=$2/1M -> 1 completion token costs $0.000002, total $0.000004 > $0.000003 => BLOCKED
    pricing_expensive_out = PricingCatalog.synthetic_test_catalog(
        provider="openai",
        model="synthetic-tight",
        input_price_per_million_usd=1.0,
        output_price_per_million_usd=2.0,
    )
    tracker2 = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.BRAINSTORM,
        plan_id="test.v1",
        policy=policy,
        pricing=pricing_expensive_out,
    )
    with pytest.raises(BudgetExceededError) as exc_info:
        _run(tracker2.reserve_llm_call(req, provider="openai", model="synthetic-tight"))
    assert exc_info.value.error_code == ErrorCode.COST_BUDGET_EXCEEDED
    summary2 = tracker2.build_summary(status=RunStatus.FAILED, error_code=exc_info.value.error_code)
    assert summary2.llm_calls == 0
    assert summary2.llm_calls_blocked == 1
    assert summary2.budget.reserved_tokens == 0
    assert summary2.budget.reserved_cost_usd == 0.0


def test_correction1_http_adapter_receives_bounded_max_tokens_when_request_omits_it():
    """Verify actual JSON max_tokens sent to simulated HTTP provider."""
    sent_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            },
        )

    adapter = OpenAICompatibleLLMAdapter(
        api_key="test-key",
        model="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
        transport=httpx.MockTransport(handler),
        provider="openai",
    )
    policy = ExecutionPolicy(max_tokens=10, max_cost_usd=0.000005, strict_budget=True)
    orch, state, plan, stream = _single_step_orchestrator(
        _MultiCallAgent,
        adapter,
        policy=policy,
        pricing=PricingCatalog(),  # verified gpt-4o-mini: $0.15/1M in, $0.60/1M out
        num_calls=1,
        max_tokens=None,
    )
    result = _run(orch.execute(state, plan, stream=stream))
    assert result.status == RunStatus.COMPLETED
    assert len(sent_bodies) == 1
    # min_prompt_cost = 2/1e6 * 0.15 = 3e-7; room = 4.7e-6; affordable = int(4.7 / 0.60) = 7; token room = 8 -> min(8, 7) = 7
    assert sent_bodies[0]["max_tokens"] == 7
    summary = stream.execution_summary
    assert summary is not None
    assert summary.budget.reserved_tokens == 0
    assert summary.budget.reserved_cost_usd == 0.0
    assert summary.total_tokens == 3
    assert summary.cost_known is True


def test_correction2_retries_distinguish_pre_dispatch_vs_post_dispatch_unknown_consumption():
    """Pre-dispatch failures (ConnectError / 429) may retry; post-dispatch (ReadTimeout / 503 / cancel) block in strict mode."""
    # 1. Pre-dispatch ConnectError -> proven zero consumption -> retry succeeds under strict token & cost budgets
    connect_attempts = 0

    def connect_then_ok(request: httpx.Request) -> httpx.Response:
        nonlocal connect_attempts
        connect_attempts += 1
        if connect_attempts == 1:
            raise httpx.ConnectError("refused before dispatch", request=request)
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
        )

    adapter_conn = OpenAICompatibleLLMAdapter(
        api_key="test-key",
        model="gpt-4o-mini",
        transport=httpx.MockTransport(connect_then_ok),
        provider="openai",
    )
    orch1, s1, p1, st1 = _single_step_orchestrator(
        _MultiCallAgent,
        adapter_conn,
        policy=ExecutionPolicy(max_retries=1, retry_delay_seconds=0.0, max_tokens=100, max_cost_usd=0.01, strict_budget=True),
        pricing=PricingCatalog(),
        num_calls=1,
    )
    r1 = _run(orch1.execute(s1, p1, stream=st1))
    assert r1.status == RunStatus.COMPLETED
    assert connect_attempts == 2
    assert st1.execution_summary.llm_calls == 2
    assert st1.execution_summary.llm_calls_failed == 1
    assert st1.execution_summary.unknown_usage_calls == 0
    assert st1.execution_summary.cost_known is True
    assert st1.execution_summary.budget.reserved_tokens == 0
    assert st1.execution_summary.budget.reserved_cost_usd == 0.0

    # 2. Post-dispatch ReadTimeout -> unknown consumption -> strict token budget blocks retry
    read_timeout_attempts = 0

    def read_timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal read_timeout_attempts
        read_timeout_attempts += 1
        raise httpx.ReadTimeout("timed out after dispatch", request=request)

    adapter_rt = OpenAICompatibleLLMAdapter(
        api_key="test-key",
        model="gpt-4o-mini",
        transport=httpx.MockTransport(read_timeout_handler),
        provider="openai",
    )
    orch2, s2, p2, st2 = _single_step_orchestrator(
        _MultiCallAgent,
        adapter_rt,
        policy=ExecutionPolicy(max_retries=2, retry_delay_seconds=0.0, max_tokens=100, strict_budget=True),
        pricing=PricingCatalog(),
        num_calls=1,
    )
    r2 = _run(orch2.execute(s2, p2, stream=st2))
    assert r2.status == RunStatus.FAILED
    assert read_timeout_attempts == 1
    assert st2.execution_summary.unknown_usage_calls == 1
    assert st2.execution_summary.cost_known is False
    assert st2.execution_summary.estimated_cost_usd is None
    assert st2.execution_summary.budget.reserved_tokens == 0

    # 3. Post-dispatch HTTP 503 under strict cost budget (with max_tokens=None) -> blocks retry with COST_BUDGET_EXCEEDED
    class _RetryableBrainstormAdapter(OpenAICompatibleLLMAdapter):
        pass

    server_err_attempts = 0

    def server_503_handler(request: httpx.Request) -> httpx.Response:
        nonlocal server_err_attempts
        server_err_attempts += 1
        return httpx.Response(503, json={"error": {"message": "upstream failure"}})

    adapter_503 = _RetryableBrainstormAdapter(
        api_key="test-key",
        model="gpt-4o-mini",
        transport=httpx.MockTransport(server_503_handler),
        provider="openai",
    )
    svc_503 = BrainstormService(
        llm=adapter_503,
        policy=ExecutionPolicy(
            max_retries=2,
            retry_delay_seconds=0.0,
            max_tokens=None,
            max_cost_usd=0.01,
            strict_budget=True,
        ),
        pricing=PricingCatalog(),
    )
    r3 = _run(svc_503.run("Quick ideas"))
    assert r3.run_state.status == RunStatus.FAILED
    assert r3.run_state.errors[0].error_code == ErrorCode.COST_BUDGET_EXCEEDED
    assert r3.run_state.errors[0].details["reason"] == "unknown_prior_cost"
    assert server_err_attempts == 1
    assert r3.execution_summary.llm_calls == 1
    assert r3.execution_summary.llm_calls_failed == 1
    assert r3.execution_summary.llm_calls_blocked == 1
    assert r3.execution_summary.cost_known is False
    assert r3.execution_summary.estimated_cost_usd is None

    # 4. Cancellation after dispatch releases reservations and blocks subsequent strict call
    tracker = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.BRAINSTORM,
        plan_id="test.v1",
        policy=ExecutionPolicy(max_tokens=100, max_cost_usd=0.01, strict_budget=True),
        pricing=PricingCatalog(),
    )
    req = LLMRequest(messages=[LLMMessage(role="user", content="12345678")], max_tokens=10)
    res = _run(tracker.reserve_llm_call(req, provider="openai", model="gpt-4o-mini"))
    assert tracker.build_summary(status=RunStatus.RUNNING).budget.reserved_tokens == 12
    tracker.reconcile_llm_failure_sync(res, consumption_possible=True)
    snap_after = tracker.build_summary(status=RunStatus.RUNNING)
    assert snap_after.budget.reserved_tokens == 0
    assert snap_after.budget.reserved_cost_usd == 0.0
    assert snap_after.unknown_usage_calls == 1
    with pytest.raises(BudgetExceededError) as blocked:
        _run(tracker.reserve_llm_call(req, provider="openai", model="gpt-4o-mini"))
    assert blocked.value.error_code == ErrorCode.TOKEN_BUDGET_EXCEEDED
    assert blocked.value.reason == "unknown_provider_usage"


def test_correction3_tool_financial_budget_strict_unpriced_free_priced_and_concurrent():
    """Verify strict tool financial budget enforcement and reservation accounting."""
    # 1. Audit case: max_cost_usd=0, strict_budget=True + unpriced tavily_search => BLOCKED, not counted as started
    tracker_unpriced = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.RESEARCH,
        plan_id="research.standard.v1",
        policy=ExecutionPolicy(max_cost_usd=0.0, strict_budget=True),
        pricing=PricingCatalog(),
    )
    with pytest.raises(BudgetExceededError) as exc1:
        tracker_unpriced.check_and_record_tool_call_sync("tavily_search")
    assert exc1.value.error_code == ErrorCode.COST_BUDGET_EXCEEDED
    assert exc1.value.reason == "missing_tool_pricing"
    s1 = tracker_unpriced.build_summary(status=RunStatus.FAILED, error_code=exc1.value.error_code)
    assert s1.tool_calls == 0
    assert s1.tool_calls_blocked == 1
    assert s1.cost_known is False
    assert s1.estimated_cost_usd is None

    # 2. Explicitly free tool (price_per_call_usd=0.0) IS allowed under max_cost_usd=0.0, strict_budget=True
    catalog_tools = PricingCatalog(
        models=PricingCatalog.synthetic_test_catalog(
            provider="openai",
            model="gpt-4o-mini",
            input_price_per_million_usd=1000.0,
            output_price_per_million_usd=1000.0,
        )._models.values(),  # type: ignore[arg-type]
        tools=[
            ToolPricing(tool_name="local_free", price_per_call_usd=0.0, source="explicit_local_free"),
            ToolPricing(tool_name="tavily_paid", price_per_call_usd=0.005, source="synthetic_test_rate", is_synthetic=True),
        ],
    )
    tracker_free = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.RESEARCH,
        plan_id="research.standard.v1",
        policy=ExecutionPolicy(max_cost_usd=0.0, strict_budget=True),
        pricing=catalog_tools,
    )
    tracker_free.check_and_record_tool_call_sync("local_free")
    s_free = tracker_free.build_summary(status=RunStatus.COMPLETED)
    assert s_free.tool_calls == 1
    assert s_free.tool_calls_blocked == 0
    assert s_free.cost_known is True
    assert s_free.estimated_cost_usd == 0.0

    # 3. Priced tool exceeding remaining budget is blocked BEFORE counting
    tracker_over = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.RESEARCH,
        plan_id="research.standard.v1",
        policy=ExecutionPolicy(max_cost_usd=0.004, strict_budget=True),
        pricing=catalog_tools,
    )
    with pytest.raises(BudgetExceededError) as exc_over:
        tracker_over.check_and_record_tool_call_sync("tavily_paid")
    assert exc_over.value.error_code == ErrorCode.COST_BUDGET_EXCEEDED
    s_over = tracker_over.build_summary(status=RunStatus.FAILED, error_code=exc_over.value.error_code)
    assert s_over.tool_calls == 0
    assert s_over.tool_calls_blocked == 1

    # 4. Priced tool compatible with budget succeeds, and concurrent LLM reservation blocks overspend
    tracker_conc = RunBudgetTracker(
        run_id=uuid4(),
        service=ServiceType.RESEARCH,
        plan_id="research.standard.v1",
        policy=ExecutionPolicy(max_cost_usd=0.02, strict_budget=True),
        pricing=catalog_tools,
    )
    # 1st tool call: $0.005 (committed = $0.005)
    tracker_conc.check_and_record_tool_call_sync("tavily_paid")
    # Concurrent in-flight LLM call reserves est_prompt=2 + max_tokens=10 = 12 tokens * $0.001 = $0.012 (total committed+reserved = $0.017)
    req = LLMRequest(messages=[LLMMessage(role="user", content="12345678")], max_tokens=10)
    llm_res = _run(tracker_conc.reserve_llm_call(req, provider="openai", model="gpt-4o-mini"))
    # 2nd tool call ($0.005) would push $0.017 + $0.005 = $0.022 > $0.02 => MUST BE BLOCKED!
    with pytest.raises(BudgetExceededError) as exc_conc:
        tracker_conc.check_and_record_tool_call_sync("tavily_paid")
    assert exc_conc.value.error_code == ErrorCode.COST_BUDGET_EXCEEDED
    tracker_conc.reconcile_llm_failure_sync(llm_res, consumption_possible=False)
    s_conc = tracker_conc.build_summary(status=RunStatus.FAILED, error_code=exc_conc.value.error_code)
    assert s_conc.tool_calls == 1
    assert s_conc.tool_calls_blocked == 1
    assert s_conc.budget.reserved_cost_usd == 0.0
    assert s_conc.estimated_cost_usd == pytest.approx(0.005)


def test_provider_retry_after_cannot_exceed_run_deadline():
    def limited(_):
        raise LLMAdapterError("limited", error_code=ErrorCode.RATE_LIMIT_ERROR,
                              retryable=True, details={"retry_after_seconds": 30})

    service = BrainstormService(
        llm=MockLLMAdapter(responses={"brainstorm.generator": limited}),
        policy=ExecutionPolicy(timeout_seconds=1, run_timeout_seconds=2, retry_delay_seconds=0),
    )
    result = _run(service.run("Ideas"))
    assert result.run_state.errors[0].error_code == ErrorCode.GLOBAL_TIMEOUT_ERROR


def test_groq_list_price_estimates():
    catalog = PricingCatalog()
    for size, cost in (("20b", 0.53), ("120b", 1.04)):
        price = catalog.lookup_llm("groq", f"openai/gpt-oss-{size}")
        assert price.calculate_cost_usd(1_000_000, 1_000_000) == pytest.approx(cost)
