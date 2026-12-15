"""Pull Google Workspace and Microsoft 365 directories and invite or deprovision people.

Set AEGIS_DIRECTORY_SYNC_INTERVAL_SECONDS (for example 900) to run it inside the API process.
SCIM directories are pushed by the identity provider and don't need this job.
"""

from __future__ import annotations

import asyncio
import logging

from aegis.directory.service import sync_all

logger = logging.getLogger(__name__)


async def sync_forever(session_factory, settings, cipher, email_service) -> None:
    while True:
        try:
            totals = await sync_all(session_factory, settings, cipher, email_service)
            if totals["connections"]:
                logger.info("Directory sync: %s", totals)
        except Exception:  # noqa: BLE001 - keep the loop alive across transient failures
            logger.exception("Directory sync run failed")
        await asyncio.sleep(settings.directory_sync_interval_seconds)
