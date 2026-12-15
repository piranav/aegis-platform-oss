"""Questions agents ask their users before calls a rule holds for review, and the answers."""

from alembic import op

revision = "0024_action_confirmations"
down_revision = "0023_rule_authorship"
branch_labels = None
depends_on = None

CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade():
    from aegis.db.models import Base
    from aegis.kernel import models as _kernel  # noqa: F401

    bind = op.get_bind()
    Base.metadata.tables["action_confirmations"].create(bind, checkfirst=True)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_action_confirmations_open ON action_confirmations "
        "(organization_id, agent_id, fingerprint) WHERE status IN ('pending', 'approved')"
    )
    op.execute("ALTER TABLE action_confirmations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE action_confirmations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON action_confirmations "
        f"USING (organization_id = {CURRENT_ORG}) WITH CHECK (organization_id = {CURRENT_ORG})"
    )


def downgrade():
    op.drop_table("action_confirmations")
