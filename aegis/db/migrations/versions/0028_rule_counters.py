"""Counters for rules with a limit, kept in Postgres so every worker shares them and a
restart doesn't reset them (see aegis/rule_counters.py)."""

from alembic import op

revision = "0028_rule_counters"
down_revision = "0027_platform_rules_refresh"
branch_labels = None
depends_on = None

CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade():
    from aegis.db.models import Base
    from aegis.kernel import models as _kernel  # noqa: F401

    bind = op.get_bind()
    Base.metadata.tables["rule_counter_entries"].create(bind, checkfirst=True)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_rule_counter_entries_window ON rule_counter_entries "
        "(organization_id, counter, created_at)"
    )
    op.execute("ALTER TABLE rule_counter_entries ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE rule_counter_entries FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON rule_counter_entries "
        f"USING (organization_id = {CURRENT_ORG}) WITH CHECK (organization_id = {CURRENT_ORG})"
    )


def downgrade():
    op.drop_table("rule_counter_entries")
