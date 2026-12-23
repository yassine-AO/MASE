"""Run migrations against the configured PostgreSQL database."""

import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from backend.api.settings import Settings
from backend.database.connection import open_engine, postgres_url
from backend.database.models import Base

database_url = Settings.from_env().database_url
if database_url is None:
    raise RuntimeError("Set DATABASE_URL before running migrations.")


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def migrate_online() -> None:
    engine = open_engine(database_url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(url=postgres_url(database_url), target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(migrate_online())
