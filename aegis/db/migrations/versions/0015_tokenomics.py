"""Tokenomics: tool-call links, per-session token drivers, and organization model prices."""

from alembic import op

revision = "0015_tokenomics"
down_revision = "0014_agent_inventory"
branch_labels = None
depends_on = None

TABLES = ("llm_tool_calls", "session_token_drivers", "model_price_overrides")
CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade():
    from aegis.db.models import Base
    from aegis.pricing import models as _pricing  # noqa: F401
    from aegis.telemetry import models as _telemetry  # noqa: F401
    from aegis.tokenomics import models as _tokenomics  # noqa: F401

    # 0013 creates llm_calls from the current model, so a fresh database already has
    # the column; existing databases get it here.
    op.execute("ALTER TABLE llm_calls ADD COLUMN IF NOT EXISTS parent_tool_call_id TEXT")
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
    op.execute("ALTER TABLE llm_calls DROP COLUMN IF EXISTS parent_tool_call_id")
