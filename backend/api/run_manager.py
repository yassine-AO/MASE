"""Own background service executions and write their EventStream to PostgreSQL."""

import asyncio
import logging
from uuid import UUID

from backend.core.message_bus import EventStream
from backend.database.repository import TERMINAL_EVENTS, TraceRepository
from backend.schemas.enums import ErrorCode, ServiceType
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import RunCancelledPayload, RunCompletedEvent, RunFailedPayload
from backend.schemas.run import RunState
from backend.services.brainstorm import BrainstormService
from backend.services.brainstorm.schemas import SynthesisOutput
from backend.services.document_analyzer.analysis import DocumentResult, Mode
from backend.services.document_analyzer.service import DocumentService
from backend.services.research.schemas import ResearchResult
from backend.services.research.service import ResearchService

logger = logging.getLogger(__name__)
RESULT_SCHEMAS = {
    ServiceType.BRAINSTORM: SynthesisOutput,
    ServiceType.DOCUMENT_ANALYZER: DocumentResult,
    ServiceType.RESEARCH: ResearchResult,
}


class RunManager:
    def __init__(self, repository: TraceRepository, brainstorm: BrainstormService,
                 documents: DocumentService, research: ResearchService) -> None:
        self.repository = repository
        self.brainstorm = brainstorm
        self.documents = documents
        self.research = research
        self._writers: set[asyncio.Task[None]] = set()
        self._engines: dict[UUID, asyncio.Task] = {}
        self._stopping = False

    async def submit(self, state: RunState, upload_id: UUID | None, mode: Mode | None) -> None:
        await self.repository.create_run(state)
        task = asyncio.create_task(self._execute(state, upload_id, mode), name=f"trace:{state.run_id}")
        self._writers.add(task)
        task.add_done_callback(self._writers.discard)

    async def stop(self) -> None:
        self._stopping = True
        for task in self._engines.values():
            task.cancel()
        await asyncio.gather(*self._writers)

    async def _execute(self, state: RunState, upload_id: UUID | None, mode: Mode | None) -> None:
        stream = EventStream(state.run_id)
        engine = asyncio.create_task(self._produce(state, stream, upload_id, mode), name=f"{state.service.value}:{state.run_id}")
        try:
            async for event in stream.subscribe():
                if isinstance(event, RunCompletedEvent):
                    # Keep the terminal database state compatible with the public result contract.
                    RESULT_SCHEMAS[state.service].model_validate(event.payload.final_result)
                await self.repository.append(event)
        except asyncio.CancelledError:
            engine.cancel()
            raise
        except Exception as exc:
            logger.error("Trace write failed for %s (%s)", state.run_id, type(exc).__name__)
            engine.cancel()
            try:
                await self.repository.fail_active(state.run_id, "Run trace could not be stored.")
            except Exception as recovery_error:
                logger.error(
                    "Run %s requires startup recovery (%s)", state.run_id, type(recovery_error).__name__,
                )
        finally:
            await asyncio.gather(engine, return_exceptions=True)

    async def _produce(self, state: RunState, stream: EventStream, upload_id: UUID | None, mode: Mode | None) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._engines[state.run_id] = task
        try:
            if self._stopping:
                raise asyncio.CancelledError
            if state.service == ServiceType.DOCUMENT_ANALYZER:
                assert upload_id is not None and mode is not None
                await self.documents.run(state, stream, upload_id, mode)
            elif state.service == ServiceType.RESEARCH:
                await self.research.run(state, stream)
            else:
                await self.brainstorm.run(state.user_input, stream=stream)
        except asyncio.CancelledError:
            self._close_if_open(stream, RunCancelledPayload(reason="Server shutdown."))
        except Exception as exc:
            logger.error("Service execution failed for %s (%s)", state.run_id, type(exc).__name__)
        finally:
            self._engines.pop(state.run_id)
        self._close_if_open(stream, RunFailedPayload(error=ErrorResponse(
            error_code=ErrorCode.INTERNAL_ERROR, message="Run execution failed.", run_id=state.run_id,
        )))

    @staticmethod
    def _close_if_open(stream: EventStream, payload: RunCancelledPayload | RunFailedPayload) -> None:
        history = stream.history()
        if not history or history[-1].event_type not in TERMINAL_EVENTS:
            stream.publish(payload)
