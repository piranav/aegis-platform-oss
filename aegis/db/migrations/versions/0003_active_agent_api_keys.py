"""Require active agents during API-key lookup.

Revision ID: 0003_active_agent_api_keys
Revises: 0002_api_key_lookup_function
Create Date: 2026-05-03
"""

from __future__ import annotations

from alembic import op

revision = "0003_active_agent_api_keys"
down_revision = "0002_api_key_lookup_function"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(_lookup_function_sql(require_active_agent=True))
    op.execute("REVOKE ALL ON FUNCTION lookup_active_api_keys(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_active_api_keys(text) TO PUBLIC")


def downgrade() -> None:
    op.execute(_lookup_function_sql(require_active_agent=False))
    op.execute("REVOKE ALL ON FUNCTION lookup_active_api_keys(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_active_api_keys(text) TO PUBLIC")


def _lookup_function_sql(*, require_active_agent: bool) -> str:
    join_clause = (
        "LEFT JOIN agents ON agents.id = api_keys.agent_id" if require_active_agent else ""
    )
    active_clause = (
        """
              AND (
                    api_keys.agent_id IS NULL
                    OR agents.status = 'active'
                  )
        """
        if require_active_agent
        else ""
    )
    return f"""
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
            {join_clause}
            WHERE api_keys.prefix = candidate_prefix
              AND api_keys.revoked_at IS NULL
              AND (
                    api_keys.expires_at IS NULL
                    OR api_keys.expires_at > now()
                  )
              {active_clause}
        $$;
        """
