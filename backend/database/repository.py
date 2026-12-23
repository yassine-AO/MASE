"""Durable event journal and its transactional read models."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.database.models import EventRow, MessageRow, MetricRow, RunRow, UploadRow
from backend.schemas import events
from backend.schemas.enums import ErrorCode, EventType, RunStatus, utc_now
from backend.schemas.errors import ErrorResponse
from backend.schemas.run import RunState

ACTIVE = (RunStatus.PENDING, RunStatus.RUNNING)
TERMINAL_EVENTS = {
    EventType.RUN_COMPLETED: RunStatus.COMPLETED,
    EventType.RUN_FAILED: RunStatus.FAILED,
    EventType.RUN_CANCELLED: RunStatus.CANCELLED,
}
HISTORY_COLUMNS = (
    RunRow.run_id, RunRow.service, RunRow.plan_id, RunRow.status, RunRow.created_at,
    RunRow.updated_at, RunRow.started_at, RunRow.completed_at,
)


@dataclass
class TraceRows:
    run: RunRow
    messages: list[MessageRow]
    events: list[events.TraceEvent]
    metrics: list[MetricRow]


class TraceRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def create_run(self, state: RunState) -> None:
        async with self.sessions.begin() as db:
            db.add(RunRow(
                run_id=state.run_id, service=state.service, user_input=state.user_input,
                status=state.status, created_at=state.created_at,
                updated_at=state.updated_at, run_metadata={}, last_sequence=0,
            ))

    async def get_run(self, run_id: UUID) -> RunRow | None:
        async with self.sessions() as db:
            return await db.get(RunRow, run_id)

    async def list_runs(
        self, limit: int, offset: int, status: RunStatus | None,
    ) -> Sequence[RowMapping]:
        query = select(*HISTORY_COLUMNS).order_by(
            RunRow.created_at.desc(), RunRow.run_id.desc(),
        )
        if status is not None:
            query = query.where(RunRow.status == status)
        async with self.sessions() as db:
            result = await db.execute(query.limit(limit).offset(offset))
            return result.mappings().all()

    async def append(self, event: events.TraceEvent) -> None:
        async with self.sessions.begin() as db:
            run = await db.get(RunRow, event.run_id, with_for_update=True)
            if run is None or run.status not in ACTIVE:
                raise ValueError("Expected an active run.")
            self._record(db, run, event)

            if isinstance(event, events.AgentStartedEvent):
                payload = event.payload
                metric = await db.get(MetricRow, (run.run_id, payload.step_id))
                if metric is None:
                    db.add(MetricRow(
                        run_id=run.run_id, step_id=payload.step_id,
                        agent_id=payload.agent_id, attempts=1,
                    ))
                else:
                    metric.attempts += 1
                    metric.metrics = None
            elif isinstance(event, (events.AgentCompletedEvent, events.AgentFailedEvent)):
                metric = await db.get(MetricRow, (run.run_id, event.payload.step_id))
                if metric is None or metric.agent_id != event.payload.agent_id:
                    raise ValueError("Expected a started agent attempt.")
                measured = event.payload.metrics
                metric.metrics = measured.model_dump(mode="json") if measured is not None else None

    @staticmethod
    def _record(db: AsyncSession, run: RunRow, event: events.TraceEvent) -> None:
        if event.sequence_number != run.last_sequence + 1:
            raise ValueError("Expected the next run event sequence.")
        db.add(EventRow(
            event_id=event.event_id, run_id=run.run_id, sequence_number=event.sequence_number,
            event_type=event.event_type, timestamp=event.timestamp,
            payload=event.payload.model_dump(mode="json"),
        ))
        run.last_sequence = event.sequence_number
        run.updated_at = max(run.updated_at, event.timestamp)
        if isinstance(event, events.PlanSelectedEvent):
            run.plan_id = event.payload.plan_id
        elif isinstance(event, events.RunStartedEvent):
            run.status = RunStatus.RUNNING
            run.started_at = run.updated_at
        elif isinstance(event, events.MessageSentEvent):
            db.add(MessageRow(
                run_id=run.run_id, sequence_number=event.sequence_number,
                timestamp=event.timestamp, **event.payload.model_dump(),
            ))
        elif event.event_type in TERMINAL_EVENTS:
            run.status = TERMINAL_EVENTS[event.event_type]
            run.completed_at = run.updated_at
            if isinstance(event, events.RunCompletedEvent):
                run.final_result = event.payload.final_result
            elif isinstance(event, events.RunFailedEvent):
                run.error = event.payload.error.model_dump(mode="json")

    async def fail_active(self, run_id: UUID, message: str) -> None:
        """Close the durable prefix using the next available sequence."""
        async with self.sessions.begin() as db:
            run = await db.get(RunRow, run_id, with_for_update=True)
            if run is not None and run.status in ACTIVE:
                self._record(db, run, events.RunFailedEvent(
                    run_id=run_id, sequence_number=run.last_sequence + 1,
                    timestamp=utc_now(), payload=events.RunFailedPayload(
                        error=ErrorResponse(
                            error_code=ErrorCode.INTERNAL_ERROR, message=message, run_id=run_id,
                        ),
                    ),
                ))

    async def recover_interrupted(self) -> None:
        async with self.sessions() as db:
            run_ids = (await db.scalars(select(RunRow.run_id).where(RunRow.status.in_(ACTIVE)))).all()
        for run_id in run_ids:
            await self.fail_active(run_id, "Run interrupted by a server restart.")

    async def event_page(
        self, run_id: UUID, after: int,
    ) -> tuple[RunRow | None, list[events.TraceEvent]]:
        async with self.sessions() as db:
            run = await db.get(RunRow, run_id)
            if run is None or after > run.last_sequence:
                return run, []
            return run, await self._events(db, run, after=after, limit=100)

    async def trace(self, run_id: UUID) -> TraceRows | None:
        async with self.sessions.begin() as db:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            run = await db.get(RunRow, run_id)
            if run is None:
                return None
            messages = await db.scalars(select(MessageRow).where(
                MessageRow.run_id == run_id,
            ).order_by(MessageRow.sequence_number))
            metrics = await db.scalars(select(MetricRow).where(
                MetricRow.run_id == run_id,
            ).order_by(MetricRow.step_id))
            return TraceRows(run, list(messages), await self._events(db, run), list(metrics))

    @staticmethod
    async def _events(
        db: AsyncSession, run: RunRow, *, after: int = 0, limit: int | None = None,
    ) -> list[events.TraceEvent]:
        rows = await db.scalars(select(EventRow).where(
            EventRow.run_id == run.run_id,
            EventRow.sequence_number > after,
            EventRow.sequence_number <= run.last_sequence,
        ).order_by(EventRow.sequence_number).limit(limit))
        return [
            events.TraceEventAdapter.validate_python({
                "event_id": event.event_id, "run_id": event.run_id,
                "sequence_number": event.sequence_number, "event_type": event.event_type,
                "timestamp": event.timestamp, "payload": event.payload,
            })
            for event in rows
        ]

    async def store_upload(self, upload: UploadRow) -> None:
        async with self.sessions.begin() as db:
            db.add(upload)
