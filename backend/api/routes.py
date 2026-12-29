"""Run, trace, history, upload, and event endpoints."""

import asyncio
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import UploadFile

from backend.api.schemas import (
    CreateRun, HistoryPage, RunAccepted, RunDetail, RunReplayResponse, RunSummary, RunTrace,
    StepMetrics, TraceMessage, UploadReceipt,
)
from backend.api.uploads import receive_pdf_form, store_pdf
from backend.core.trace.replay import TraceIntegrityError
from backend.database.models import UploadRow
from backend.database.repository import ACTIVE, TraceRepository
from backend.schemas.enums import RunStatus, ServiceType
from backend.schemas.run import RunState
from backend.services.research.agents import search_query

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger(__name__)
_MAX_SEQUENCE = 2**31 - 1  # PostgreSQL INTEGER used by run_events.sequence_number.


def repository(request: Request) -> TraceRepository:
    repo = request.app.state.repository
    if repo is None:
        raise HTTPException(503, "Trace storage unavailable.")
    return repo


@router.post("/runs", status_code=202)
async def create_run(body: CreateRun, request: Request, response: Response) -> RunAccepted:
    if body.service == ServiceType.DOCUMENT_ANALYZER:
        if not body.upload_id or not body.mode:
            raise HTTPException(422, "Document runs require upload_id and mode.")
        async with repository(request).sessions() as db:
            if not await db.get(UploadRow, body.upload_id):
                raise HTTPException(404, "Unknown upload.")
    elif body.mode or body.upload_id:
        raise HTTPException(422, "Only document runs accept PDF options.")
    elif body.service == ServiceType.RESEARCH:
        try:
            search_query(body.prompt)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    repository(request)
    state = RunState(service=body.service, user_input=body.prompt)
    await request.app.state.run_manager.submit(
        state, body.upload_id, body.mode, policy=body.execution_policy
    )
    run_url = str(request.app.url_path_for("get_run", run_id=state.run_id))
    response.headers["Location"] = run_url
    return RunAccepted(
        run_id=state.run_id, status=state.status, run_url=run_url,
        trace_url=str(request.app.url_path_for("get_trace", run_id=state.run_id)),
        events_url=str(request.app.url_path_for("run_events", run_id=state.run_id)),
    )


@router.get("/runs")
async def list_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    status: RunStatus | None = None,
) -> HistoryPage:
    rows = await repository(request).list_runs(limit + 1, offset, status)
    return HistoryPage(
        items=[RunSummary.model_validate(row) for row in rows[:limit]],
        limit=limit, offset=offset, next_offset=offset + limit if len(rows) > limit else None,
    )


@router.get("/runs/{run_id}")
async def get_run(run_id: UUID, request: Request) -> RunDetail:
    run = await repository(request).get_run(run_id)
    if run is None:
        raise HTTPException(404, "Run not found.")
    return RunDetail.model_validate(run)


@router.get("/runs/{run_id}/trace")
async def get_trace(run_id: UUID, request: Request) -> RunTrace:
    trace = await repository(request).trace(run_id)
    if trace is None:
        raise HTTPException(404, "Run not found.")
    return RunTrace(
        run=RunDetail.model_validate(trace.run),
        messages=[TraceMessage.model_validate(message) for message in trace.messages],
        events=trace.events,
        metrics=[StepMetrics.model_validate(metric) for metric in trace.metrics],
    )


@router.get("/runs/{run_id}/replay")
async def replay_run(
    run_id: UUID,
    request: Request,
    up_to_sequence: Annotated[int | None, Query(ge=0, le=_MAX_SEQUENCE)] = None,
) -> RunReplayResponse:
    try:
        replayed = await repository(request).replay(run_id, up_to_sequence=up_to_sequence)
    except TraceIntegrityError as exc:
        raise HTTPException(422, str(exc)) from None
    if replayed is None:
        raise HTTPException(404, "Run not found.")
    run, snapshot = replayed
    return RunReplayResponse(
        run=RunDetail.model_validate(run),
        replay=snapshot,
    )


@router.post("/uploads", status_code=201, openapi_extra={
    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"],
        "properties": {"file": {"type": "string", "format": "binary"}},
    }}}},
})
async def upload_pdf(request: Request) -> UploadReceipt:
    repo = repository(request)
    settings = request.app.state.settings
    form = await receive_pdf_form(request, settings.max_upload_bytes)
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(422, "A PDF in the file field is required.")
        return UploadReceipt.model_validate(await store_pdf(file, settings, repo))
    finally:
        await form.close()


@router.websocket("/runs/{run_id}/events")
async def run_events(
    websocket: WebSocket, run_id: UUID, after: Annotated[str, Query(pattern=r"^[0-9]+$")] = "0",
) -> None:
    origin = websocket.headers.get("origin")
    if origin is not None and origin != websocket.app.state.settings.frontend_url:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    repo = websocket.app.state.repository
    digits = after.lstrip("0") or "0"
    # Represent arbitrarily large decimals as an out-of-range cursor without parsing them.
    cursor = int(digits) if len(digits) <= len(str(_MAX_SEQUENCE)) else _MAX_SEQUENCE + 1
    try:
        if repo is None:
            await websocket.close(code=1011, reason="Trace storage unavailable.")
            return
        while True:
            run, events = await repo.event_page(run_id, cursor)
            if run is None:
                await websocket.close(code=4404, reason="Run not found.")
                return
            if cursor > run.last_sequence:
                await websocket.close(code=4400, reason="Cursor exceeds the saved sequence.")
                return
            for event in events:
                async with asyncio.timeout(10):
                    await websocket.send_json(event.model_dump(mode="json"))
                cursor = event.sequence_number
            if cursor == run.last_sequence:
                if run.status not in ACTIVE:
                    await websocket.close(code=1000)
                    return
                # Waiting for input also notices a disconnected client without a subscription task.
                try:
                    async with asyncio.timeout(0.1):
                        message = await websocket.receive()
                except TimeoutError:
                    continue
                if message["type"] == "websocket.disconnect":
                    return
                await websocket.close(code=1008, reason="Event stream is read-only.")
                return
    except WebSocketDisconnect:
        return
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning("WebSocket stopped for %s (%s)", run_id, type(exc).__name__)
        try:
            async with asyncio.timeout(1):
                await websocket.close(code=1011, reason="Event delivery unavailable.")
        except (WebSocketDisconnect, OSError, TimeoutError):
            pass
