import asyncio

import pytest

from backend.adapters.llm import LLMAdapterError, MockLLMAdapter
from backend.core.orchestrator import ExecutionPolicy
from backend.services.brainstorm import BrainstormService


def execute(prompt, *, client=None, plan_id=None, **limits):
    client = client or MockLLMAdapter()
    service = BrainstormService(llm=client, hybrid=True)
    result = asyncio.run(service.run(prompt, plan_id=plan_id, policy=ExecutionPolicy(**limits)))
    assert result.run_state.status == "completed", result.run_state.errors
    event = result.trace[1].payload
    assert event.plan_id == result.run_state.plan_id == result.execution_summary.plan_id
    assert result.execution_summary.llm_calls == len(client.calls)
    return event, [r.metadata["agent_id"] for r in client.calls]


@pytest.mark.parametrize("prompt,count", [
    ("Quick ideas for a campus podcast", 1),
    ("Compare two services with pros and cons", 1),
    ("Analyse les risques et la faisabilité d’un projet", 4),
    ("Design a kiosk with a feasibility study", 4),
])
def test_clear_rules(prompt, count):
    event, roles = execute(prompt)
    assert event.routing.source == "rules"
    assert event.step_count == len(roles) == count
    assert "brainstorm.router" not in roles


@pytest.mark.parametrize("prompt,signal", [
    ("Donne deux noms sans étude de faisabilité", "negation"),
    ("Quickly prepare a risk analysis", "conflict"),
    ("Give quick startup ideas with a detailed feasibility analysis", "conflict"),
    ("Titles for a book about trade-offs", "topic"),
    ("Budget for a school project", "unmatched"),
])
def test_uncertain_requests_use_validated_model(prompt, signal):
    llm = MockLLMAdapter(responses={"brainstorm.router": {"level": "advanced"}})
    event, roles = execute(prompt, client=llm)
    assert event.routing.source == "llm" and event.routing.signal == signal
    assert event.routing.strategy == "multi" and event.step_count == 4
    assert roles[0] == "brainstorm.router" and len(roles) == 5


@pytest.mark.parametrize("client", [
    MockLLMAdapter(responses={"brainstorm.router": {"level": "document.standard.v1"}}),
    MockLLMAdapter(errors={"brainstorm.router": LLMAdapterError("private error", consumption_possible=False)}),
])
def test_invalid_or_unavailable_model_falls_back(client):
    event, roles = execute("Suggest a project", client=client)
    assert roles == ["brainstorm.router", "brainstorm.direct"]
    assert event.routing.fallback == "unavailable"
    assert "private" not in event.model_dump_json()


def test_budget_and_explicit_plans():
    for prompt in ("Suggest something", "Perform a feasibility study"):
        event, roles = execute(prompt, max_llm_calls=1)
        assert roles == ["brainstorm.direct"]
        assert event.routing.fallback == "budget"
    llm = MockLLMAdapter(responses={"brainstorm.router": {"level": "advanced"}})
    event, roles = execute("Design a garden", client=llm, max_llm_calls=4)
    assert roles == ["brainstorm.router", "brainstorm.direct"]
    assert event.routing.fallback == "budget"
    event, roles = execute("Quick ideas", plan_id="brainstorm.standard.v1")
    assert event.routing is None and len(roles) == 3


def test_unknown_classifier_usage_preserves_strict_budget():
    llm = MockLLMAdapter(errors={"brainstorm.router": LLMAdapterError("unknown consumption")})
    result = asyncio.run(BrainstormService(llm=llm, hybrid=True).run("Suggest a project"))
    assert result.run_state.status == "failed"
    assert result.run_state.errors[0].error_code == "TOKEN_BUDGET_EXCEEDED"
    assert len(llm.calls) == 1


def test_classification_respects_global_deadline():
    class SlowClassifier(MockLLMAdapter):
        async def generate(self, request):
            await asyncio.sleep(1)
            return await super().generate(request)

    policy = ExecutionPolicy(timeout_seconds=0.05, run_timeout_seconds=0.05)
    result = asyncio.run(BrainstormService(llm=SlowClassifier(), hybrid=True, policy=policy).run("Suggest something"))
    assert result.run_state.errors[0].error_code == "GLOBAL_TIMEOUT_ERROR"
    assert result.execution_summary.llm_calls == 1
