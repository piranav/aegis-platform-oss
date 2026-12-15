"""Mark silent coding-assistant subscriptions disconnected and email reminders.

Run on a schedule (for example every 15 minutes) with the runtime database role, or
set AEGIS_SUBSCRIPTION_MONITOR_INTERVAL_SECONDS to run it inside the API process.
"""

from __future__ import annotations

import asyncio
import logging

from aegis.api.db import create_gateway_engine
from aegis.api.email import EmailService
from aegis.api.settings import ApiSettings
from aegis.db.session import create_session_factory
from aegis.kernel.subscriptions import run_monitor

logger = logging.getLogger(__name__)


async def run_subscription_monitor(settings: ApiSettings | None = None) -> dict[str, int]:
    settings = settings or ApiSettings.from_env()
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is required")
    engine = create_gateway_engine(settings.database_url)
    try:
        return await run_monitor(create_session_factory(engine), EmailService(settings), settings)
    finally:
        await engine.dispose()


async def monitor_forever(session_factory, settings: ApiSettings) -> None:
    email = EmailService(settings)
    while True:
        try:
            summary = await run_monitor(session_factory, email, settings)
            if any(summary.values()):
                logger.info("Subscription monitor: %s", summary)
        except Exception:  # noqa: BLE001 - keep the loop alive across transient failures
            logger.exception("Subscription monitor run failed")
        await asyncio.sleep(settings.subscription_monitor_interval_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logger.info("Subscription monitor completed: %s", asyncio.run(run_subscription_monitor()))


if __name__ == "__main__":
    main()
