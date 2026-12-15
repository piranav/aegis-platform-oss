"""Archive and prune old audit cache rows.

Intended for a nightly cron/Kubernetes CronJob. Fuseki remains the audit source
of truth; this job only trims the hot PostgreSQL cache after archiving JSONL.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from aegis.api.db import create_gateway_engine
from aegis.api.settings import ApiSettings
from aegis.db.models import AuditLogCache
from aegis.db.session import create_session_factory
from aegis.kernel.maintenance import AuditMaintenance

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuditRetentionResult:
    archived: int
    deleted: int
    object_key: str | None


async def run_audit_retention(
    settings: ApiSettings | None = None,
    *,
    s3_client: Any | None = None,
    now: datetime | None = None,
    batch_size: int = 10_000,
) -> AuditRetentionResult:
    settings = settings or ApiSettings.from_env()
    database_url = settings.maintenance_database_url or settings.database_url
    if not database_url:
        raise RuntimeError("AEGIS_MAINTENANCE_DATABASE_URL or DATABASE_URL is required")
    if not settings.audit_archive_s3_bucket:
        raise RuntimeError("AEGIS_AUDIT_ARCHIVE_S3_BUCKET is required")

    clock = now or datetime.now(UTC)
    cutoff = clock - timedelta(days=settings.audit_retention_days)
    engine = create_gateway_engine(database_url)
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            maintenance = AuditMaintenance(session)
            rows = await maintenance.expired_events(cutoff, batch_size)
            if not rows:
                await maintenance.prune_snapshots(clock)
                await session.commit()
                return AuditRetentionResult(archived=0, deleted=0, object_key=None)

            body = _jsonl_gzip(rows)
            key = _archive_key(settings, clock)
            client = s3_client or _create_s3_client(settings)
            await asyncio.to_thread(
                client.put_object,
                Bucket=settings.audit_archive_s3_bucket,
                Key=key,
                Body=body,
                ContentType="application/jsonl",
                ContentEncoding="gzip",
            )

            ids = [row.id for row in rows]
            deleted = await maintenance.prune(ids, clock)
            await session.commit()
            logger.info(
                "Archived and pruned audit cache rows",
                extra={"count": deleted, "key": key},
            )
            return AuditRetentionResult(archived=len(rows), deleted=deleted, object_key=key)
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    result = asyncio.run(run_audit_retention())
    logger.info(
        "Audit retention completed",
        extra={
            "archived": result.archived,
            "deleted": result.deleted,
            "object_key": result.object_key,
        },
    )


def _jsonl_gzip(rows: list[AuditLogCache]) -> bytes:
    lines = "\n".join(json.dumps(_row_payload(row), separators=(",", ":")) for row in rows)
    return gzip.compress((lines + "\n").encode())


def _row_payload(row: AuditLogCache) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "organization_id": str(row.organization_id),
        "agent_id": str(row.agent_id) if row.agent_id is not None else None,
        "unit_id": str(row.unit_id) if row.unit_id is not None else None,
        "tool_name": row.tool_name,
        "action_types": list(row.action_types or ()),
        "risk_level": row.risk_level,
        "decision": row.decision,
        "violations": list(row.violations or ()),
        "timestamp": row.timestamp.isoformat(),
        "full_payload": row.full_payload or {},
    }


def _archive_key(settings: ApiSettings, now: datetime) -> str:
    prefix = settings.audit_archive_s3_prefix.strip("/")
    stamp = now.strftime("%Y/%m/%d/%H%M%S")
    return f"{prefix}/{stamp}-audit-log-cache.jsonl.gz"


def _create_s3_client(settings: ApiSettings):
    import boto3

    kwargs: dict[str, Any] = {}
    if settings.audit_archive_s3_endpoint_url:
        kwargs["endpoint_url"] = settings.audit_archive_s3_endpoint_url
    if settings.audit_archive_s3_region:
        kwargs["region_name"] = settings.audit_archive_s3_region
    if settings.audit_archive_s3_access_key_id:
        kwargs["aws_access_key_id"] = settings.audit_archive_s3_access_key_id
    if settings.audit_archive_s3_secret_access_key:
        kwargs["aws_secret_access_key"] = settings.audit_archive_s3_secret_access_key
    return boto3.client("s3", **kwargs)
