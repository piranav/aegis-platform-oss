"""Tenant concepts can be described in words and judged by Jev.

A described concept keeps its description (and what does not count) as its one binding;
see aegis/concepts.py.

Revision ID: 0026_described_concepts
Revises: 0025_admin_owned_company_rules
Create Date: 2026-10-31
"""

from __future__ import annotations

from alembic import op

revision = "0026_described_concepts"
down_revision = "0025_admin_owned_company_rules"
branch_labels = None
depends_on = None

KINDS = (
    "tool",
    "agent",
    "operation",
    "target_entity",
    "path",
    "command",
    "data_category",
    "tool_args_text",
)


def _constraint(kinds: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE tenant_concepts DROP CONSTRAINT IF EXISTS ck_tenant_concepts_kind")
    allowed = ", ".join(f"'{kind}'" for kind in kinds)
    op.execute(
        "ALTER TABLE tenant_concepts "
        f"ADD CONSTRAINT ck_tenant_concepts_kind CHECK (kind IN ({allowed}))"
    )


def upgrade() -> None:
    _constraint((*KINDS, "described"))


def downgrade() -> None:
    op.execute("DELETE FROM tenant_concepts WHERE kind = 'described'")
    _constraint(KINDS)
