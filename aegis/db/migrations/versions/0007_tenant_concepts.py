"""Add supervised tenant concept registry.

Revision ID: 0007_tenant_concepts
Revises: 0006_agent_sdk_sessions
Create Date: 2026-05-06
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_tenant_concepts"
down_revision = "0006_agent_sdk_sessions"
branch_labels = None
depends_on = None

CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "tenant_concepts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("uuid_generate_v4()"),
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "bindings",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "aliases",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "positive_examples",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "negative_examples",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("source_prompt", sa.Text()),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'approved'")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "kind IN ('tool', 'agent', 'target_entity', 'path', 'command', 'tool_args_text')",
            name="ck_tenant_concepts_kind",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'archived')",
            name="ck_tenant_concepts_status",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint(
            "organization_id",
            "label",
            "kind",
            name="uq_tenant_concepts_org_label_kind",
        ),
    )
    op.create_index(
        "ix_tenant_concepts_org_status",
        "tenant_concepts",
        ["organization_id", "status"],
    )
    op.execute("ALTER TABLE tenant_concepts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_concepts FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON tenant_concepts
        USING (organization_id = {CURRENT_ORG})
        WITH CHECK (organization_id = {CURRENT_ORG})
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON tenant_concepts")
    op.execute("ALTER TABLE tenant_concepts NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_concepts DISABLE ROW LEVEL SECURITY")
    op.drop_index("ix_tenant_concepts_org_status", table_name="tenant_concepts")
    op.drop_table("tenant_concepts")
