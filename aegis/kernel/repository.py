"""Authorization persistence boundary; kernel checks can use non-SQL adapters."""

from typing import Protocol
from uuid import UUID

from sqlalchemy import select

from aegis.kernel.models import UnitClosure
from aegis.kernel.types import Grant


class AuthorizationRepository(Protocol):
    async def ancestors(self, organization_id: UUID, unit_id: UUID) -> frozenset[UUID]: ...

    async def descendants(self, organization_id: UUID, unit_ids: set[UUID]) -> set[UUID]: ...

    async def grants(self, organization_id: UUID, user_id: UUID) -> tuple[Grant, ...]: ...


class SQLAlchemyAuthorizationRepository:
    def __init__(self, session):
        self.session = session

    async def ancestors(self, organization_id, unit_id):
        return frozenset(
            await self.session.scalars(
                select(UnitClosure.ancestor_id).where(
                    UnitClosure.organization_id == organization_id,
                    UnitClosure.descendant_id == unit_id,
                )
            )
        )

    async def descendants(self, organization_id, unit_ids):
        return set(
            await self.session.scalars(
                select(UnitClosure.descendant_id).where(
                    UnitClosure.organization_id == organization_id,
                    UnitClosure.ancestor_id.in_(unit_ids),
                )
            )
        )

    async def grants(self, organization_id, user_id):
        from aegis.kernel.models import RoleAssignment

        rows = await self.session.scalars(
            select(RoleAssignment).where(
                RoleAssignment.organization_id == organization_id,
                RoleAssignment.user_id == user_id,
            )
        )
        return tuple(Grant(row.role, row.unit_id, row.descendants, row.own) for row in rows)
