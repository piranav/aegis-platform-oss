"""Compatibility entrypoint for local metadata bootstrap.

Demo tenant seeding was intentionally removed from the local stack. New local
databases now start empty so signup/onboarding exercises the production path.
"""

from __future__ import annotations

import asyncio


async def seed_demo(database_url: str | None = None) -> None:
    """No-op retained for callers that still import the old demo seeder."""

    del database_url


def main() -> None:
    asyncio.run(seed_demo())


if __name__ == "__main__":
    main()
