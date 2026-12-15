"""Session and LLM-call telemetry, and session linkage for audited tool calls."""

import sqlalchemy as sa
from alembic import op

revision = "0013_session_telemetry"
down_revision = "0012_subscriptions"
branch_labels = None
depends_on = None

TABLES = ("telemetry_sessions", "llm_calls")
CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade():
    from aegis.db.models import Base
    from aegis.telemetry import models  # noqa: F401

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

    op.add_column("audit_log_cache", sa.Column("session_key", sa.Text(), nullable=True))
    # Rows already cached carry the session id in their payload; surface it so recent
    # sessions show their tool calls immediately. Runs as the migration (owner) role.
    op.execute("""
        UPDATE audit_log_cache
        SET session_key = full_payload -> 'action' -> 'context' ->> 'session_id'
        WHERE session_key IS NULL
          AND full_payload -> 'action' -> 'context' ->> 'session_id' IS NOT NULL
    """)
    op.create_index(
        "ix_audit_session_timestamp",
        "audit_log_cache",
        ["organization_id", "agent_id", "session_key", "timestamp"],
        postgresql_where=sa.text("session_key IS NOT NULL"),
    )


def downgrade():
    op.drop_index("ix_audit_session_timestamp", table_name="audit_log_cache")
    op.drop_column("audit_log_cache", "session_key")
    for name in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {name}")
