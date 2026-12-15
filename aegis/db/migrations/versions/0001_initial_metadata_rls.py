"""Initial PostgreSQL metadata schema with RLS.

Revision ID: 0001_initial_metadata_rls
Revises:
Create Date: 2026-04-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial_metadata_rls"
down_revision = None
branch_labels = None
depends_on = None

CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"
TENANT_TABLES = ("users", "agents", "api_keys", "rules", "audit_log_cache")


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')

    op.create_table(
        "organizations",
        _uuid_pk_column(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("fuseki_dataset", sa.Text(), nullable=False),
        sa.Column("tier", sa.Text(), nullable=False, server_default=sa.text("'free'")),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'active'")),
        _created_at_column(),
        sa.Column(
            "settings",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.CheckConstraint("tier IN ('free', 'pro', 'enterprise')", name="ck_organizations_tier"),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'deleted')",
            name="ck_organizations_status",
        ),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
        sa.UniqueConstraint("fuseki_dataset", name="uq_organizations_fuseki_dataset"),
    )

    op.create_table(
        "users",
        _uuid_pk_column(),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("mfa_secret", sa.Text(), nullable=True),
        _created_at_column(),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'auditor', 'viewer')",
            name="ck_users_role",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "agents",
        _uuid_pk_column(),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("framework", sa.Text(), nullable=True),
        sa.Column("authorized_by", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'active'")),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        _created_at_column(),
        sa.CheckConstraint(
            "status IN ('active', 'disabled', 'archived')",
            name="ck_agents_status",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "name", name="uq_agents_organization_name"),
    )

    op.create_table(
        "api_keys",
        _uuid_pk_column(),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column(
            "scopes",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("ARRAY['evaluate']::text[]"),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        _created_at_column(),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_api_keys_prefix_active",
        "api_keys",
        ["prefix"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "rules",
        _uuid_pk_column(),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("dsl_source", sa.Text(), nullable=False),
        sa.Column("shape_iri", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        _created_at_column("updated_at"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "name", name="uq_rules_organization_name"),
    )

    op.create_table(
        "audit_log_cache",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("tool_name", sa.Text(), nullable=False),
        sa.Column("action_types", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("risk_level", sa.Text(), nullable=True),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("violations", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("full_payload", postgresql.JSONB(), nullable=True),
        sa.CheckConstraint(
            "decision IN ('allow', 'deny', 'escalate')",
            name="ck_audit_log_cache_decision",
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_audit_log_cache_org_decision_non_allow",
        "audit_log_cache",
        ["organization_id", "decision"],
        postgresql_where=sa.text("decision != 'allow'"),
    )
    op.create_index(
        "ix_audit_log_cache_action_types_gin",
        "audit_log_cache",
        ["action_types"],
        postgresql_using="gin",
    )
    op.execute(
        "CREATE INDEX ix_audit_log_cache_org_timestamp "
        "ON audit_log_cache (organization_id, timestamp DESC)"
    )

    _enable_rls("organizations", "id")
    for table_name in TENANT_TABLES:
        _enable_rls(table_name, "organization_id")


def downgrade() -> None:
    for table_name in (*TENANT_TABLES, "organizations"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table_name}")
        op.execute(f"ALTER TABLE {table_name} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY")

    op.drop_index("ix_audit_log_cache_org_timestamp", table_name="audit_log_cache")
    op.drop_index("ix_audit_log_cache_action_types_gin", table_name="audit_log_cache")
    op.drop_index("ix_audit_log_cache_org_decision_non_allow", table_name="audit_log_cache")
    op.drop_table("audit_log_cache")
    op.drop_table("rules")
    op.drop_index("ix_api_keys_prefix_active", table_name="api_keys")
    op.drop_table("api_keys")
    op.drop_table("agents")
    op.drop_table("users")
    op.drop_table("organizations")


def _enable_rls(table_name: str, tenant_column: str) -> None:
    op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table_name}
        USING ({tenant_column} = {CURRENT_ORG})
        WITH CHECK ({tenant_column} = {CURRENT_ORG})
        """
    )


def _uuid_pk_column(name: str = "id") -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("uuid_generate_v4()"),
    )


def _created_at_column(name: str = "created_at") -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )
