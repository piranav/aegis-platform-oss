"""Agent inventory: org-wide components and per-agent dependency edges."""

from alembic import op

revision = "0014_agent_inventory"
down_revision = "0013_session_telemetry"
branch_labels = None
depends_on = None

TABLES = ("inventory_components", "agent_dependencies")
CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade():
    from aegis.db.models import Base
    from aegis.inventory import models  # noqa: F401

    bind = op.get_bind()
    for name in TABLES:
        Base.metadata.tables[name].create(bind)
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {name} "
            f"USING (organization_id = {CURRENT_ORG}) "
            f"WITH CHECK (organization_id = {CURRENT_ORG})"
        )


def downgrade():
    for name in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {name}")
