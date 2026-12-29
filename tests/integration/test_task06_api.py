"""API and trace store tests against a dedicated PostgreSQL database."""

import asyncio
import os
import subprocess
import sys
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.websockets import WebSocketDisconnect

from backend.adapters.llm import LLMAdapterError, MockLLMAdapter
from backend.api.main import create_app
from backend.api.settings import Settings
from backend.core.orchestrator import ExecutionPolicy
from backend.database.connection import postgres_url
from backend.database.models import EventRow, UploadRow
from backend.schemas import events
from backend.schemas.enums import ErrorCode, ServiceType
from backend.schemas.run import RunState
from backend.services.brainstorm import BrainstormService

TERMINAL = {"run.completed", "run.failed", "run.cancelled"}


def blank_pdf():
    content = bytearray(b"%PDF-1.7\n")
    offsets = []
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] /Resources <<>> >>",
    )
    for index, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(content)
    content.extend(b"xref\n0 4\n0000000000 65535 f \n")
    for offset in offsets:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(f"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(content)


PDF = blank_pdf()
MAX_UPLOAD_BYTES = 1024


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
        check=True, env={**os.environ, "DATABASE_URL": url}, timeout=30,
    )
    return url


@pytest.fixture
def settings(database_url, tmp_path):
    return Settings(database_url=database_url, upload_dir=tmp_path / "private", max_upload_bytes=MAX_UPLOAD_BYTES)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings, BrainstormService(llm=MockLLMAdapter()))) as test_client:
        yield test_client


class GatedMock(MockLLMAdapter):
    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()

    async def generate(self, request):
        await self.release.wait()
        return await super().generate(request)


def create_run(client, prompt):
    response = client.post("/api/v1/runs", json={"service": "brainstorm", "prompt": prompt})
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert accepted["status"] == "pending"
    assert response.headers["location"] == accepted["run_url"]
    return accepted


def events_through_terminal(ws):
    result = []
    while not result or result[-1]["event_type"] not in TERMINAL:
        result.append(ws.receive_json())
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == 1000
    return result


def test_health_without_database_and_cors():
    with TestClient(create_app(Settings())) as client:
        result = client.get("/health", headers={"Origin": "http://localhost:5173"})
        assert result.json() == {"status": "ok", "service": "mase-v2-backend", "version": "0.1.0"}
        assert result.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert client.get("/api/v1/runs").status_code == 503


@pytest.mark.parametrize(("service", "prompt", "status"), [
    ("brainstorm", "", 422), ("brainstorm", "  \t", 422), ("brainstorm", 3, 422),
    ("brainstorm", "x" * 12001, 422), ("brainstorm", "x\x00", 422), ("invalid", "x", 422),
    ("research", "x", 503), ("document_analyzer", "x", 422),
])
def test_create_validation(service, prompt, status):
    with TestClient(create_app(Settings())) as client:
        response = client.post("/api/v1/runs", json={"service": service, "prompt": prompt})
        assert response.status_code == status
        assert "input" not in response.json()
        if status == 503:
            assert response.json()["detail"] == "Trace storage unavailable."


def test_reads_and_missing_websocket(client):
    run_id = uuid4()
    assert client.get("/api/v1/runs/not-a-uuid").status_code == 422
    assert client.get("/api/v1/runs?limit=101").status_code == 422
    assert client.get(f"/api/v1/runs/{run_id}").status_code == 404
    assert client.get(f"/api/v1/runs/{run_id}/trace").status_code == 404
    with client.websocket_connect(f"/api/v1/runs/{run_id}/events") as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 4404


def test_second_process_cannot_recover_the_same_database(client, settings):
    with pytest.raises(RuntimeError, match="already has an active API process"):
        with TestClient(create_app(settings)):
            pytest.fail("Expected the PostgreSQL writer lock to block startup.")
    assert client.get("/api/v1/runs").status_code == 200


@pytest.mark.parametrize(
    "cursor", [None, "2147483648", "9" * 5000],
    ids=["after-last-sequence", "postgres-integer-overflow", "very-large-decimal"],
)
def test_websocket_rejects_future_cursors(client, cursor):
    accepted = create_run(client, "Suggest ideas for a cursor regression test.")
    with client.websocket_connect(accepted["events_url"]) as ws:
        final = events_through_terminal(ws)[-1]
    after = cursor if cursor is not None else str(final["sequence_number"] + 1)
    with client.websocket_connect(f'{accepted["events_url"]}?after={after}') as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 4400


def test_websocket_reconnects_after_last_received_event(client):
    accepted = create_run(client, "Suggest ideas for a reconnect regression test.")
    with client.websocket_connect(accepted["events_url"]) as ws:
        seen = ws.receive_json()
    with client.websocket_connect(f'{accepted["events_url"]}?after={seen["sequence_number"]}') as ws:
        remaining = events_through_terminal(ws)
    trace = client.get(accepted["trace_url"]).json()
    assert [seen, *remaining] == trace["events"]


def test_concurrent_live_reconnect_pagination_and_postgres_trace(settings):
    llm = GatedMock()
    with TestClient(create_app(settings, BrainstormService(llm=llm))) as client:
        alpha = create_run(client, "Topic ALPHA")
        beta = create_run(client, "Suggest BETA ideas with a feasibility study.")
        assert alpha["run_id"] != beta["run_id"]

        with client.websocket_connect(alpha["events_url"]) as ws:
            prefix = []
            while not prefix or prefix[-1]["event_type"] != "agent.started":
                prefix.append(ws.receive_json())
            assert client.get(alpha["run_url"]).json()["status"] == "running"
        after = prefix[-1]["sequence_number"]

        with (
            client.websocket_connect(f'{alpha["events_url"]}?after={after}') as resumed,
            client.websocket_connect(alpha["events_url"]) as second,
            client.websocket_connect(beta["events_url"]) as other,
        ):
            assert other.receive_json()["run_id"] == beta["run_id"]
            client.portal.call(llm.release.set)
            alpha_events = prefix + events_through_terminal(resumed)
            assert alpha_events == events_through_terminal(second)
            beta_tail = events_through_terminal(other)
            assert all(event["run_id"] == beta["run_id"] for event in beta_tail)

        for accepted in (alpha, beta):
            detail = client.get(accepted["run_url"]).json()
            trace = client.get(accepted["trace_url"]).json()
            assert detail == trace["run"]
            assert detail["status"] == "completed"
            assert detail["final_result"]["recommended_ideas"]
            assert detail["duration_ms"] >= 0
            assert trace["messages"] and trace["metrics"]
            assert {m["run_id"] for m in trace["messages"]} == {accepted["run_id"]}
            assert {m["run_id"] for m in trace["metrics"]} == {accepted["run_id"]}
            assert [
                (m["sequence_number"], m["message_id"], m["payload"]) for m in trace["messages"]
            ] == [
                (e["sequence_number"], e["payload"]["message_id"], e["payload"]["payload"])
                for e in trace["events"] if e["event_type"] == "message.sent"
            ]
            assert [e["sequence_number"] for e in trace["events"]] == list(range(1, len(trace["events"]) + 1))
            assert all(m["attempts"] == 1 and m["metrics"]["total_tokens"] > 0 for m in trace["metrics"])
            with client.websocket_connect(accepted["events_url"]) as late:
                assert events_through_terminal(late) == trace["events"]
            end = trace["events"][-1]["sequence_number"]
            with client.websocket_connect(f'{accepted["events_url"]}?after={end}') as drained:
                with pytest.raises(WebSocketDisconnect) as closed:
                    drained.receive_json()
                assert closed.value.code == 1000
            with client.websocket_connect(f'{accepted["events_url"]}?after={end + 1}') as future:
                with pytest.raises(WebSocketDisconnect) as closed:
                    future.receive_json()
                assert closed.value.code == 4400
            if accepted is alpha:
                assert trace["events"] == alpha_events
                assert "ALPHA" in detail["final_result"]["summary"]
                assert "BETA" not in str(trace)
            else:
                assert trace["events"][1:] == beta_tail
                assert "BETA" in detail["final_result"]["summary"]
                assert "ALPHA" not in str(trace)

        first = client.get("/api/v1/runs?status=completed&limit=1").json()
        second = client.get(f'/api/v1/runs?status=completed&limit=1&offset={first["next_offset"]}').json()
        assert first["items"][0]["run_id"] == beta["run_id"]
        assert second["items"][0]["run_id"] == alpha["run_id"]
        assert "events" not in first["items"][0] and "final_result" not in first["items"][0]


@pytest.mark.parametrize("timeout", [False, True])
def test_engine_failures_are_persisted_and_safe(settings, timeout):
    if timeout:
        adapter = GatedMock()
    else:
        def unavailable(_):
            raise LLMAdapterError("internal-secret", error_code=ErrorCode.LLM_PROVIDER_ERROR)

        adapter = MockLLMAdapter(responses={"brainstorm.generator": unavailable})
    service = BrainstormService(
        llm=adapter,
        # Disable strict token-budget blocking so timeout retry behavior is exercised as in Task 06.
        policy=ExecutionPolicy(timeout_seconds=0.1, max_retries=1, strict_budget=False),
    )
    with TestClient(create_app(settings, service)) as client:
        accepted = create_run(client, "Suggest ideas.")
        with client.websocket_connect(accepted["events_url"]) as ws:
            final = events_through_terminal(ws)[-1]
        trace = client.get(accepted["trace_url"]).json()
        assert trace["run"]["status"] == "failed"
        assert trace["run"]["final_result"] is None
        assert trace["run"]["error"] == final["payload"]["error"]
        assert trace["run"]["error"]["error_code"] == ("TIMEOUT_ERROR" if timeout else "LLM_PROVIDER_ERROR")
        assert "internal-secret" not in str(trace)
        assert trace["metrics"][0]["metrics"] is None
        assert trace["metrics"][0]["attempts"] == (2 if timeout else 1)


def test_shutdown_and_restart_recover_interrupted_runs(settings):
    with TestClient(create_app(settings, BrainstormService(llm=GatedMock()))) as client:
        accepted = create_run(client, "Suggest shutdown ideas.")
        with client.websocket_connect(accepted["events_url"]) as ws:
            while ws.receive_json()["event_type"] != "agent.started":
                pass

        repo = client.app.state.repository
        pending = RunState(service=ServiceType.BRAINSTORM, user_input="Interrupted before scheduling.")
        client.portal.call(repo.create_run, pending)
        running = RunState(service=ServiceType.BRAINSTORM, user_input="Interrupted while running.")
        client.portal.call(repo.create_run, running)
        client.portal.call(repo.append, events.RunStartedEvent(
            run_id=running.run_id, sequence_number=1,
            payload=events.RunStartedPayload(plan_id="brainstorm.simple.v1"),
        ))

    with TestClient(create_app(settings, BrainstormService(llm=MockLLMAdapter()))) as restarted:
        trace = restarted.get(accepted["trace_url"]).json()
        assert trace["run"]["status"] == "cancelled"
        assert trace["events"][-1]["event_type"] == "run.cancelled"
        for state, sequence in ((pending, 1), (running, 2)):
            trace = restarted.get(f"/api/v1/runs/{state.run_id}/trace").json()
            assert trace["run"]["status"] == "failed"
            assert "restart" in trace["run"]["error"]["message"]
            assert trace["events"][-1]["sequence_number"] == sequence


def test_migration_constraints_and_atomic_rollback(client):
    repo = client.app.state.repository

    async def check():
        state = RunState(service=ServiceType.BRAINSTORM, user_input="Rollback test.")
        await repo.create_run(state)
        failed_projection = events.AgentCompletedEvent(
            run_id=state.run_id, sequence_number=1,
            payload=events.AgentCompletedPayload(agent_id="agent", step_id="step"),
        )
        with pytest.raises(ValueError, match="started agent attempt"):
            await repo.append(failed_projection)
        persisted = await repo.trace(state.run_id)
        assert persisted.events == [] and persisted.run.last_sequence == 0

        created = events.RunCreatedEvent(
            run_id=state.run_id, sequence_number=1,
            payload=events.RunCreatedPayload(service=state.service, user_input=state.user_input),
        )
        await repo.append(created)
        for run_id, sequence, constraint in (
            (uuid4(), 1, "run_events_run_id_fkey"),
            (state.run_id, 1, "uq_run_events_run_sequence"),
            (state.run_id, 0, "ck_run_events_sequence"),
        ):
            with pytest.raises(IntegrityError, match=constraint):
                async with repo.sessions.begin() as db:
                    db.add(EventRow(
                        event_id=uuid4(), run_id=run_id, sequence_number=sequence,
                        event_type=created.event_type, timestamp=created.timestamp, payload={},
                    ))
        async with repo.sessions() as db:
            assert await db.scalar(text("SELECT version_num FROM alembic_version")) == "0003_task10_limits"
            assert "PostgreSQL" in await db.scalar(text("SELECT version()"))
        assert (await repo.trace(state.run_id)).events == [created]
        await repo.fail_active(state.run_id, "Test complete.")

    client.portal.call(check)


def test_durable_failure_if_projection_write_fails(client, monkeypatch):
    repo = client.app.state.repository
    original = repo.append

    async def broken(event):
        if isinstance(event, events.AgentStartedEvent):
            raise OperationalError("SECRET", {}, Exception("SECRET"))
        return await original(event)

    monkeypatch.setattr(repo, "append", broken)
    accepted = create_run(client, "Test an interrupted write.")
    with client.websocket_connect(accepted["events_url"]) as ws:
        recorded = events_through_terminal(ws)
    trace = client.get(accepted["trace_url"]).json()
    assert trace["events"] == recorded
    assert trace["run"]["status"] == "failed"
    assert trace["run"]["error"]["error_code"] == "INTERNAL_ERROR"
    assert "SECRET" not in str(trace)


@pytest.mark.parametrize(("name", "mime", "payload", "status"), [
    ("empty.pdf", "application/pdf", b"", 422),
    ("large.pdf", "application/pdf", PDF + b"x" * MAX_UPLOAD_BYTES, 413),
    ("huge.pdf", "application/pdf", PDF + b"x" * 70000, 413),
    ("extension.txt", "application/pdf", PDF, 415),
    ("mime.pdf", "text/plain", PDF, 415),
    ("signature.pdf", "application/pdf", b"wrong signature", 422),
    ("../outside.pdf", "application/pdf", PDF, 422),
    ("CON.pdf", "application/pdf", PDF, 422),
])
def test_invalid_uploads_leave_no_file(client, settings, name, mime, payload, status):
    response = client.post("/api/v1/uploads", files={"file": (name, payload, mime)})
    assert response.status_code == status
    assert not list(settings.upload_dir.glob("*"))


def test_malformed_multipart_returns_400(client, settings):
    response = client.post(
        "/api/v1/uploads", content=b"malformed",
        headers={"Content-Type": "multipart/form-data; boundary=task06"},
    )
    assert response.status_code == 400
    assert not list(settings.upload_dir.glob("*"))


@pytest.mark.parametrize(
    ("payload", "expected_status"),
    [
        (PDF, 201),
        (b"%PDF-1.7\n", 422),
        (b"%PDF-1.7\nnot a document\n%%EOF\n", 422),
        (PDF[:-15], 422),
        (PDF[:-2], 422),
    ],
    ids=["valid-document", "header-only", "fake-with-eof", "truncated-document", "incomplete-eof"],
)
def test_pdf_structure(client, settings, payload, expected_status):
    response = client.post("/api/v1/uploads", files={"file": ("document.pdf", payload, "application/pdf")})
    assert response.status_code == expected_status
    paths = list(settings.upload_dir.glob("*"))
    if expected_status == 201:
        assert len(paths) == 1 and paths[0].read_bytes() == payload
    else:
        assert paths == []


def test_pdf_upload_and_cleanup_on_database_error(client, settings, monkeypatch):
    repo = client.app.state.repository
    response = client.post("/api/v1/uploads", files={"file": ("document.pdf", PDF, "application/pdf")})
    assert response.status_code == 201
    data = response.json()
    assert data["original_name"] == "document.pdf" and data["size_bytes"] == len(PDF)
    assert "storage_key" not in data
    upload_id = UUID(data["upload_id"])

    async def read():
        async with repo.sessions() as db:
            return await db.get(UploadRow, upload_id)

    row = client.portal.call(read)
    path = settings.upload_dir / row.storage_key
    assert path.read_bytes() == PDF

    async def broken(_):
        raise OperationalError("SECRET", {}, Exception("SECRET"))

    monkeypatch.setattr(repo, "store_upload", broken)
    response = client.post("/api/v1/uploads", files={"file": ("discard.pdf", PDF, "application/pdf")})
    assert response.status_code == 503
    assert "SECRET" not in response.text
    assert list(settings.upload_dir.glob("*")) == [path]


def test_document_pipeline(database_url, tmp_path, monkeypatch):
    import pymupdf
    from backend.services.document_analyzer import index

    calls = []

    def embedding(texts, query=False):
        calls.append(query)
        return [([1., 0.] if query or "wind" in t else [0., 1.]) + [0.] * 382 for t in texts]

    monkeypatch.setattr(index, "embed", embedding)
    with pymupdf.open() as pdf:
        pdf.new_page()
        for i in range(7):
            pdf.new_page().insert_text((72, 72), "solar energy " + str(i))
        pdf.new_page().insert_text((72, 72), "wind energy")
        data = pdf.tobytes()
    settings = Settings(database_url=database_url, upload_dir=tmp_path)
    with TestClient(create_app(settings, BrainstormService())) as api:
        receipt = api.post("/api/v1/uploads", files={"file": ("test.pdf", data, "application/pdf")})
        body = dict(service="document_analyzer", prompt="wind?", upload_id=str(uuid4()), mode="qa")
        assert api.post("/api/v1/runs", json=body).status_code == 404
        body["upload_id"] = receipt.json()["upload_id"]
        for mode in ("summary", "qa"):
            body["mode"] = mode
            run = api.post("/api/v1/runs", json=body).json()
            with api.websocket_connect(run["events_url"]) as ws:
                events = events_through_terminal(ws)
            assert events[-1]["event_type"] == "run.completed", events[-2:]
            result = api.get(run["run_url"]).json()["final_result"]
            assert result["unreadable_pages"] == [1]
            assert result["upload_id"] == body["upload_id"]
            assert api.get(run["trace_url"]).json()["run"]["final_result"] == result
            if mode == "summary":
                assert len(result["citations"]) == 8
            else:
                assert result["citations"][0]["page"] == 9
                assert len(result["citations"]) == 6
        assert calls == [False, True]


def test_empty_document_fails_without_model(client):
    receipt = client.post("/api/v1/uploads", files={"file": ("blank.pdf", PDF, "application/pdf")})
    body = dict(service="document_analyzer", prompt="Summary", mode="summary",
                upload_id=receipt.json()["upload_id"])
    run = client.post("/api/v1/runs", json=body).json()
    with client.websocket_connect(run["events_url"]) as ws:
        events = events_through_terminal(ws)
    assert events[-1]["event_type"] == "run.failed"
    detail = client.get(run["run_url"]).json()
    assert detail["error"]["agent_id"] == "document.extract"
    assert detail["final_result"] is None


def test_pdf_fields_rejected_on_brainstorm(client):
    body = dict(service="brainstorm", prompt="Ideas", upload_id=str(uuid4()))
    assert client.post("/api/v1/runs", json=body).status_code == 422
