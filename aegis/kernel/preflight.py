"""Read-only constraint readiness report: python -m aegis.kernel.preflight --organization UUID."""

import argparse
import asyncio
import json
import os
from uuid import UUID

from sqlalchemy import select, text

from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.kernel.models import OrganizationalUnit
from aegis.kernel.service import Kernel
from aegis.kernel.types import Grant, IdentityContext


async def report(organization_id):
    engine = create_async_engine_from_url(os.environ["DATABASE_URL"])
    try:
        async with create_session_factory(engine)() as session:
            async with session.begin():
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await set_current_org(session, organization_id)
                root = await session.scalar(
                    select(OrganizationalUnit).where(
                        OrganizationalUnit.organization_id == organization_id,
                        OrganizationalUnit.parent_id.is_(None),
                    )
                )
                if root is None:
                    raise RuntimeError("Organization is not provisioned")
                context = IdentityContext(organization_id, grants=(Grant("admin", root.id, True),))
                return await Kernel(session, context).registry_preflight()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", type=UUID, required=True)
    result = asyncio.run(report(parser.parse_args().organization))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
