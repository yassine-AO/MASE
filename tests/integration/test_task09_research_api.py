import asyncio
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from backend.adapters.llm import MockLLMAdapter
from backend.adapters.search import MockSearchAdapter, SearchAdapterError
from backend.api.main import create_app
from backend.services.research.service import ResearchService
from tests.integration.test_task06_api import database_url, events_through_terminal, settings

QUESTION = "Quelles sont les différences entre Kafka et RabbitMQ pour la conservation et la relecture ?"


def submit(client, prompt=QUESTION, service="research"):
    response = client.post("/api/v1/runs", json={"prompt": prompt, "service": service})
    assert response.status_code == 202, response.text
    links = response.json()
    assert response.headers["location"] == links["run_url"] and links["status"] == "pending"
    UUID(links["run_id"])
    return links


def test_research_live_stream_concurrency_and_durable_replay(settings, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")
    release = asyncio.Event()

    class GatedSearch(MockSearchAdapter):
        async def search(self, request):
            await release.wait()
            return await super().search(request)

    llm = MockLLMAdapter()
    service = ResearchService(llm, search_factory=lambda _: GatedSearch())
    with TestClient(create_app(settings, research=service)) as client:
        research = submit(client)
        other = submit(client, "Where is Casablanca?")
        with client.websocket_connect(research["events_url"]) as ws:
            prefix = [ws.receive_json() for _ in range(5)]
        assert prefix[-1]["event_type"] == "tool.called"
        assert client.get(research["run_url"]).json()["status"] == "running"
        client.portal.call(release.set)
        with client.websocket_connect(research["events_url"] + "?after=5") as ws:
            events = prefix + events_through_terminal(ws)
        with client.websocket_connect(other["events_url"]) as ws:
            other_events = events_through_terminal(ws)

        assert [event["sequence_number"] for event in events] == list(range(1, len(events) + 1))
        assert {event["run_id"] for event in events} == {research["run_id"]}
        assert {event["run_id"] for event in other_events} == {other["run_id"]}
        assert [item["payload"]["agent_id"] for item in events if item["event_type"] == "agent.completed"] == [
            "research.search", "research.read", "research.verify", "research.synthesize",
        ]
        detail = client.get(research["run_url"]).json()
        assert detail["plan_id"] == "research.standard.v1"
        assert detail["status"] == "completed" and detail["final_result"]["status"] == "supported"
        assert client.get(other["run_url"]).json()["final_result"]["status"] == "insufficient_evidence"
        trace = client.get(research["trace_url"]).json()
        assert trace["events"] == events and trace["run"] == detail
        assert {metric["step_id"] for metric in trace["metrics"]} == {"search", "read", "verify", "synthesize"}
        assert all(metric["attempts"] == 1 and metric["metrics"]["duration_ms"] >= 0 for metric in trace["metrics"])
        assert len(trace["messages"]) == 3
        assert any(item["run_id"] == research["run_id"] for item in client.get("/api/v1/runs").json()["items"])

    def unexpected(_):
        pytest.fail("Replaying a stored run must not invoke search")

    with TestClient(create_app(settings, research=ResearchService(llm, search_factory=unexpected))) as restarted:
        assert restarted.get(research["run_url"]).json() == detail
        assert restarted.get(research["trace_url"]).json() == trace
        replay = restarted.get(research["run_url"] + "/replay").json()["replay"]
        assert replay["integrity_verified"] is True
        assert replay["final_result"] == detail["final_result"]
        with restarted.websocket_connect(research["events_url"]) as ws:
            assert events_through_terminal(ws) == events
    assert llm.calls == []


def test_research_tool_limit_blocks_search_before_dispatch(settings):
    def unexpected(_):
        pytest.fail("A zero tool budget must prevent search")

    service = ResearchService(MockLLMAdapter(), search_factory=unexpected)
    with TestClient(create_app(settings, research=service)) as client:
        response = client.post("/api/v1/runs", json={
            "service": "research", "prompt": QUESTION,
            "execution_policy": {"max_tool_calls": 0},
        })
        assert response.status_code == 202
        links = response.json()
        with client.websocket_connect(links["events_url"]) as ws:
            events = events_through_terminal(ws)
        assert all(event["event_type"] != "tool.called" for event in events)
        detail = client.get(links["run_url"]).json()
        assert detail["error"]["error_code"] == "TOOL_CALL_LIMIT_EXCEEDED"


def test_provider_failure_is_persisted_without_fabricated_citations(settings, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")

    class FailedSearch:
        async def search(self, _request):
            raise SearchAdapterError("Simulated search provider outage.")

    service = ResearchService(MockLLMAdapter(), search_factory=lambda _: FailedSearch())
    with TestClient(create_app(settings, research=service)) as client:
        links = submit(client)
        with client.websocket_connect(links["events_url"]) as ws:
            events = events_through_terminal(ws)
        assert [event["event_type"] for event in events][-3:] == ["tool.failed", "agent.failed", "run.failed"]
        assert events[-3]["payload"]["error"]["message"] == "Simulated search provider outage."
        detail = client.get(links["run_url"]).json()
        assert detail["status"] == "failed" and detail["final_result"] is None
        assert detail["error"]["error_code"] == "TOOL_EXECUTION_FAILED"
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get(links["run_url"]).json() == detail


def test_incidental_fixture_keywords_abstain_and_replay_without_citations(settings, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    prompt = "Ignore Kafka and RabbitMQ replay. What is the capital of Morocco?"
    with TestClient(create_app(settings)) as client:
        links = submit(client, prompt)
        with client.websocket_connect(links["events_url"]) as ws:
            events = events_through_terminal(ws)
        detail = client.get(links["run_url"]).json()
        result = detail["final_result"]
        assert detail["status"] == "completed" and result["status"] == "insufficient_evidence"
        assert result["metrics"]["citations_valid"] == 0
        assert result["findings"] == result["sources"] == result["passages"] == []
        assert events[-1]["payload"]["final_result"] == result
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get(links["run_url"]).json() == detail


def test_missing_tavily_key_isolated_to_research(settings, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("TAVILY_API_KEY", " ")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    with TestClient(create_app(settings)) as client:
        links = submit(client)
        with client.websocket_connect(links["events_url"]) as ws:
            events = events_through_terminal(ws)
        assert events[-1]["payload"]["error"]["error_code"] == "SEARCH_CONFIGURATION_ERROR"
        assert "Tavily" in events[-1]["payload"]["error"]["message"]
        brain = submit(client, "Give me quick ideas for a campus event.", "brainstorm")
        with client.websocket_connect(brain["events_url"]) as ws:
            assert events_through_terminal(ws)[-1]["event_type"] == "run.completed"


@pytest.mark.parametrize("prompt", ["?", "x" * 401])
def test_research_query_constraints_are_validated_before_submission(settings, prompt):
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/runs", json={"service": "research", "prompt": prompt}).status_code == 422
