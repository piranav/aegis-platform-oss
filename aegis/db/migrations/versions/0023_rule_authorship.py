"""Who last changed each rule, and who published each rule version."""

import sqlalchemy as sa
from alembic import op

revision = "0023_rule_authorship"
down_revision = "0022_first_connected_at"
branch_labels = None
depends_on = None


def upgrade():
    # Earlier migrations create some tables from the current models, so a fresh database
    # may already have these columns.
    op.execute(
        "ALTER TABLE rules ADD COLUMN IF NOT EXISTS updated_by UUID "
        "REFERENCES users(id) ON DELETE SET NULL"
    )
    op.execute("ALTER TABLE rule_versions ADD COLUMN IF NOT EXISTS created_by UUID")
    # Earlier versions recorded no author: credit the rule's creator for its first version
    # and as its last editor. Row security is lifted for the backfill (it spans tenants) and
    # published versions are immutable, so the guard trigger is paused for this one update.
    bind = op.get_bind()
    tables = ("rules", "rule_versions")
    forced = {
        name: bind.scalar(
            sa.text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"), {"t": name}
        )
        for name in tables
    }
    for name in tables:
        op.execute(f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE rules SET updated_by = created_by WHERE updated_by IS NULL")
    op.execute("ALTER TABLE rule_versions DISABLE TRIGGER immutable_rule_versions")
    op.execute(
        """
        UPDATE rule_versions v SET created_by = r.created_by
        FROM rules r
        WHERE r.organization_id = v.organization_id AND r.id = v.rule_id AND v.version = 1
        """
    )
    op.execute("ALTER TABLE rule_versions ENABLE TRIGGER immutable_rule_versions")
    for name in tables:
        if forced[name]:
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")


def downgrade():
    op.drop_column("rule_versions", "created_by")
    op.drop_column("rules", "updated_by")
