"""Async PostgreSQL connection helpers with transaction-local tenant context."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_async_engine_from_url(database_url: str, **kwargs) -> AsyncEngine:
    """Create an async SQLAlchemy engine for PostgreSQL metadata access."""

    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return create_async_engine(database_url, pool_pre_ping=True, **kwargs)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create the default async session factory used by Aegis services."""

    return async_sessionmaker(engine, expire_on_commit=False)


async def set_current_org(bind: AsyncConnection | AsyncSession, org_id: UUID) -> None:
    """Set the tenant id for the current transaction only.

    PostgreSQL RLS policies read this value via ``current_setting('app.current_org', true)``.
    The ``true`` argument to ``set_config`` makes it equivalent to ``SET LOCAL`` so pooled
    connections do not retain tenant context after commit or rollback.
    """

    await bind.execute(
        text("SELECT set_config('app.current_org', :org_id, true)"),
        {"org_id": str(org_id)},
    )


@asynccontextmanager
async def tenant_session(
    session_factory: async_sessionmaker[AsyncSession],
    org_id: UUID,
) -> AsyncIterator[AsyncSession]:
    """Yield an async ORM session with RLS scoped to ``org_id``."""

    async with session_factory() as session:
        async with session.begin():
            await set_current_org(session, org_id)
            yield session


@asynccontextmanager
async def tenant_connection(
    engine: AsyncEngine,
    org_id: UUID,
) -> AsyncIterator[AsyncConnection]:
    """Yield an async connection with RLS scoped to ``org_id``."""

    async with engine.begin() as connection:
        await set_current_org(connection, org_id)
        yield connection
