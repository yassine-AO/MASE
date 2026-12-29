"""Reproducible end-to-end demonstration for Task 10 (Trace Replay & Execution Limits)."""

import argparse
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

import asyncpg
import httpx
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedOK

from backend.adapters.llm import BaseLLMAdapter, LLMRequest, LLMResponse, MockLLMAdapter
from backend.api.main import create_app
from backend.api.settings import Settings
from backend.core.orchestrator import PricingCatalog
from backend.database.connection import postgres_url
from backend.services.brainstorm import BrainstormService

TERMINAL = {"run.completed", "run.failed", "run.cancelled"}


class _DemoMockLLM(MockLLMAdapter):
    """Configurable mock LLM that can simulate slow calls on specific prompts."""

    async def generate(self, request: LLMRequest) -> LLMResponse:
        prompt_text = "\n".join(m.content for m in request.messages)
        if "[DEMO_SLOW]" in prompt_text:
            await asyncio.sleep(0.12)
        return await super().generate(request)


class _ForbiddenLLM(BaseLLMAdapter):
    """Instrumented adapter that proves zero LLM calls happen during replay."""

    async def generate(self, request: LLMRequest) -> LLMResponse:
        raise RuntimeError("Forbidden LLM invocation during replay-only server mode!")


async def serve(port: int, control: Path, upload_dir: Path, mode: str) -> None:
    settings = Settings(database_url=Settings.from_env().database_url, upload_dir=upload_dir)
    pricing = PricingCatalog.synthetic_test_catalog(
        provider="mock",
        model="mock-llm-v1",
        input_price_per_million_usd=1.0,
        output_price_per_million_usd=2.0,
    )
    llm: BaseLLMAdapter = _ForbiddenLLM() if mode == "replay_only" else _DemoMockLLM()
    service = BrainstormService(llm=llm, pricing=pricing)
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, service, pricing=pricing), host="127.0.0.1", port=port)
    )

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
    client: httpx.AsyncClient, port: int, output: Path, control: Path, phase: str, mode: str
) -> AsyncIterator[int]:
    (control / "stop").unlink(missing_ok=True)
    with (output / f"uvicorn-{phase}.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "scripts.demo_task10",
                "--serve",
                str(control),
                "--port",
                str(port),
                "--output",
                str(output),
                "--mode",
                mode,
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            async with asyncio.timeout(15):
                while True:
                    if process.poll() is not None:
                        raise RuntimeError(f"Uvicorn exited during {phase}.")
                    try:
                        health = await client.get("/health")
                    except httpx.ConnectError:
                        await asyncio.sleep(0.05)
                        continue
                    health.raise_for_status()
                    break
            yield process.pid
        finally:
            (control / "stop").touch()
            exit_code = await asyncio.to_thread(process.wait, 10)
            if exit_code != 0:
                raise RuntimeError(f"Uvicorn exited with code {exit_code} during {phase}.")


async def _post_run(client: httpx.AsyncClient, prompt: str, policy: dict | None = None) -> dict:
    body: dict = {"service": "brainstorm", "prompt": prompt}
    if policy is not None:
        body["execution_policy"] = policy
    response = await client.post("/api/v1/runs", json=body)
    assert response.status_code == 202, response.text
    return response.json()


async def _collect_ws(port: int, events_url: str) -> list[dict]:
    items = []
    async with connect(f"ws://127.0.0.1:{port}{events_url}") as ws:
        try:
            while True:
                items.append(json.loads(await ws.recv()))
        except ConnectionClosedOK as closed:
            assert closed.rcvd is not None and closed.rcvd.code == 1000
    return items


async def _pg_rows(database_url: str, run_ids: list[str]) -> list[dict]:
    dsn = postgres_url(database_url).set(drivername="postgresql")
    conn = await asyncpg.connect(dsn.render_as_string(hide_password=False), timeout=5)
    try:
        rows = []
        for rid in run_ids:
            row = await conn.fetchrow(
                """
                SELECT run_id::text, status, last_sequence,
                       execution_policy IS NOT NULL AS has_policy,
                       execution_summary IS NOT NULL AS has_summary,
                       (SELECT count(*) FROM run_events WHERE run_id = $1) AS event_count,
                       (SELECT count(*) FROM run_messages WHERE run_id = $1) AS message_count,
                       (SELECT count(*) FROM run_metrics WHERE run_id = $1) AS metric_count
                FROM runs WHERE run_id = $1
                """,
                UUID(rid),
            )
            rows.append(dict(row))
        return rows
    finally:
        await conn.close()


async def run_demo(port: int, output: Path) -> None:
    database_url = Settings.from_env().database_url
    if not database_url:
        raise RuntimeError("Set DATABASE_URL to a migrated PostgreSQL database.")
    output.mkdir(parents=True, exist_ok=True)

    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
        with TemporaryDirectory(dir=output) as temporary:
            control = Path(temporary)

            # Live phase: Scenarios A, C, D, E
            async with server_process(client, port, output, control, "live", "normal") as pid_live:
                # Scenario A: Normal execution with all 4 metrics
                run_a = await _post_run(
                    client,
                    "Compare campus mobility options with a feasibility study.",
                    {"max_llm_calls": 10, "max_tokens": 50000, "max_cost_usd": 1.0, "run_timeout_seconds": 30.0},
                )
                ws_a = await _collect_ws(port, run_a["events_url"])
                trace_a_before = (await client.get(run_a["trace_url"])).json()
                replay_a_before = (await client.get(f"/api/v1/runs/{run_a['run_id']}/replay")).json()
                sum_a = trace_a_before["run"]["execution_summary"]
                assert trace_a_before["run"]["status"] == "completed"
                assert sum_a["duration_ms"] >= 0
                assert sum_a["total_tokens"] > 0
                assert sum_a["llm_calls"] == 4
                assert sum_a["cost_known"] is True and sum_a["estimated_cost_usd"] > 0

                # Scenario C: Budget exceeded
                run_c = await _post_run(
                    client,
                    "Propose campus energy ideas.",
                    {"max_llm_calls": 1, "max_tokens": 50000},
                )
                ws_c = await _collect_ws(port, run_c["events_url"])
                trace_c = (await client.get(run_c["trace_url"])).json()
                assert trace_c["run"]["status"] == "failed"
                assert trace_c["run"]["error"]["error_code"] == "LLM_CALL_LIMIT_EXCEEDED"
                assert trace_c["run"]["execution_summary"]["llm_calls_blocked"] == 1

                # Scenario D: Global timeout
                run_d = await _post_run(
                    client,
                    "[DEMO_SLOW] Propose slow campus ideas with a feasibility study.",
                    {"timeout_seconds": 0.25, "run_timeout_seconds": 0.25, "max_retries": 0},
                )
                ws_d = await _collect_ws(port, run_d["events_url"])
                trace_d = (await client.get(run_d["trace_url"])).json()
                assert trace_d["run"]["status"] == "failed"
                assert trace_d["run"]["error"]["error_code"] == "GLOBAL_TIMEOUT_ERROR"

                # Scenario E: Concurrent runs with distinct budgets
                run_e1, run_e2 = await asyncio.gather(
                    _post_run(client, "ALPHA concurrent limited", {"max_llm_calls": 1}),
                    _post_run(client, "BETA concurrent healthy", {"max_llm_calls": 6}),
                )
                ws_e1, ws_e2 = await asyncio.gather(
                    _collect_ws(port, run_e1["events_url"]),
                    _collect_ws(port, run_e2["events_url"]),
                )
                trace_e1 = (await client.get(run_e1["trace_url"])).json()
                trace_e2 = (await client.get(run_e2["trace_url"])).json()
                assert trace_e1["run"]["status"] == "failed"
                assert trace_e1["run"]["error"]["error_code"] == "LLM_CALL_LIMIT_EXCEEDED"
                assert trace_e2["run"]["status"] == "completed"

            # Scenario B: Restart Uvicorn in replay_only mode (ForbiddenLLM raises on any LLM call)
            async with server_process(client, port, output, control, "replay", "replay_only") as pid_replay:
                assert pid_live != pid_replay
                trace_a_after = (await client.get(run_a["trace_url"])).json()
                replay_a_after = (await client.get(f"/api/v1/runs/{run_a['run_id']}/replay")).json()
                replay_d_after = (await client.get(f"/api/v1/runs/{run_d['run_id']}/replay")).json()
                ws_a_replay = await _collect_ws(port, run_a["events_url"])
                assert trace_a_after == trace_a_before
                assert replay_a_after == replay_a_before
                assert ws_a_replay == ws_a
                assert replay_d_after["replay"]["error"]["error_code"] == "GLOBAL_TIMEOUT_ERROR"

    pg_summary = await _pg_rows(
        database_url,
        [run_a["run_id"], run_c["run_id"], run_d["run_id"], run_e1["run_id"], run_e2["run_id"]],
    )
    evidence = {
        "pids": {"live": pid_live, "replay_only": pid_replay},
        "scenario_a_normal": {"accepted": run_a, "summary": sum_a, "event_count": len(ws_a)},
        "scenario_b_replay": {
            "equal_trace_after_restart": trace_a_after == trace_a_before,
            "equal_replay_after_restart": replay_a_after == replay_a_before,
            "equal_ws_after_restart": ws_a_replay == ws_a,
            "zero_llm_calls_enforced": True,
        },
        "scenario_c_budget": {
            "accepted": run_c,
            "error": trace_c["run"]["error"],
            "summary": trace_c["run"]["execution_summary"],
            "ws_events": len(ws_c),
        },
        "scenario_d_timeout": {
            "accepted": run_d,
            "error": trace_d["run"]["error"],
            "partial_events": len(ws_d),
            "replay_status": replay_d_after["replay"]["status"],
        },
        "scenario_e_concurrency": {
            "limited": {"run_id": run_e1["run_id"], "status": trace_e1["run"]["status"], "ws_events": len(ws_e1)},
            "healthy": {"run_id": run_e2["run_id"], "status": trace_e2["run"]["status"], "ws_events": len(ws_e2)},
        },
        "postgres": pg_summary,
    }
    (output / "demo_e2e.json").write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Task 10 demo succeeded ({pid_live} -> {pid_replay}): 5/5 scenarios verified.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=58010)
    parser.add_argument("--output", type=Path, default=Path("_task10_delivery/evidence"))
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--mode", default="normal", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        asyncio.run(serve(args.port, args.serve, args.output / "uploads", args.mode))
    else:
        asyncio.run(run_demo(args.port, args.output))


if __name__ == "__main__":
    main()
