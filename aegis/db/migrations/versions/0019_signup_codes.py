"""Invite-only organization signup: platform-level signup codes and their redemptions."""

from alembic import op

revision = "0019_signup_codes"
down_revision = "0018_fine_grained_permissions"
branch_labels = None
depends_on = None


def upgrade():
    from aegis.db.models import Base

    bind = op.get_bind()
    # Platform-level (not tenant) tables: signup happens before an organization exists, so
    # there is no row-level tenant policy. Only hashes of codes are stored.
    for name in ("signup_codes", "signup_code_redemptions"):
        Base.metadata.tables[name].create(bind)


def downgrade():
    op.execute("DROP TABLE IF EXISTS signup_code_redemptions")
    op.execute("DROP TABLE IF EXISTS signup_codes")
