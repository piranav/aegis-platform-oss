"""PostgreSQL RLS acceptance tests for the metadata schema."""

# ruff: noqa: E402

from __future__ import annotations

import os
import socket
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import pytest

sa = pytest.importorskip("sqlalchemy")
pytest.importorskip("asyncpg")
alembic_command = pytest.importorskip("alembic.command")
alembic_config = pytest.importorskip("alembic.config")

from sqlalchemy import select, text

from aegis.db.models import Agent, ApiKey, AuditLogCache, Organization, Rule, User
from aegis.db.session import (
    create_async_engine_from_url,
    create_session_factory,
    tenant_connection,
    tenant_session,
)
from aegis.kernel.models import OrganizationalUnit
from aegis.kernel.service import provision_organization

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATABASE_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("RLS_DATABASE_URL")
ORG_A = UUID("10000000-0000-0000-0000-000000000001")
ORG_B = UUID("10000000-0000-0000-0000-000000000002")


def _postgres_tcp_reachable(url: str, *, timeout_s: float = 3.0) -> bool:
    """Best-effort check so we skip instead of waiting for asyncpg connect to time out."""

    normalized = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    try:
        parsed = urlparse(normalized)
    except ValueError:
        return False
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


_SKIP_RLS = not DATABASE_URL or not _postgres_tcp_reachable(DATABASE_URL)

pytestmark = [
    pytest.mark.rls,
    pytest.mark.skipif(
        _SKIP_RLS,
        reason=(
            "Set TEST_DATABASE_URL or RLS_DATABASE_URL and ensure PostgreSQL accepts TCP "
            "connections at that host:port (e.g. start Docker Postgres locally)."
        ),
    ),
]


@pytest.fixture(scope="module")
def migrated_database_url() -> str:
    assert DATABASE_URL is not None
    url = _async_database_url(DATABASE_URL)
    cfg = alembic_config.Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    alembic_command.upgrade(cfg, "head")
    return url


@pytest.fixture()
async def rls_engine(migrated_database_url: str):
    engine = create_async_engine_from_url(migrated_database_url)
    await _delete_org(engine, ORG_A)
    await _delete_org(engine, ORG_B)
    await _seed_org(engine, ORG_A, "alpha")
    await _seed_org(engine, ORG_B, "beta")
    try:
        yield engine
    finally:
        await _delete_org(engine, ORG_A)
        await _delete_org(engine, ORG_B)
        await engine.dispose()


async def test_raw_sql_without_tenant_context_returns_zero_rows(rls_engine) -> None:
    async with rls_engine.connect() as connection:
        for table_name in (
            "organizations",
            "users",
            "agents",
            "api_keys",
            "rules",
            "audit_log_cache",
            "constraint_packs",
            "constraint_pack_versions",
            "constraint_pack_assignments",
        ):
            count = await connection.scalar(text(f"SELECT count(*) FROM {table_name}"))
            assert count == 0


async def test_raw_sql_tenant_context_hides_other_tenant_rows(rls_engine) -> None:
    async with tenant_connection(rls_engine, ORG_A) as connection:
        assert await _count(connection, "organizations") == 1
        assert await _count(connection, "users") == 1
        assert await _count(connection, "agents") == 1
        assert await _count(connection, "api_keys") == 1
        assert await _count(connection, "rules") == 1
        assert await _count(connection, "audit_log_cache") == 1

        leaked = await connection.scalar(
            text("SELECT count(*) FROM agents WHERE organization_id = :org_id"),
            {"org_id": str(ORG_B)},
        )
        assert leaked == 0

    async with tenant_connection(rls_engine, ORG_B) as connection:
        assert await _count(connection, "organizations") == 1
        leaked = await connection.scalar(
            text("SELECT count(*) FROM users WHERE organization_id = :org_id"),
            {"org_id": str(ORG_A)},
        )
        assert leaked == 0


async def test_orm_queries_respect_tenant_context(rls_engine) -> None:
    session_factory = create_session_factory(rls_engine)

    async with tenant_session(session_factory, ORG_A) as session:
        orgs = (await session.scalars(select(Organization))).all()
        users = (await session.scalars(select(User))).all()
        agents = (await session.scalars(select(Agent))).all()
        keys = (await session.scalars(select(ApiKey))).all()
        rules = (await session.scalars(select(Rule))).all()
        audits = (await session.scalars(select(AuditLogCache))).all()

    assert [org.slug for org in orgs] == ["alpha"]
    assert [user.email for user in users] == ["owner@alpha.test"]
    assert [agent.name for agent in agents] == ["alpha-agent"]
    assert len(keys) == 1
    assert [rule.name for rule in rules] == ["alpha-rule"]
    assert [audit.tool_name for audit in audits] == ["alpha_tool"]

    async with tenant_session(session_factory, ORG_B) as session:
        agents = (await session.scalars(select(Agent))).all()
        users = (await session.scalars(select(User))).all()

    assert [agent.name for agent in agents] == ["beta-agent"]
    assert [user.email for user in users] == ["owner@beta.test"]


async def test_orm_queries_without_tenant_context_return_zero_rows(rls_engine) -> None:
    session_factory = create_session_factory(rls_engine)

    async with session_factory() as session:
        assert (await session.scalars(select(Organization))).all() == []
        assert (await session.scalars(select(User))).all() == []
        assert (await session.scalars(select(Agent))).all() == []
        assert (await session.scalars(select(ApiKey))).all() == []
        assert (await session.scalars(select(Rule))).all() == []
        assert (await session.scalars(select(AuditLogCache))).all() == []


async def _seed_org(engine, org_id: UUID, slug: str) -> None:
    session_factory = create_session_factory(engine)
    async with tenant_session(session_factory, org_id) as session:
        session.add(
            Organization(
                id=org_id,
                name=f"{slug.title()} Org",
                slug=slug,
                fuseki_dataset=f"tenant-{org_id}",
                tier="pro",
            )
        )
        user = User(
            id=uuid4(),
            organization_id=org_id,
            email=f"owner@{slug}.test",
            password_hash="$argon2id$v=19$test$hash",
            role="owner",
        )
        session.add(user)
        await session.flush()
        # These low-level fixtures exercise metadata isolation, not registry import.
        # Immutable registry versions are covered by isolated kernel acceptance tests.
        from unittest.mock import AsyncMock, patch

        with patch("aegis.kernel.service.provision_platform_constraints", new=AsyncMock()):
            await provision_organization(session, org_id, user.id)
        root = await session.scalar(
            select(OrganizationalUnit).where(OrganizationalUnit.organization_id == org_id)
        )
        agent = Agent(
            id=uuid4(),
            organization_id=org_id,
            unit_id=root.id,
            owner_id=user.id,
            name=f"{slug}-agent",
            framework="openai-agents",
            authorized_by="test",
        )
        session.add_all([user, agent])
        await session.flush()
        session.add_all(
            [
                ApiKey(
                    id=uuid4(),
                    organization_id=org_id,
                    agent_id=agent.id,
                    prefix=f"{slug[:4]}_key",
                    key_hash="$argon2id$v=19$test$key",
                ),
                Rule(
                    id=uuid4(),
                    organization_id=org_id,
                    name=f"{slug}-rule",
                    dsl_source="deny when action is DestructiveAction",
                    shape_iri=f"http://aegis.dev/test/{slug}/shape",
                    created_by=user.id,
                ),
                AuditLogCache(
                    id=uuid4(),
                    organization_id=org_id,
                    agent_id=agent.id,
                    tool_name=f"{slug}_tool",
                    action_types=["aegis:Action"],
                    risk_level="low",
                    decision="allow",
                    violations=[],
                    timestamp=datetime.now(UTC),
                    full_payload={"slug": slug},
                ),
            ]
        )


async def _delete_org(engine, org_id: UUID) -> None:
    async with tenant_connection(engine, org_id) as connection:
        user_ids = list(
            (
                await connection.execute(
                    text("SELECT id FROM users WHERE organization_id=:org"), {"org": org_id}
                )
            ).scalars()
        )
        for table in (
            "role_assignments",
            "agents",
            "memberships",
            "unit_closure",
            "organizational_units",
            "governance_state",
        ):
            await connection.execute(
                text(f"DELETE FROM {table} WHERE organization_id=:org"), {"org": org_id}
            )
        for user_id in user_ids:
            await connection.execute(text("DELETE FROM users WHERE id=:id"), {"id": user_id})
        await connection.execute(
            text("DELETE FROM organizations WHERE id = :org_id"),
            {"org_id": str(org_id)},
        )


async def _count(connection, table_name: str) -> int:
    value = await connection.scalar(text(f"SELECT count(*) FROM {table_name}"))
    assert value is not None
    return int(value)


def _async_database_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url
