import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.adapters.llm import create_llm_adapter
from backend.api.routes import router
from backend.api.run_manager import RunManager
from backend.api.settings import Settings
from backend.core.orchestrator.pricing import PricingCatalog
from backend.database.connection import open_engine
from backend.database.repository import TraceRepository
from backend.services.document_analyzer.index import DocumentIndex
from backend.services.document_analyzer.service import DocumentService
from backend.services.brainstorm import BrainstormService
from backend.services.research.service import ResearchService

logger = logging.getLogger(__name__)
_WRITER_LOCK = 6135206001


def create_app(
    settings: Settings | None = None,
    brainstorm: BrainstormService | None = None,
    *,
    research: ResearchService | None = None,
    pricing: PricingCatalog | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings.from_env()

    @asynccontextmanager
    async def lifespan(api: FastAPI) -> AsyncIterator[None]:
        if settings.database_url is None:
            yield
            return
        engine = open_engine(settings.database_url)
        try:
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                locked = await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _WRITER_LOCK})
                if not locked:
                    raise RuntimeError("The trace database already has an active API process.")
                try:
                    repo = TraceRepository(async_sessionmaker(engine, expire_on_commit=False))
                    await repo.recover_interrupted()
                    service = (
                        brainstorm
                        if brainstorm is not None
                        else BrainstormService(llm=create_llm_adapter(), pricing=pricing, hybrid=True)
                    )
                    index = DocumentIndex(repo.sessions, settings.upload_dir.resolve())
                    research_service = research if research is not None else ResearchService(service.llm)
                    manager = RunManager(
                        repo,
                        service,
                        DocumentService(index, service.llm),
                        research_service,
                        pricing=pricing,
                    )
                    api.state.repository = repo
                    api.state.run_manager = manager
                    try:
                        yield
                    finally:
                        await manager.stop()
                        api.state.repository = None
                        api.state.run_manager = None
                finally:
                    await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _WRITER_LOCK})
        except (SQLAlchemyError, OSError, TimeoutError):
            raise RuntimeError("Trace storage unavailable. Check PostgreSQL and apply migrations.") from None
        finally:
            await engine.dispose()

    api = FastAPI(
        title="MASE V2 API",
        description="Multi-Agent Simulation Engine with Learned Routing",
        version="0.1.0",
        lifespan=lifespan,
    )
    api.state.settings = settings
    api.state.repository = None
    api.state.run_manager = None
    api.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_url],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    api.add_exception_handler(RequestValidationError, invalid_request)
    for error in (SQLAlchemyError, OSError, TimeoutError):
        api.add_exception_handler(error, storage_unavailable)
    api.add_api_route("/health", health_check, methods=["GET"])
    api.include_router(router)
    return api


async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default error body can include the original user input.
    return JSONResponse(status_code=422, content={"detail": "Invalid request parameters or body."})


async def storage_unavailable(request: Request, exc: Exception) -> JSONResponse:
    logger.warning("Request storage failure (%s)", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Storage unavailable."})


def health_check() -> dict[str, str]:
    """Return basic service health status."""
    return {
        "status": "ok",
        "service": "mase-v2-backend",
        "version": "0.1.0",
    }


app = create_app()
