"""Maintenance operations require a dedicated database maintenance identity."""

from sqlalchemy import delete, select, text

from aegis.db.models import AuditLogCache
from aegis.kernel.models import EvaluationSnapshot
from aegis.kernel.types import KernelError


class AuditMaintenance:
    def __init__(self, session):
        self.session = session

    async def authorize(self):
        allowed = await self.session.scalar(
            text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user")
        )
        if not allowed:
            raise KernelError(
                403, "Audit retention requires a dedicated maintenance database role"
            )

    async def expired_events(self, cutoff, batch_size):
        await self.authorize()
        return list(
            await self.session.scalars(
                select(AuditLogCache)
                .where(AuditLogCache.timestamp < cutoff)
                .order_by(AuditLogCache.timestamp.asc())
                .limit(batch_size)
            )
        )

    async def prune_snapshots(self, now):
        await self.authorize()
        await self.session.execute(
            delete(EvaluationSnapshot).where(EvaluationSnapshot.expires_at <= now)
        )

    async def prune(self, ids, now):
        await self.authorize()
        result = await self.session.execute(delete(AuditLogCache).where(AuditLogCache.id.in_(ids)))
        await self.session.execute(
            delete(EvaluationSnapshot).where(EvaluationSnapshot.expires_at <= now)
        )
        return int(result.rowcount or 0)
