"""Add API-key lookup helper for gateway authentication.

Revision ID: 0002_api_key_lookup_function
Revises: 0001_initial_metadata_rls
Create Date: 2026-05-01
"""

from __future__ import annotations

from alembic import op

revision = "0002_api_key_lookup_function"
down_revision = "0001_initial_metadata_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION lookup_active_api_keys(candidate_prefix text)
        RETURNS TABLE (
            id uuid,
            organization_id uuid,
            agent_id uuid,
            prefix text,
            key_hash text,
            scopes text[],
            expires_at timestamptz
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT
                api_keys.id,
                api_keys.organization_id,
                api_keys.agent_id,
                api_keys.prefix,
                api_keys.key_hash,
                api_keys.scopes,
                api_keys.expires_at
            FROM api_keys
            LEFT JOIN agents ON agents.id = api_keys.agent_id
            WHERE api_keys.prefix = candidate_prefix
              AND api_keys.revoked_at IS NULL
              AND (
                    api_keys.expires_at IS NULL
                    OR api_keys.expires_at > now()
                  )
              AND (
                    api_keys.agent_id IS NULL
                    OR agents.status = 'active'
                  )
        $$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION lookup_active_api_keys(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_active_api_keys(text) TO PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS lookup_active_api_keys(text)")
