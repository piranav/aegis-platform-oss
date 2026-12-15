"""Allow IT to delegate rule publishing without granting administration."""

from alembic import op

revision = "0011_rule_author"
down_revision = "0010_constraint_registry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        INSERT INTO role_definitions (name, permissions)
        VALUES ('rule_author', '["rule.read", "rule.publish", "unit.read"]'::jsonb)
        ON CONFLICT (name) DO NOTHING
    """)


def downgrade():
    # Keep assigned grants intact; removing a role in use would lose delegated access.
    op.execute("""
        DELETE FROM role_definitions WHERE name='rule_author'
        AND NOT EXISTS (SELECT 1 FROM role_assignments WHERE role='rule_author')
        AND NOT EXISTS (SELECT 1 FROM invitations WHERE role='rule_author')
    """)
