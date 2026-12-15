"""Persisted inventory. Every row is tenant scoped under RLS."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aegis.db.models import Base
from aegis.inventory.components import ComponentKind
from aegis.kernel.models import TenantRow

_KINDS = ", ".join(f"'{kind.value}'" for kind in ComponentKind)


class InventoryComponent(TenantRow, Base):
    """An org-wide component, identified by its path (see ``ComponentPath.identity``).

    Components are shared: a ``github`` MCP server used by ten agents is one row with
    ten dependency edges. They are never deleted when an agent stops using them, so
    history and the catalog survive agent churn.
    """

    __tablename__ = "inventory_components"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_inventory_components_org_id"),
        UniqueConstraint("organization_id", "identity", name="uq_inventory_components_identity"),
        ForeignKeyConstraint(
            ["organization_id", "parent_id"],
            ["inventory_components.organization_id", "inventory_components.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(f"kind IN ({_KINDS})", name="ck_inventory_components_kind"),
        CheckConstraint("depth BETWEEN 1 AND 4", name="ck_inventory_components_depth"),
        Index("ix_inventory_components_parent", "organization_id", "parent_id"),
        Index("ix_inventory_components_kind_path", "organization_id", "kind", "path", "id"),
    )

    identity: Mapped[str] = mapped_column(Text, nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Display path, e.g. "github / create_issue"; sorting and search run on it.
    path: Mapped[str] = mapped_column(Text, nullable=False)
    depth: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentDependency(TenantRow, Base):
    """What one agent declares and uses of one component.

    ``declared`` and ``use_count`` are independent: a declared component with no uses
    is excess capability; uses without a declaration are a shadow dependency (common
    for coding assistants, whose tools come from wherever the developer configured them).
    """

    __tablename__ = "agent_dependencies"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "agent_id", "component_id", name="uq_agent_dependencies_edge"
        ),
        ForeignKeyConstraint(
            ["organization_id", "agent_id"],
            ["agents.organization_id", "agents.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "component_id"],
            ["inventory_components.organization_id", "inventory_components.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
        CheckConstraint("use_count >= 0", name="ck_agent_dependencies_use_count"),
        Index("ix_agent_dependencies_component", "organization_id", "component_id"),
        Index("ix_agent_dependencies_unit", "organization_id", "unit_id"),
    )

    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    # Denormalized from the agent so unit-scoped reads filter without a join.
    unit_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    component_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)

    declared: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    declared_scope: Mapped[str | None] = mapped_column(Text)
    first_declared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_declared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Hash of the declared configuration; a change marks ``config_changed_at`` so the
    # dashboard can flag MCP servers whose tool definitions moved under an agent.
    config_hash: Mapped[str | None] = mapped_column(Text)
    config_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    use_count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    first_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
