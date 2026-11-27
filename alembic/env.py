"""Alembic environment: async engine (psycopg 3) + run_sync, URL read from app settings."""

import asyncio
import sys
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from app.core.config import get_settings
from app.database.models import Base

config = context.config


def include_object(obj, name, type_, reflected, compare_to):  # type: ignore[no-untyped-def]
    """The ivfflat index only exists where pgvector does (see the ai_workforce migration)."""
    return not (type_ == "index" and name == "ix_knowledge_chunks_embedding")


def compare_type(context, inspected_column, metadata_column, inspected_type, metadata_type):  # type: ignore[no-untyped-def]
    """knowledge_chunks.embedding is vector(768) or REAL[] depending on the database: never report it as a change."""
    if metadata_column.table.name == "knowledge_chunks" and metadata_column.name == "embedding":
        return False
    return None  # everything else: the default comparison

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Read the URL straight from settings instead of config.set_main_option():
# the URL-encoded password contains '%', which ConfigParser would try to interpolate.
DATABASE_URL = get_settings().database_url


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting (alembic upgrade head --sql)."""
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=compare_type,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Synchronous migration body, executed inside the async connection via run_sync."""
    context.configure(
        connection=connection, target_metadata=target_metadata, compare_type=compare_type, include_object=include_object
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an AsyncEngine, open a connection and run migrations through run_sync."""
    connectable = create_async_engine(DATABASE_URL, poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations against the live database."""
    if sys.platform == "win32":  # psycopg async cannot run on the default ProactorEventLoop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
