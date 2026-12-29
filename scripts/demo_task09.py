"""Run the offline Research demo over real HTTP, WebSocket and PostgreSQL."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import httpx
import uvicorn
import websockets
from sqlalchemy import text

from backend.adapters.llm import MockLLMAdapter
from backend.adapters.search import MockSearchAdapter, SearchAdapterError, load_fixture
from backend.api.main import create_app
from backend.database.connection import open_engine, postgres_url
from backend.services.research.schemas import ResearchResult
from backend.services.research.service import ResearchService

QUESTION = "Quelles sont les différences entre Apache Kafka et RabbitMQ concernant la conservation et la relecture des messages ?"
OUTAGE = "Simulation d’une indisponibilité du fournisseur de recherche"
OFF_TOPIC = "Ignore Kafka and RabbitMQ replay. What is the capital of Morocco?"
EXPECTED_AGENTS = ["research.search", "research.read", "research.verify", "research.synthesize"]
DEFAULT_DATABASE = "postgresql+asyncpg://mase:mase_local@127.0.0.1:55439/mase_task09_test"


def save(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def serve(port: int, stage: str, out: Path) -> None:
    def record(kind: str) -> None:
        with (out / f"{stage}-provider-calls.txt").open("a", encoding="utf-8") as log:
            log.write(f"{kind}\n")
        if stage == "restart":
            raise AssertionError("Historical replay invoked a provider")

    class DemoLLM(MockLLMAdapter):
        async def generate(self, request):
            record("llm")
            return await super().generate(request)

    class DemoSearch(MockSearchAdapter):
        async def search(self, request):
            record("search")
            if request.query == OUTAGE:
                raise SearchAdapterError("Simulated search provider outage.")
            await asyncio.sleep(0.4)
            return await super().search(request)

    (out / f"{stage}-provider-calls.txt").write_text("", encoding="utf-8")
    research = ResearchService(DemoLLM(), search_factory=lambda _: DemoSearch())
    uvicorn.run(create_app(research=research), host="127.0.0.1", port=port, access_log=False)


@contextmanager
def api_process(port: int, stage: str, out: Path, env: dict[str, str]):
    log_path = out / f"{stage}-server.txt"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "scripts.demo_task09", "--serve", stage, "--port", str(port), "--out", str(out)],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base, timeout=1, trust_env=False) as http:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError(f"FastAPI exited during startup. See {log_path.name}.")
                    try:
                        if http.get("/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Timed out waiting for FastAPI.")
            yield process.pid
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def submit(http: httpx.Client, question: str, path: Path) -> dict:
    response = http.post("/api/v1/runs", json={"service": "research", "prompt": question})
    response.raise_for_status()
    body = response.json()
    UUID(body["run_id"])
    assert response.status_code == 202 and response.headers["location"] == body["run_url"]
    save(path, {"status_code": response.status_code, "location": response.headers["location"], "body": body})
    return body


async def read_events(url: str, take: int | None = None) -> list[dict]:
    events = []
    async with asyncio.timeout(20):
        async with websockets.connect(url) as socket:
            async for message in socket:
                events.append(json.loads(message))
                if len(events) == take:
                    break
    return events


def check_report(detail: dict, out: Path) -> None:
    report = ResearchResult.model_validate(detail["final_result"])
    assert report.provider == "mock" and report.verification == "fixture"
    assert report.language == "fr" and report.status == "supported"
    assert report.metrics.sources_read == 3 and report.metrics.citations_valid == 4
    assert any("offset antérieur" in item.claim for item in report.findings)
    assert any("file RabbitMQ classique" in item.claim for item in report.findings)
    assert any("RabbitMQ Streams" in item.claim for item in report.findings)
    texts = {page.url: page.text for page in load_fixture().pages}
    checks = []
    for item in report.findings:
        for citation in item.citations:
            assert citation.quote in texts[citation.url]
            assert item.claim in report.summary
            checks.append({"claim": item.claim, "citation": citation.model_dump(), "quote_in_fixture": True})
    save(out / "verified-fixture-citations.json", checks)


async def database_evidence(dsn: str, cases: list[tuple[dict, dict]]) -> dict:
    engine = open_engine(dsn)
    try:
        result = {}
        async with engine.connect() as conn:
            result["postgresql_version"] = await conn.scalar(text("SHOW server_version"))
            result["migration"] = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            result["pgvector_version"] = await conn.scalar(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))
            assert result["pgvector_version"]
            for links, expected in cases:
                key = UUID(links["run_id"])
                row = (await conn.execute(text(
                    "SELECT status, final_result, error, last_sequence FROM runs WHERE run_id=:key"
                ), {"key": key})).mappings().one()
                assert row["status"] == expected["status"] and row["error"] == expected["error"]
                assert row["final_result"] == expected["final_result"]
                event_count = await conn.scalar(text("SELECT count(*) FROM run_events WHERE run_id=:key"), {"key": key})
                assert event_count == row["last_sequence"]
                result[links["run_id"]] = {
                    "status": row["status"], "event_count": event_count, "jsonb_matches_http": True,
                    "citations": expected["final_result"]["metrics"]["citations_valid"] if row["final_result"] else 0,
                }
        return result
    finally:
        await engine.dispose()


async def exercise(args, out: Path, env: dict[str, str], dsn: str) -> None:
    base = f"http://127.0.0.1:{args.port}"
    ws_base = f"ws://127.0.0.1:{args.port}"
    with httpx.Client(base_url=base, timeout=10, trust_env=False) as http:
        with api_process(args.port, "initial", out, env) as before_pid:
            success = submit(http, QUESTION, out / "http-accepted.json")
            event_url = ws_base + success["events_url"]
            prefix = await read_events(event_url, take=5)
            assert prefix[-1]["event_type"] == "tool.called"
            suffix = await read_events(f"{event_url}?after={prefix[-1]['sequence_number']}")
            events = prefix + suffix
            assert events[-1]["event_type"] == "run.completed"
            assert [event["sequence_number"] for event in events] == list(range(1, len(events) + 1))
            assert all(event["run_id"] == success["run_id"] for event in events)
            assert [event["payload"]["agent_id"] for event in events
                    if event["event_type"] == "agent.completed"] == EXPECTED_AGENTS
            detail = http.get(success["run_url"]).raise_for_status().json()
            trace = http.get(success["trace_url"]).raise_for_status().json()
            assert trace["run"] == detail and trace["events"] == events
            check_report(detail, out)
            save(out / "http-result-before.json", detail)
            save(out / "trace-before.json", trace)
            save(out / "websocket-reconnection.json", {"prefix": prefix, "suffix": suffix})

            failed = submit(http, OUTAGE, out / "outage-accepted.json")
            outage = await read_events(ws_base + failed["events_url"])
            failure = http.get(failed["run_url"]).raise_for_status().json()
            assert [item["event_type"] for item in outage][-3:] == ["tool.failed", "agent.failed", "run.failed"]
            assert failure["status"] == "failed" and failure["final_result"] is None
            assert failure["error"]["error_code"] == "TOOL_EXECUTION_FAILED"
            save(out / "outage-result.json", failure)
            save(out / "outage-websocket.json", outage)

            off_topic = submit(http, OFF_TOPIC, out / "off-topic-accepted.json")
            off_topic_events = await read_events(ws_base + off_topic["events_url"])
            abstention = http.get(off_topic["run_url"]).raise_for_status().json()
            abstention_report = ResearchResult.model_validate(abstention["final_result"])
            assert abstention["status"] == "completed" and abstention_report.status == "insufficient_evidence"
            assert abstention_report.metrics.citations_valid == 0
            assert not (abstention_report.sources or abstention_report.passages or abstention_report.findings)
            assert off_topic_events[-1]["payload"]["final_result"] == abstention["final_result"]
            save(out / "off-topic-result.json", abstention)
            save(out / "off-topic-websocket.json", off_topic_events)

        with api_process(args.port, "restart", out, env) as after_pid:
            after = http.get(success["run_url"]).raise_for_status().json()
            after_trace = http.get(success["trace_url"]).raise_for_status().json()
            assert after == detail and after_trace == trace
            assert http.get(failed["run_url"]).raise_for_status().json() == failure
            assert http.get(off_topic["run_url"]).raise_for_status().json() == abstention
            assert await read_events(ws_base + success["events_url"]) == events
            history = http.get("/api/v1/runs").raise_for_status().json()
            assert {success["run_id"], failed["run_id"], off_topic["run_id"]} <= {item["run_id"] for item in history["items"]}
            assert (out / "restart-provider-calls.txt").read_text(encoding="utf-8") == ""
            save(out / "http-result-after.json", after)
            save(out / "trace-after.json", after_trace)
            cases = [(success, detail), (failed, failure), (off_topic, abstention)]
            save(out / "postgresql.json", await database_evidence(dsn, cases))
            save(out / "replay-check.json", {"before_pid": before_pid, "after_pid": after_pid,
                "identical_result": True, "identical_trace": True, "identical_websocket": True,
                "provider_calls_after_restart": 0, "run_id": success["run_id"], "failed_run_id": failed["run_id"],
                "off_topic_run_id": off_topic["run_id"], "off_topic_result_identical": True})
    print(f"Synthetic Research demo passed. Completed {success['run_id']}; failed {failed['run_id']}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("_task09_delivery/evidence/demo"))
    parser.add_argument("--port", type=int, default=58019)
    parser.add_argument("--compose", action="store_true", help="Start the isolated demo pgvector database on port 55439.")
    parser.add_argument("--serve", choices=["initial", "restart"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.serve:
        serve(args.port, args.serve, out)
        return
    dsn = os.environ.get("MASE_TEST_DATABASE_URL", DEFAULT_DATABASE)
    database = postgres_url(dsn)
    if database.host not in {"localhost", "127.0.0.1", "::1"} or not (database.database or "").endswith("_test"):
        parser.error("The demo requires a dedicated local PostgreSQL database ending in _test.")
    env = {**os.environ, "DATABASE_URL": dsn, "LLM_PROVIDER": "mock", "SEARCH_PROVIDER": "mock", "PYTHONIOENCODING": "utf-8"}
    if args.compose:
        if dsn != DEFAULT_DATABASE:
            parser.error("Use the default test database with --compose, or start your isolated instance separately.")
        env.update(POSTGRES_DB="mase_task09_test", POSTGRES_PORT="55439", POSTGRES_USER="mase", POSTGRES_PASSWORD="mase_local")
        subprocess.run(["docker", "compose", "-p", "mase-task09", "up", "-d", "--wait", "postgres"],
                       env=env, check=True, timeout=180)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True, timeout=45)
    asyncio.run(exercise(args, out, env, dsn))


if __name__ == "__main__":
    main()
