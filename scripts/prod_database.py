"""Provision the runtime database role for a hosted deployment (e.g. Supabase).

    python -m scripts.prod_database prepare   # create/rotate the aegis_app role
    python -m scripts.prod_database grant     # after every migration

Connects with MIGRATION_DATABASE_URL (the database owner, `postgres` on Supabase). The API
itself connects as `aegis_app`, which never has superuser or BYPASSRLS, so row-level tenant
policies always apply. On Supabase the `anon`/`authenticated` roles used by its auto-generated
Data API are stripped of access to Aegis tables and functions.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys

import asyncpg

RUNTIME_ROLE = "aegis_app"
SUPABASE_API_ROLES = ("anon", "authenticated")


def _dsn(url: str) -> str:
    dsn = re.sub(r"^postgresql\+asyncpg://", "postgresql://", url)
    return re.sub(r"([?&])ssl=", r"\1sslmode=", dsn)


async def prepare(connection: asyncpg.Connection) -> None:
    password = os.environ["AEGIS_APP_DB_PASSWORD"]
    if not re.fullmatch(r"[A-Za-z0-9]{24,}", password):
        raise SystemExit("AEGIS_APP_DB_PASSWORD must be 24+ letters/digits (see bin/init-env)")
    exists = await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", RUNTIME_ROLE)
    # Role DDL can't take bind parameters; the password is validated above.
    if exists:
        # Only a superuser may restate SUPERUSER (even NOSUPERUSER), and hosted owners
        # such as Supabase's `postgres` aren't superusers. Attributes are set at creation
        # and checked by `grant`; here only the login and password are kept in sync.
        await connection.execute(f"ALTER ROLE {RUNTIME_ROLE} LOGIN PASSWORD '{password}'")
    else:
        await connection.execute(
            f"CREATE ROLE {RUNTIME_ROLE} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE "
            f"PASSWORD '{password}'"
        )
    print(f"{'updated' if exists else 'created'} role {RUNTIME_ROLE}")


async def grant(connection: asyncpg.Connection) -> None:
    await connection.execute(f"""
        GRANT USAGE ON SCHEMA public TO {RUNTIME_ROLE};
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {RUNTIME_ROLE};
        REVOKE INSERT, UPDATE, DELETE ON role_definitions FROM {RUNTIME_ROLE};
        GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {RUNTIME_ROLE};
        GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO {RUNTIME_ROLE};
        REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
    """)
    present = [
        role
        for role in SUPABASE_API_ROLES
        if await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role)
    ]
    if present:
        roles = ", ".join(present)
        await connection.execute(f"""
            REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {roles};
            REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {roles};
            REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM {roles};
            ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {roles};
            ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {roles};
            ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM {roles};
        """)
        print(f"revoked Data API access for {roles}")
    unsafe = await connection.fetchval(
        "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=$1", RUNTIME_ROLE
    )
    if unsafe is None:
        raise SystemExit(f"role {RUNTIME_ROLE} is missing; run `prepare` first")
    if unsafe:
        raise SystemExit(f"role {RUNTIME_ROLE} must not be superuser or bypass RLS")
    print(f"granted {RUNTIME_ROLE}")


async def main(command: str) -> None:
    connection = await asyncpg.connect(_dsn(os.environ["MIGRATION_DATABASE_URL"]))
    try:
        async with connection.transaction():
            if command == "prepare":
                await prepare(connection)
            elif command == "grant":
                await grant(connection)
            else:
                raise SystemExit(__doc__)
    finally:
        await connection.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else ""))
