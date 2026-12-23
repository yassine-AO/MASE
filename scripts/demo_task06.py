"""Exercise Task 06 through real HTTP, WebSocket, PostgreSQL and a Uvicorn restart."""

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory
from uuid import UUID

import asyncpg
import httpx
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedOK

from backend.adapters.llm import MockLLMAdapter
from backend.api.main import create_app
from backend.api.settings import Settings
from backend.database.connection import postgres_url
from backend.services.brainstorm import BrainstormService


class GatedMock(MockLLMAdapter):
    """Let the driver prove that a nonterminal event arrives before the LLM returns."""

    def __init__(self, release_file: Path) -> None:
        super().__init__()
        self.release_file = release_file

    async def generate(self, request):
        while not self.release_file.exists():
            await asyncio.sleep(0.02)
        return await super().generate(request)


async def serve(port: int, control: Path, upload_dir: Path) -> None:
    settings = Settings(database_url=Settings.from_env().database_url, upload_dir=upload_dir)
    service = BrainstormService(llm=GatedMock(control / "release"))
    server = uvicorn.Server(uvicorn.Config(create_app(settings, service), host="127.0.0.1", port=port))

    async def wait_for_stop() -> None:
        while not (control / "stop").exists():
            await asyncio.sleep(0.05)
        server.should_exit = True

    stop_task = asyncio.create_task(wait_for_stop())
    try:
        await server.serve()
        if not server.started:
            raise RuntimeError("Uvicorn did not start.")
    finally:
        stop_task.cancel()
        await asyncio.gather(stop_task, return_exceptions=True)


@asynccontextmanager
async def server_process(
    client: httpx.AsyncClient, port: int, output: Path, control: Path, phase: str,
) -> AsyncIterator[tuple[int, dict]]:
    (control / "stop").unlink(missing_ok=True)
    with (output / f"uvicorn-{phase}.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "scripts.demo_task06", "--serve", str(control),
             "--port", str(port), "--output", str(output)],
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            async with asyncio.timeout(15):
                while True:
                    if process.poll() is not None:
                        raise RuntimeError(f"Uvicorn exited during {phase}. See the evidence log.")
                    try:
                        health = await client.get("/health")
                    except httpx.ConnectError:
                        await asyncio.sleep(0.05)
                        continue
                    health.raise_for_status()
                    assert health.json() == {"status": "ok", "service": "mase-v2-backend", "version": "0.1.0"}
                    break
            yield process.pid, health.json()
        finally:
            (control / "stop").touch()
            try:
                exit_code = await asyncio.to_thread(process.wait, 10)
            except subprocess.TimeoutExpired:
                process.terminate()
                await asyncio.to_thread(process.wait, 5)
                raise
            if exit_code != 0:
                raise RuntimeError(f"Uvicorn exited with code {exit_code} during {phase}.")


async def post_run(client: httpx.AsyncClient, prompt: str) -> dict:
    response = await client.post("/api/v1/runs", json={"service": "brainstorm", "prompt": prompt})
    assert response.status_code == 202, response.text
    assert response.headers["Location"] == response.json()["run_url"]
    return response.json()


async def read_run(client: httpx.AsyncClient, links: dict) -> tuple[dict, dict]:
    detail, trace = await asyncio.gather(client.get(links["run_url"]), client.get(links["trace_url"]))
    detail.raise_for_status()
    trace.raise_for_status()
    assert trace.json()["run"] == detail.json()
    return detail.json(), trace.json()


async def read_live(
    client: httpx.AsyncClient, port: int, links: dict, agent_started: asyncio.Event,
) -> list[dict]:
    journal = []
    async with connect(f'ws://127.0.0.1:{port}{links["events_url"]}') as ws:
        try:
            while True:
                event = json.loads(await ws.recv())
                assert event["run_id"] == links["run_id"]
                journal.append(event)
                if event["event_type"] == "agent.started" and not agent_started.is_set():
                    status = (await client.get(links["run_url"])).json()["status"]
                    assert status == "running"
                    agent_started.set()
        except ConnectionClosedOK as closed:
            assert closed.rcvd is not None and closed.rcvd.code == 1000
    assert journal[-1]["event_type"] == "run.completed"
    assert [e["sequence_number"] for e in journal] == list(range(1, len(journal) + 1))
    return journal


async def execute(
    client: httpx.AsyncClient, port: int, links: list[dict], release_file: Path,
) -> list[tuple[dict, dict, list[dict]]]:
    release_file.unlink(missing_ok=True)
    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        gates = [asyncio.Event() for _ in links]
        tasks = [
            group.create_task(read_live(client, port, link, gate))
            for link, gate in zip(links, gates, strict=True)
        ]
        await asyncio.gather(*(gate.wait() for gate in gates))
        release_file.touch()
    results = []
    for link, task in zip(links, tasks, strict=True):
        detail, trace = await read_run(client, link)
        assert detail["status"] == "completed" and detail["final_result"]["recommended_ideas"]
        assert trace["messages"] and trace["metrics"]
        assert trace["events"] == task.result()
        for records in (trace["messages"], trace["metrics"]):
            assert {record["run_id"] for record in records} == {link["run_id"]}
        results.append((detail, trace, task.result()))
    return results


async def postgres_evidence(database_url: str, traces: list[dict]) -> dict:
    dsn = postgres_url(database_url).set(drivername="postgresql")
    conn = await asyncpg.connect(dsn.render_as_string(hide_password=False), timeout=5)
    try:
        rows = []
        for trace in traces:
            run_id = trace["run"]["run_id"]
            row = dict(await conn.fetchrow("""
                SELECT status, last_sequence,
                    jsonb_typeof(final_result->'recommended_ideas') AS recommendations_type,
                    (SELECT count(*) FROM run_messages WHERE run_id = $1) AS messages,
                    (SELECT count(*) FROM run_events WHERE run_id = $1) AS events,
                    (SELECT count(*) FROM run_metrics WHERE run_id = $1) AS metrics
                FROM runs WHERE run_id = $1
            """, UUID(run_id)))
            assert row["status"] == "completed" and row["recommendations_type"] == "array"
            for key in ("messages", "events", "metrics"):
                assert row[key] == len(trace[key])
            rows.append({"run_id": run_id, **row})
        return {
            "server_version": await conn.fetchval("SHOW server_version"),
            "alembic_revision": await conn.fetchval("SELECT version_num FROM alembic_version"),
            "runs": rows,
        }
    finally:
        await conn.close()


async def demo(port: int, output: Path) -> None:
    database_url = Settings.from_env().database_url
    if not database_url:
        raise RuntimeError("Set DATABASE_URL to a migrated PostgreSQL database.")
    output.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
        with TemporaryDirectory(dir=output) as temporary:
            control = Path(temporary)
            release = control / "release"
            async with server_process(client, port, output, control, "before") as (first_pid, health):
                first = await post_run(client, "Suggest ideas for a campus mobility pilot.")
                [(detail, trace, journal)] = await execute(client, port, [first], release)
                pg_before = await postgres_evidence(database_url, [trace])

            async with server_process(client, port, output, control, "after") as (second_pid, _):
                assert first_pid != second_pid
                after_detail, after_trace = await read_run(client, first)
                assert after_detail == detail and after_trace == trace
                pg_after = await postgres_evidence(database_url, [after_trace])
                assert pg_before == pg_after

                release.unlink()
                alpha, beta = await asyncio.gather(
                    post_run(client, "Suggest ALPHA campus concepts."),
                    post_run(client, "Suggest BETA ideas with a feasibility study."),
                )
                concurrent = await execute(client, port, [alpha, beta], release)
                assert alpha["run_id"] != beta["run_id"]
                assert "ALPHA" in concurrent[0][0]["final_result"]["summary"]
                assert "BETA" in concurrent[1][0]["final_result"]["summary"]
                assert "BETA" not in str(concurrent[0][1]) and "ALPHA" not in str(concurrent[1][1])
                pg_concurrent = await postgres_evidence(database_url, [item[1] for item in concurrent])

    evidence = {
        "health": health, "accepted": first, "live_before_completion": True, "websocket": journal,
        "before": {"pid": first_pid, "detail": detail, "trace": trace, "postgres": pg_before},
        "after": {"pid": second_pid, "detail": after_detail, "trace": after_trace, "postgres": pg_after},
        "concurrent": {
            "accepted": [alpha, beta], "websocket": [item[2] for item in concurrent],
            "traces": [item[1] for item in concurrent], "postgres": pg_concurrent,
        },
        "equal_after_restart": True,
    }
    (output / "e2e.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Run {first['run_id']}: {len(journal)} events, equal after restart ({first_pid} -> {second_pid}).")
    print(f"Concurrent runs: {alpha['run_id']}, {beta['run_id']}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=58006)
    parser.add_argument("--output", type=Path, default=Path("_task06_delivery/evidence"))
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        asyncio.run(serve(args.port, args.serve, args.output / "uploads"))
    else:
        asyncio.run(demo(args.port, args.output))


if __name__ == "__main__":
    main()
