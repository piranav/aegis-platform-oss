"""Company-managed coding assistant subscriptions, invites, and person-level rules."""

import sqlalchemy as sa
from alembic import op

revision = "0012_subscriptions"
down_revision = "0011_rule_author"
branch_labels = None
depends_on = None

TABLES = ("subscriptions", "subscription_invites")
CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"


def upgrade():
    from aegis.db.models import Base
    from aegis.kernel import models  # noqa: F401

    bind = op.get_bind()
    op.execute("ALTER TABLE agents ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'custom'")
    op.execute(
        "ALTER TABLE agents ADD CONSTRAINT ck_agents_kind "
        "CHECK (kind IN ('custom', 'subscription'))"
    )
    # 0009 creates rule_assignments from current ORM metadata on a fresh install, so the
    # new columns and constraints may already exist there.
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("rule_assignments")}
    if "user_id" not in columns:
        op.execute("ALTER TABLE rule_assignments ADD COLUMN user_id uuid")
        op.create_foreign_key(
            "fk_rule_assignment_member",
            "rule_assignments",
            "memberships",
            ["organization_id", "user_id"],
            ["organization_id", "user_id"],
        )
    if "applies_to" not in columns:
        op.execute(
            "ALTER TABLE rule_assignments ADD COLUMN applies_to text NOT NULL DEFAULT 'all'"
        )
    checks = {c["name"] for c in inspector.get_check_constraints("rule_assignments")}
    for legacy in checks - {"ck_rule_assignment_target", "ck_rule_assignment_applies_to"}:
        op.drop_constraint(legacy, "rule_assignments", type_="check")
    if "ck_rule_assignment_target" not in checks:
        op.create_check_constraint(
            "ck_rule_assignment_target",
            "rule_assignments",
            "num_nonnulls(unit_id, agent_id, user_id) = 1",
        )
    if "ck_rule_assignment_applies_to" not in checks:
        op.create_check_constraint(
            "ck_rule_assignment_applies_to",
            "rule_assignments",
            "applies_to IN ('all', 'agents', 'subscriptions')",
        )
    op.create_index(
        "ix_rule_assignments_user",
        "rule_assignments",
        ["organization_id", "user_id"],
        postgresql_where=sa.text("user_id IS NOT NULL"),
    )
    for name in TABLES:
        Base.metadata.tables[name].create(bind)
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {name} "
            f"USING (organization_id = {CURRENT_ORG}) "
            f"WITH CHECK (organization_id = {CURRENT_ORG})"
        )
    op.create_index(
        "ix_subscriptions_monitor",
        "subscriptions",
        ["status", "last_seen_at"],
    )
    # The plugin connects before it has any tenant identity, like invitation acceptance.
    op.execute("""CREATE FUNCTION lookup_subscription_invite(candidate_hash text)
        RETURNS TABLE (organization_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT organization_id FROM subscription_invites WHERE token_hash=candidate_hash
        AND consumed_at IS NULL AND expires_at > now() LIMIT 1 $$""")
    op.execute("REVOKE ALL ON FUNCTION lookup_subscription_invite(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_subscription_invite(text) TO PUBLIC")
    # Lets the runtime role find tenants to monitor; the work itself runs under RLS.
    op.execute("""CREATE FUNCTION subscription_monitor_organizations()
        RETURNS TABLE (organization_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT DISTINCT s.organization_id FROM subscriptions s
        JOIN organizations o ON o.id=s.organization_id
        WHERE o.status='active' AND s.status IN ('active', 'disconnected') $$""")
    op.execute("REVOKE ALL ON FUNCTION subscription_monitor_organizations() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION subscription_monitor_organizations() TO PUBLIC")


def downgrade():
    op.execute("DROP FUNCTION IF EXISTS subscription_monitor_organizations()")
    op.execute("DROP FUNCTION IF EXISTS lookup_subscription_invite(text)")
    for name in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {name}")
    op.execute("DELETE FROM rule_assignments WHERE user_id IS NOT NULL")
    op.execute("DROP INDEX IF EXISTS ix_rule_assignments_user")
    op.drop_constraint("ck_rule_assignment_target", "rule_assignments", type_="check")
    op.drop_constraint("ck_rule_assignment_applies_to", "rule_assignments", type_="check")
    op.execute("ALTER TABLE rule_assignments DROP COLUMN user_id")
    op.execute("ALTER TABLE rule_assignments DROP COLUMN applies_to")
    op.create_check_constraint(
        "rule_assignments_check", "rule_assignments", "(unit_id IS NULL) <> (agent_id IS NULL)"
    )
    # Subscription agents keep their audit history; archive rather than delete them.
    op.execute("UPDATE agents SET status='archived' WHERE kind='subscription'")
    op.execute("ALTER TABLE agents DROP CONSTRAINT ck_agents_kind")
    op.execute("ALTER TABLE agents DROP COLUMN kind")
