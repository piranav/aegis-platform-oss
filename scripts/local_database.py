"""Database provisioning for the dedicated local deployment, never external databases."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from datetime import UTC, datetime
from uuid import uuid4

import asyncpg
from sqlalchemy import select

from aegis.api.auth import hash_password
from aegis.db.models import Organization, User
from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.kernel.service import provision_organization
from scripts.local_deploy import STATE, write_private


async def main(command):
    admin = os.environ["AEGIS_LOCAL_ADMIN_URL"]
    if not admin.endswith("@127.0.0.1:55532/aegis"):
        raise RuntimeError("Local provisioning is restricted to the launcher-owned database")
    connection = await asyncpg.connect(admin.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        if command == "prepare":
            if not await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname='aegis_app'"):
                password = os.environ["AEGIS_LOCAL_RUNTIME_PASSWORD"]
                if not re.fullmatch(r"[a-f0-9]+", password):
                    raise RuntimeError("Invalid generated runtime credential")
                await connection.execute(f"CREATE ROLE aegis_app LOGIN PASSWORD '{password}'")
        elif command.endswith("test"):
            database = os.environ["AEGIS_LOCAL_TEST_DATABASE"]
            if not re.fullmatch(r"aegis_verify_[a-f0-9]{32}", database):
                raise RuntimeError("Refusing to modify a non-test database")
            if command == "create-test":
                await connection.execute(f'CREATE DATABASE "{database}"')
            elif command == "drop-test":
                await connection.execute(f'DROP DATABASE "{database}" WITH (FORCE)')
            else:
                await connection.close()
                connection = await asyncpg.connect(
                    admin.replace("postgresql+asyncpg://", "postgresql://").rsplit("/", 1)[0]
                    + "/"
                    + database
                )
                await grant(connection)
        elif command == "grant-and-seed":
            await grant(connection)
    finally:
        await connection.close()
    if command == "grant-and-seed":
        if os.environ.get("AEGIS_LOCAL_SEED_OWNER", "1") == "1":
            await seed()
        else:
            (STATE / "access.json").unlink(missing_ok=True)


async def grant(connection):
    await connection.execute("""
        GRANT USAGE ON SCHEMA public TO aegis_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO aegis_app;
        REVOKE INSERT, UPDATE, DELETE ON role_definitions FROM aegis_app;
        GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO aegis_app;
    """)
    assert not await connection.fetchval(
        "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname='aegis_app'"
    )


async def seed():
    email = "owner@aegis.local"
    password = os.environ["AEGIS_LOCAL_OWNER_PASSWORD"]
    engine = create_async_engine_from_url(os.environ["AEGIS_LOCAL_ADMIN_URL"])
    try:
        async with create_session_factory(engine)() as session:
            async with session.begin():
                existing = await session.scalar(select(User).where(User.email == email))
                if existing is None:
                    org_id, user_id = uuid4(), uuid4()
                    await set_current_org(session, org_id)
                    session.add(
                        Organization(
                            id=org_id,
                            name="Aegis Local",
                            slug="aegis-local",
                            fuseki_dataset=f"tenant-{org_id}",
                            settings={"onboarding_complete": True},
                        )
                    )
                    await session.flush()
                    session.add(
                        User(
                            id=user_id,
                            organization_id=org_id,
                            email=email,
                            password_hash=hash_password(password),
                            role="owner",
                            email_verified_at=datetime.now(UTC),
                        )
                    )
                    await session.flush()
                    await provision_organization(session, org_id, user_id)
        write_private(
            STATE / "access.json",
            json.dumps(
                {"dashboard": "http://localhost:3000", "email": email, "password": password},
                indent=2,
            )
            + "\n",
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
