"""Local Docker stack bootstrap helpers for Aegis development."""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import text

from aegis.api.auth import make_test_jwt
from aegis.db.session import create_async_engine_from_url
from aegis.storage.fuseki import FusekiBackend

DEFAULT_DATABASE_URL = "postgresql+asyncpg://aegis:aegis@127.0.0.1:55432/aegis"
DEFAULT_FUSEKI_URL = "http://127.0.0.1:3030"
DEFAULT_JWT_SECRET = "aegis-local-secret"
DEFAULT_VALKEY_URL = "redis://127.0.0.1:6379/0"
DEFAULT_LOCAL_ORG = UUID("00000000-0000-0000-0000-000000000001")


def admin_token(
    *,
    org_id: UUID = DEFAULT_LOCAL_ORG,
    secret: str = DEFAULT_JWT_SECRET,
    hours: int = 24,
) -> str:
    expires_at = datetime.now(UTC) + timedelta(hours=hours)
    return make_test_jwt(
        {
            "org_id": str(org_id),
            "sub": "local-admin@aegis.dev",
            "role": "admin",
            "scopes": ["*"],
            "exp": int(expires_at.timestamp()),
        },
        secret,
    )


async def bootstrap(database_url: str, fuseki_url: str) -> None:
    """Validate local services without seeding demo tenant data."""

    del database_url, fuseki_url


async def reset(database_url: str, fuseki_url: str) -> None:
    engine = create_async_engine_from_url(database_url)
    tenant_ids = []
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text("SELECT id FROM organizations"))
            tenant_ids = [row.id for row in result]
            await connection.execute(
                text(
                    """
                    TRUNCATE
                        audit_log_cache,
                        api_keys,
                        agents,
                        rules,
                        email_verification_codes,
                        users,
                        organizations
                    RESTART IDENTITY CASCADE
                    """
                )
            )
    finally:
        await engine.dispose()

    backend = FusekiBackend(
        fuseki_url,
        admin_username="admin",
        admin_password="aegis",
    )
    try:
        dataset_names = []
        response = await backend._client.get(  # noqa: SLF001
            f"{fuseki_url.rstrip('/')}/$/datasets",
            auth=backend._admin_auth(),  # noqa: SLF001
        )
        if response.status_code == 200:
            payload = response.json()
            dataset_names = [
                item.get("ds.name", "").strip("/")
                for item in payload.get("datasets", [])
                if item.get("ds.name", "").strip("/").startswith("tenant-")
            ]
        for tenant_id in tenant_ids:
            await backend.delete_tenant(tenant_id)
        for dataset in dataset_names:
            await backend._client.delete(  # noqa: SLF001
                f"{fuseki_url.rstrip('/')}/$/datasets/{dataset}",
                auth=backend._admin_auth(),  # noqa: SLF001
            )
    finally:
        await backend.aclose()


def print_env(secret: str) -> None:
    print(f"DATABASE_URL={DEFAULT_DATABASE_URL}")
    print(f"FUSEKI_URL={DEFAULT_FUSEKI_URL}")
    print("FUSEKI_ADMIN_USERNAME=admin")
    print("FUSEKI_ADMIN_PASSWORD=aegis")
    print(f"VALKEY_URL={DEFAULT_VALKEY_URL}")
    print(f"AEGIS_JWT_SECRET={secret}")
    print(f"AEGIS_SECRET_ENCRYPTION_KEY={secret}-encryption")
    print("AEGIS_CLASSIFIER_PROVIDER=pattern")
    print("AEGIS_ALLOW_CONSOLE_EMAIL=true")
    print("AEGIS_API_URL=http://127.0.0.1:8080")
    print("NEXT_PUBLIC_AEGIS_API_URL=http://127.0.0.1:8080")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["bootstrap", "reset", "token", "env"])
    parser.add_argument("--database-url", default=DEFAULT_DATABASE_URL)
    parser.add_argument("--fuseki-url", default=DEFAULT_FUSEKI_URL)
    parser.add_argument("--secret", default=DEFAULT_JWT_SECRET)
    args = parser.parse_args()

    if args.command == "bootstrap":
        asyncio.run(bootstrap(args.database_url, args.fuseki_url))
    elif args.command == "reset":
        asyncio.run(reset(args.database_url, args.fuseki_url))
    elif args.command == "token":
        print(admin_token(secret=args.secret))
    else:
        print_env(args.secret)


if __name__ == "__main__":
    main()
