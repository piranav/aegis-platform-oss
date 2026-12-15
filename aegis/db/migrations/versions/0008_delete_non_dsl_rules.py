"""Delete non-DSL rule rows.

Revision ID: 0008_delete_non_dsl_rules
Revises: 0007_tenant_concepts
Create Date: 2026-05-07
"""

from __future__ import annotations

from alembic import op

revision = "0008_delete_non_dsl_rules"
down_revision = "0007_tenant_concepts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenant_concepts DROP CONSTRAINT IF EXISTS ck_tenant_concepts_kind")
    op.execute(
        """
        ALTER TABLE tenant_concepts
        ADD CONSTRAINT ck_tenant_concepts_kind
        CHECK (
          kind IN (
            'tool',
            'agent',
            'operation',
            'target_entity',
            'path',
            'command',
            'data_category',
            'tool_args_text'
          )
        )
        """
    )
    op.execute(
        """
        DELETE FROM rules
        WHERE ltrim(dsl_source) NOT LIKE 'policy %'
          AND ltrim(dsl_source) NOT LIKE 'concept %'
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE tenant_concepts DROP CONSTRAINT IF EXISTS ck_tenant_concepts_kind")
    op.execute(
        """
        ALTER TABLE tenant_concepts
        ADD CONSTRAINT ck_tenant_concepts_kind
        CHECK (kind IN ('tool', 'agent', 'target_entity', 'path', 'command', 'tool_args_text'))
        """
    )
    # Deleted loose-SHACL rows cannot be reconstructed.
    pass
