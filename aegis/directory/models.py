"""Persisted directory connections and the people synced from them. All tenant scoped."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aegis.db.models import Base
from aegis.kernel.models import TenantRow

PROVIDERS = ("google", "microsoft", "scim", "csv")


class DirectoryConnection(TenantRow, Base):
    """One connected directory. ``settings`` holds role mapping and sync behavior."""

    __tablename__ = "directory_connections"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('google', 'microsoft', 'scim', 'csv')", name="ck_directory_provider"
        ),
        CheckConstraint(
            "status IN ('active', 'error', 'disconnected')", name="ck_directory_status"
        ),
        UniqueConstraint("organization_id", "id"),
        Index("ix_directory_connections_scim_token", "scim_token_hash", unique=True),
    )
    provider: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))
    # Google customer domain, Microsoft tenant id, or a label for SCIM/CSV.
    external_tenant: Mapped[str | None] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(Text)
    # Google refresh token, encrypted with the platform secret cipher.
    credentials_encrypted: Mapped[str | None] = mapped_column(Text)
    scim_token_hash: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    connected_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    last_error: Mapped[str | None] = mapped_column(Text)


class DirectoryUser(TenantRow, Base):
    """A person as the directory last described them, linked to an Aegis account if any."""

    __tablename__ = "directory_users"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended', 'removed')", name="ck_directory_user_status"
        ),
        UniqueConstraint("connection_id", "external_id"),
        Index("ix_directory_users_connection_email", "connection_id", "email"),
    )
    connection_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("directory_connections.id", ondelete="CASCADE")
    )
    external_id: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))
    department: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    org_unit_path: Mapped[str | None] = mapped_column(Text)
    groups: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'::text[]")
    )
    # Explicit per-person role/team (from CSV columns); overrides mapping rules.
    role_override: Mapped[str | None] = mapped_column(Text)
    unit_override: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # Raw SCIM resource, so GETs return what the identity provider last sent.
    scim_resource: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DirectoryGroup(TenantRow, Base):
    """A group pushed by a SCIM client. Google and Microsoft groups are read at sync time."""

    __tablename__ = "directory_groups"
    __table_args__ = (UniqueConstraint("connection_id", "display_name"),)
    connection_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("directory_connections.id", ondelete="CASCADE")
    )
    external_id: Mapped[str | None] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    member_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'::text[]")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
