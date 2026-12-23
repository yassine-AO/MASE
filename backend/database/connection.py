"""Asynchronous PostgreSQL connection settings shared with Alembic."""

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def postgres_url(value: str) -> URL:
    try:
        url = make_url(value)
    except ArgumentError:
        raise ValueError("Invalid DATABASE_URL.") from None
    if url.drivername not in {"postgresql", "postgresql+asyncpg"}:
        raise ValueError("DATABASE_URL must use PostgreSQL with asyncpg.")
    return url.set(drivername="postgresql+asyncpg")


def open_engine(value: str) -> AsyncEngine:
    return create_async_engine(
        postgres_url(value),
        pool_pre_ping=True,
        pool_timeout=5,
        connect_args={"timeout": 5, "command_timeout": 10},
        hide_parameters=True,
    )
