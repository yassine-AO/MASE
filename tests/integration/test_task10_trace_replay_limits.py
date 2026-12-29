"""PostgreSQL integration tests for Task 10: Trace Replay, Execution Limits, and Costs."""

import asyncio
import os
import subprocess
import sys
from uuid import UUID, uuid4

import asyncpg
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect

from backend.adapters.llm import BaseLLMAdapter, LLMRequest, LLMResponse, MockLLMAdapter
from backend.api.main import create_app
from backend.api.settings import Settings
from backend.core.orchestrator import ExecutionPolicy, PricingCatalog
from backend.database.connection import postgres_url
from backend.schemas.enums import ErrorCode, ServiceType
from backend.schemas.run import RunState
from backend.services.brainstorm import BrainstormService
from backend.services.document_analyzer import index as doc_index

TERMINAL = {"run.completed", "run.failed", "run.cancelled"}


@pytest.fixture(scope="module")
def database_url():
    url = os.getenv("MASE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MASE_TEST_DATABASE_URL for PostgreSQL integration tests.")
    database = postgres_url(url).database
    if not database or not database.endswith("_test"):
        pytest.fail("The integration suite requires a dedicated database ending in _test.")
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": url},
        timeout=30,
    )
    return url


@pytest.fixture
def settings(database_url, tmp_path):
    return Settings(
        database_url=database_url,
        upload_dir=tmp_path / "uploads",
        max_upload_bytes=1024 * 1024,
    )


class _ForbiddenLLMAdapter(BaseLLMAdapter):
    """Instrumented double that fails the test if any LLM call occurs during replay."""

    def __init__(self) -> None:
        self.call_count = 0

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.call_count += 1
        raise AssertionError("LLM adapter must NEVER be called during trace replay!")


class _SlowMockLLM(MockLLMAdapter):
    def __init__(self, delay_seconds: float) -> None:
        super().__init__()
        self.delay_seconds = delay_seconds

    async def generate(self, request: LLMRequest) -> LLMResponse:
        await asyncio.sleep(self.delay_seconds)
        return await super().generate(request)


def _events_through_terminal(ws):
    recorded = []
    while not recorded or recorded[-1]["event_type"] not in TERMINAL:
        recorded.append(ws.receive_json())
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == 1000
    return recorded


def test_replay_after_restart_is_identical_with_zero_provider_calls(settings):
    pricing = PricingCatalog.synthetic_test_catalog(
        provider="mock",
        model="mock-llm-v1",
        input_price_per_million_usd=1.0,
        output_price_per_million_usd=2.0,
    )
    with TestClient(
        create_app(settings, BrainstormService(llm=MockLLMAdapter(), pricing=pricing), pricing=pricing)
    ) as client:
        resp = client.post(
            "/api/v1/runs",
            json={
                "service": "brainstorm",
                "prompt": "Compare three strategies with a feasibility study for campus recycling.",
                "execution_policy": {
                    "timeout_seconds": 10.0,
                    "run_timeout_seconds": 30.0,
                    "max_retries": 1,
                    "retry_delay_seconds": 0.05,
                    "max_llm_calls": 10,
                    "max_tokens": 50000,
                    "max_cost_usd": 1.0,
                    "max_tool_calls": 10,
                    "strict_budget": True,
                },
            },
        )
        assert resp.status_code == 202, resp.text
        links = resp.json()

        with client.websocket_connect(links["events_url"]) as ws:
            live_events = _events_through_terminal(ws)

        trace_before = client.get(links["trace_url"]).json()
        replay_before = client.get(f"/api/v1/runs/{links['run_id']}/replay").json()
        assert trace_before["events"] == live_events
        assert trace_before["run"]["execution_summary"]["cost_known"] is True
        assert trace_before["run"]["execution_summary"]["estimated_cost_usd"] > 0
        assert trace_before["run"]["execution_summary"]["llm_calls"] == 4
        assert replay_before["replay"]["replayed_without_execution"] is True
        assert replay_before["replay"]["integrity_verified"] is True

    # Restart FastAPI with an instrumented LLM adapter that raises on ANY call.
    forbidden_llm = _ForbiddenLLMAdapter()
    with TestClient(create_app(settings, BrainstormService(llm=forbidden_llm))) as restarted:
        trace_after = restarted.get(links["trace_url"]).json()
        replay_after = restarted.get(f"/api/v1/runs/{links['run_id']}/replay").json()
        replay_partial = restarted.get(
            f"/api/v1/runs/{links['run_id']}/replay?up_to_sequence=5"
        ).json()

        with restarted.websocket_connect(links["events_url"]) as ws:
            ws_replayed = _events_through_terminal(ws)

        with restarted.websocket_connect(f"{links['events_url']}?after=3") as ws_tail:
            ws_reconnected = _events_through_terminal(ws_tail)

        assert forbidden_llm.call_count == 0
        assert trace_after == trace_before
        assert replay_after == replay_before
        assert ws_replayed == trace_before["events"]
        assert ws_reconnected == trace_before["events"][3:]
        assert replay_partial["replay"]["last_sequence"] == 5
        assert replay_partial["replay"]["is_terminal"] is False
        assert replay_partial["replay"]["final_result"] is None


def test_pdf_replay_after_restart_never_recomputes_embeddings_or_llm(
    settings, monkeypatch
):
    embed_calls = []

    def counting_embed(texts, query=False):
        embed_calls.append(query)
        return [([1.0, 0.0] if query or "solar" in t else [0.0, 1.0]) + [0.0] * 382 for t in texts]

    monkeypatch.setattr(doc_index, "embed", counting_embed)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "solar panels save campus energy")
        pdf_bytes = pdf.tobytes()

    with TestClient(create_app(settings, BrainstormService(llm=MockLLMAdapter()))) as client:
        upload = client.post(
            "/api/v1/uploads",
            files={"file": ("energy.pdf", pdf_bytes, "application/pdf")},
        )
        assert upload.status_code == 201
        resp = client.post(
            "/api/v1/runs",
            json={
                "service": "document_analyzer",
                "upload_id": upload.json()["upload_id"],
                "mode": "qa",
                "prompt": "What about solar panels?",
            },
        )
        assert resp.status_code == 202
        links = resp.json()
        with client.websocket_connect(links["events_url"]) as ws:
            _events_through_terminal(ws)
        trace_before = client.get(links["trace_url"]).json()
        assert len(trace_before["run"]["final_result"]["citations"]) == 1
        assert len(embed_calls) == 2

    def forbidden_embed(texts, query=False):
        raise AssertionError("Embeddings must NEVER be recomputed during replay!")

    monkeypatch.setattr(doc_index, "embed", forbidden_embed)
    forbidden_llm = _ForbiddenLLMAdapter()
    with TestClient(create_app(settings, BrainstormService(llm=forbidden_llm))) as restarted:
        replay_after = restarted.get(f"/api/v1/runs/{links['run_id']}/replay").json()
        trace_after = restarted.get(links["trace_url"]).json()
        assert forbidden_llm.call_count == 0
        assert trace_after == trace_before
        assert replay_after["replay"]["final_result"] == trace_before["run"]["final_result"]


def test_budget_timeout_and_concurrent_isolation_in_postgres(settings):
    pricing = PricingCatalog.synthetic_test_catalog(
        provider="mock",
        model="mock-llm-v1",
        input_price_per_million_usd=10.0,
        output_price_per_million_usd=20.0,
    )
    with TestClient(
        create_app(settings, BrainstormService(llm=MockLLMAdapter(), pricing=pricing), pricing=pricing)
    ) as client:
        # Invalid execution_policy rejected with 422
        bad = client.post(
            "/api/v1/runs",
            json={
                "service": "brainstorm",
                "prompt": "Bad policy",
                "execution_policy": {"max_llm_calls": -1},
            },
        )
        assert bad.status_code == 422

        # Run 1: hits max_llm_calls=1; Run 2: runs concurrently and succeeds
        r1 = client.post(
            "/api/v1/runs",
            json={
                "service": "brainstorm",
                "prompt": "Run ALPHA limited",
                "execution_policy": {"max_llm_calls": 1},
            },
        ).json()
        r2 = client.post(
            "/api/v1/runs",
            json={
                "service": "brainstorm",
                "prompt": "Run BETA full",
                "execution_policy": {"max_llm_calls": 5},
            },
        ).json()

        with (
            client.websocket_connect(r1["events_url"]) as ws1,
            client.websocket_connect(r2["events_url"]) as ws2,
        ):
            ev1 = _events_through_terminal(ws1)
            ev2 = _events_through_terminal(ws2)

        t1 = client.get(r1["trace_url"]).json()
        t2 = client.get(r2["trace_url"]).json()

        assert ev1[-1]["event_type"] == "run.failed"
        assert t1["run"]["status"] == "failed"
        assert t1["run"]["error"]["error_code"] == ErrorCode.LLM_CALL_LIMIT_EXCEEDED.value
        assert t1["run"]["execution_summary"]["limit_exceeded"] == ErrorCode.LLM_CALL_LIMIT_EXCEEDED.value
        assert t1["run"]["execution_summary"]["llm_calls"] == 1
        assert t1["run"]["execution_summary"]["llm_calls_blocked"] == 1

        assert ev2[-1]["event_type"] == "run.completed"
        assert t2["run"]["status"] == "completed"
        assert t2["run"]["execution_summary"]["llm_calls"] == 3
        assert t2["run"]["execution_summary"]["limit_exceeded"] is None

        # Replay of failed budget-exceeded run is identical after restart
    with TestClient(create_app(settings, BrainstormService(llm=_ForbiddenLLMAdapter()))) as restarted:
        t1_after = restarted.get(r1["trace_url"]).json()
        r1_replay = restarted.get(f"/api/v1/runs/{r1['run_id']}/replay").json()
        assert t1_after == t1
        assert r1_replay["replay"]["status"] == "failed"
        assert r1_replay["replay"]["error"]["error_code"] == ErrorCode.LLM_CALL_LIMIT_EXCEEDED.value


def test_global_timeout_persisted_and_replayable(settings):
    with TestClient(
        create_app(settings, BrainstormService(llm=_SlowMockLLM(0.10)))
    ) as client:
        resp = client.post(
            "/api/v1/runs",
            json={
                "service": "brainstorm",
                "prompt": "Compare three strategies with a feasibility study",
                "execution_policy": {
                    "timeout_seconds": 0.25,
                    "run_timeout_seconds": 0.25,
                    "max_retries": 0,
                },
            },
        )
        assert resp.status_code == 202
        links = resp.json()
        with client.websocket_connect(links["events_url"]) as ws:
            ev = _events_through_terminal(ws)
        assert ev[-1]["event_type"] == "run.failed"
        trace = client.get(links["trace_url"]).json()
        assert trace["run"]["status"] == "failed"
        assert trace["run"]["error"]["error_code"] == ErrorCode.GLOBAL_TIMEOUT_ERROR.value
        assert trace["run"]["execution_summary"]["limit_exceeded"] == ErrorCode.GLOBAL_TIMEOUT_ERROR.value

        replay = client.get(f"/api/v1/runs/{links['run_id']}/replay").json()
        assert replay["replay"]["events"] == trace["events"]
        assert replay["replay"]["error"]["error_code"] == ErrorCode.GLOBAL_TIMEOUT_ERROR.value


def test_alembic_upgrade_preserves_pre_task10_runs_and_supports_downgrade(database_url):
    base_url = postgres_url(database_url)
    mig_db_name = f"mase_mig_{uuid4().hex[:8]}_test"
    admin_dsn = base_url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    mig_async_url = base_url.set(database=mig_db_name).render_as_string(hide_password=False)
    mig_sync_dsn = base_url.set(drivername="postgresql", database=mig_db_name).render_as_string(
        hide_password=False
    )

    async def create_and_drop(drop_only: bool = False):
        conn = await asyncpg.connect(admin_dsn, timeout=5)
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{mig_db_name}" WITH (FORCE)')
            if not drop_only:
                await conn.execute(f'CREATE DATABASE "{mig_db_name}"')
        finally:
            await conn.close()

    asyncio.run(create_and_drop(drop_only=False))
    try:
        env = {**os.environ, "DATABASE_URL": mig_async_url}
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "0002_documents"],
            check=True,
            env=env,
            timeout=30,
        )
        run_id = uuid4()
        event_id = uuid4()
        async def insert_legacy_run():
            conn = await asyncpg.connect(mig_sync_dsn, timeout=5)
            try:
                await conn.execute(
                    """
                    INSERT INTO runs (
                        run_id, service, user_input, plan_id, status, final_result,
                        error, created_at, updated_at, started_at, completed_at,
                        metadata, last_sequence
                    ) VALUES (
                        $1, 'brainstorm', 'Legacy run', 'brainstorm.simple.v1', 'completed',
                        '{"summary":"legacy","recommended_ideas":[{"idea_id":"i1","title":"Legacy","description":"Desc","key_risks":[],"feasibility_notes":[],"action_plan":[],"priority_rank":1}],"next_steps":[],"confidence_notes":null}'::jsonb,
                        NULL, NOW(), NOW(), NOW(), NOW(), '{}'::jsonb, 2
                    )
                    """,
                    run_id,
                )
                await conn.execute(
                    """
                    INSERT INTO run_events (event_id, run_id, sequence_number, event_type, timestamp, payload)
                    VALUES
                        ($1, $2, 1, 'run.created', NOW(), '{"service":"brainstorm","user_input":"Legacy run"}'::jsonb),
                        ($3, $2, 2, 'run.completed', NOW(), '{"final_result":{"summary":"legacy","recommended_ideas":[{"idea_id":"i1","title":"Legacy","description":"Desc","key_risks":[],"feasibility_notes":[],"action_plan":[],"priority_rank":1}],"next_steps":[],"confidence_notes":null},"metrics":null}'::jsonb)
                    """,
                    event_id,
                    run_id,
                    uuid4(),
                )
            finally:
                await conn.close()

        asyncio.run(insert_legacy_run())

        # Upgrade to Task 10 revision and verify legacy run replays cleanly.
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=True,
            env=env,
            timeout=30,
        )
        mig_settings = Settings(database_url=mig_async_url)
        with TestClient(create_app(mig_settings, BrainstormService(llm=_ForbiddenLLMAdapter()))) as client:
            legacy_trace = client.get(f"/api/v1/runs/{run_id}/trace").json()
            legacy_replay = client.get(f"/api/v1/runs/{run_id}/replay").json()
            assert legacy_trace["run"]["status"] == "completed"
            assert legacy_trace["run"]["execution_policy"] is None
            assert legacy_trace["run"]["execution_summary"] is None
            assert legacy_replay["replay"]["final_result"]["summary"] == "legacy"

        # Verify clean downgrade back to 0002_documents and re-upgrade.
        subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "0002_documents"],
            check=True,
            env=env,
            timeout=30,
        )
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=True,
            env=env,
            timeout=30,
        )
    finally:
        asyncio.run(create_and_drop(drop_only=True))


def test_brainstorm_fastapi_bounds_http_max_tokens_under_budget(settings):
    """End-to-end FastAPI test proving Brainstorm sends explicit bounded max_tokens to HTTP provider."""
    import json
    import httpx
    from backend.adapters.llm import OpenAICompatibleLLMAdapter, _default_mock_brainstorm_payload

    sent_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent_payloads.append(body)
        # Determine role from system message
        sys_msg = body["messages"][0]["content"]
        if "You are the Idea Generator" in sys_msg:
            role = "brainstorm.generator"
        elif "You are the Critic" in sys_msg:
            role = "brainstorm.critic"
        elif "You are the Feasibility Analyst" in sys_msg:
            role = "brainstorm.feasibility"
        else:
            role = "brainstorm.synthesizer"
        content = json.dumps(_default_mock_brainstorm_payload(role, "campus"))
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
            },
        )

    adapter = OpenAICompatibleLLMAdapter(
        api_key="test-key",
        model="gpt-4o-mini",
        transport=httpx.MockTransport(handler),
        provider="openai",
    )
    pricing = PricingCatalog()  # verified gpt-4o-mini
    with TestClient(
        create_app(settings, BrainstormService(llm=adapter, pricing=pricing), pricing=pricing)
    ) as client:
        resp = client.post(
            "/api/v1/runs",
            json={
                "service": "brainstorm",
                "prompt": "Quick ideas for campus solar",
                "execution_policy": {
                    "max_tokens": 3000,
                    "max_cost_usd": 0.05,
                    "strict_budget": True,
                },
            },
        )
        assert resp.status_code == 202, resp.text
        links = resp.json()
        with client.websocket_connect(links["events_url"]) as ws:
            ev = _events_through_terminal(ws)
        assert ev[-1]["event_type"] == "run.completed", ev[-1]
        trace = client.get(links["trace_url"]).json()
        assert len(sent_payloads) == 2
        assert all(
            isinstance(p.get("max_tokens"), int) and p["max_tokens"] >= 1
            for p in sent_payloads
        )
        summary = trace["run"]["execution_summary"]
        assert summary["total_tokens"] == 400
        assert summary["cost_known"] is True
        assert summary["estimated_cost_usd"] > 0
        assert summary["budget"]["reserved_tokens"] == 0
        assert summary["budget"]["reserved_cost_usd"] == 0.0
