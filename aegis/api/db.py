"""Database setup helpers for the API gateway."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from aegis.db.session import create_async_engine_from_url, create_session_factory


def create_gateway_engine(database_url: str) -> AsyncEngine:
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return create_async_engine_from_url(database_url)


def create_gateway_session_factory(database_url: str) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(create_gateway_engine(database_url))
