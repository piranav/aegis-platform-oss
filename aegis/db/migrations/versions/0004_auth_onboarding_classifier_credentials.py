"""Add auth onboarding and tenant classifier credentials.

Revision ID: 0004_auth_onboarding
Revises: 0003_active_agent_api_keys
Create Date: 2026-05-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_auth_onboarding"
down_revision = "0003_active_agent_api_keys"
branch_labels = None
depends_on = None

CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"
TENANT_TABLES = ("email_verification_codes", "classifier_credentials")


def upgrade() -> None:
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True)))

    op.create_table(
        "email_verification_codes",
        _uuid_pk_column(),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        _created_at_column(),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_email_verification_codes_email",
        "email_verification_codes",
        ["email"],
    )
    op.create_index(
        "ix_email_verification_codes_user_active",
        "email_verification_codes",
        ["user_id"],
        postgresql_where=sa.text("consumed_at IS NULL"),
    )

    op.create_table(
        "classifier_credentials",
        _uuid_pk_column(),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("encrypted_api_key", sa.Text(), nullable=False),
        sa.Column("key_fingerprint", sa.Text(), nullable=False),
        sa.Column("key_hint", sa.Text(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _created_at_column(),
        _created_at_column("updated_at"),
        sa.CheckConstraint(
            "provider IN ('openai', 'anthropic')",
            name="ck_classifier_credentials_provider",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "organization_id",
            "provider",
            name="uq_classifier_credentials_org_provider",
        ),
    )

    for table_name in TENANT_TABLES:
        _enable_rls(table_name, "organization_id")

    op.execute(
        """
        CREATE OR REPLACE FUNCTION lookup_dashboard_user(candidate_email text)
        RETURNS TABLE (
            id uuid,
            organization_id uuid,
            email text,
            password_hash text,
            role text,
            email_verified_at timestamptz,
            organization_name text,
            organization_slug text,
            organization_settings jsonb,
            organization_status text
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT
                users.id,
                users.organization_id,
                users.email,
                users.password_hash,
                users.role,
                users.email_verified_at,
                organizations.name AS organization_name,
                organizations.slug AS organization_slug,
                organizations.settings AS organization_settings,
                organizations.status AS organization_status
            FROM users
            JOIN organizations ON organizations.id = users.organization_id
            WHERE lower(users.email) = lower(candidate_email)
            LIMIT 1
        $$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION lookup_dashboard_user(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_dashboard_user(text) TO PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS lookup_dashboard_user(text)")

    for table_name in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table_name}")
        op.execute(f"ALTER TABLE {table_name} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY")

    op.drop_table("classifier_credentials")
    op.drop_index(
        "ix_email_verification_codes_user_active",
        table_name="email_verification_codes",
    )
    op.drop_index("ix_email_verification_codes_email", table_name="email_verification_codes")
    op.drop_table("email_verification_codes")
    op.drop_column("users", "email_verified_at")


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
