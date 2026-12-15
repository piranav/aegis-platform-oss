"""When each subscription first connected: coding-assistant usage is tracked from then."""

import sqlalchemy as sa
from alembic import op

revision = "0022_first_connected_at"
down_revision = "0021_token_driver_days"
branch_labels = None
depends_on = None


def upgrade():
    # 0012 creates the table from the current model, so a fresh database has the column.
    op.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS first_connected_at TIMESTAMPTZ")
    # The earliest recorded connect, else the current connection. Row security is lifted
    # for the backfill (it spans tenants) and put back exactly as it was.
    bind = op.get_bind()
    tables = ("subscriptions", "administrative_audit")
    forced = {
        name: bind.scalar(
            sa.text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"), {"t": name}
        )
        for name in tables
    }
    for name in tables:
        op.execute(f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        UPDATE subscriptions s SET first_connected_at = LEAST(
            s.connected_at,
            (SELECT min(a.created_at) FROM administrative_audit a
             WHERE a.organization_id = s.organization_id
               AND a.action = 'subscription.connect' AND a.resource_id = s.id)
        )
        WHERE s.connected_at IS NOT NULL
        """
    )
    for name in tables:
        if forced[name]:
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")


def downgrade():
    op.drop_column("subscriptions", "first_connected_at")
