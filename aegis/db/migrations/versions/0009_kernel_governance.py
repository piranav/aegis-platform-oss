"""Kernel identities, scoped grants, immutable policies, and migration of legacy state."""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0009_kernel_governance"
down_revision = "0008_delete_non_dsl_rules"
branch_labels = None
depends_on = None

TABLES = (
    "organizational_units",
    "unit_closure",
    "memberships",
    "role_definitions",
    "role_assignments",
    "rule_versions",
    "rule_assignments",
    "governance_state",
    "administrative_audit",
    "invitations",
    "evaluation_snapshots",
)
CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"
# The persona roles as they existed at this revision. Frozen here so replaying history stays
# stable; 0018 replaces them with fine-grained permissions.
ROLE_PERMISSIONS = {
    "owner": {"*"},
    "it_admin": {"*"},
    "agent_developer": {
        "agent.read",
        "agent.create",
        "agent.configure",
        "agent.keys",
        "audit.read",
        "rule.read",
        "rule.attach",
        "unit.read",
    },
    "agent_operator": {
        "agent.read",
        "agent.operate",
        "agent.keys",
        "audit.read",
        "rule.read",
        "unit.read",
    },
    "auditor": {"audit.read", "agent.read", "rule.read", "unit.read"},
    "viewer": {"agent.read", "rule.read", "unit.read"},
}


def upgrade():
    from aegis.db.models import Base
    from aegis.kernel.policy import compile_artifact

    bind = op.get_bind()
    for table in (
        "organizations",
        "users",
        "agents",
        "rules",
        "tenant_concepts",
        "audit_log_cache",
    ):
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.create_unique_constraint("uq_agents_org_id", "agents", ["organization_id", "id"])
    op.create_unique_constraint("uq_rules_org_id", "rules", ["organization_id", "id"])
    # Create these additive tables in dependency order; data constraints precede cutover.
    for name in TABLES:
        Base.metadata.tables[name].create(bind)
    for role, permissions in ROLE_PERMISSIONS.items():
        bind.execute(
            Base.metadata.tables["role_definitions"]
            .insert()
            .values(name=role, permissions=sorted(permissions))
        )
    op.create_foreign_key(
        "fk_api_key_agent_tenant",
        "api_keys",
        "agents",
        ["organization_id", "agent_id"],
        ["organization_id", "id"],
    )
    op.add_column("agents", sa.Column("unit_id", UUID(as_uuid=True)))
    op.add_column("agents", sa.Column("owner_id", UUID(as_uuid=True)))
    op.add_column("audit_log_cache", sa.Column("unit_id", UUID(as_uuid=True)))
    op.create_index("ix_audit_log_cache_unit_id", "audit_log_cache", ["unit_id"])
    op.create_index(
        "ix_audit_unit_timestamp",
        "audit_log_cache",
        ["organization_id", "unit_id", sa.text("timestamp DESC")],
    )
    op.create_index(
        "ix_audit_agent_timestamp",
        "audit_log_cache",
        ["organization_id", "agent_id", sa.text("timestamp DESC")],
    )
    for org in bind.execute(sa.text("SELECT id FROM organizations")).mappings():
        org_id = org["id"]
        root = uuid4()
        bind.execute(
            Base.metadata.tables["organizational_units"]
            .insert()
            .values(id=root, organization_id=org_id, name="Organization", parent_id=None)
        )
        bind.execute(
            Base.metadata.tables["unit_closure"]
            .insert()
            .values(organization_id=org_id, ancestor_id=root, descendant_id=root, depth=0)
        )
        bind.execute(
            Base.metadata.tables["governance_state"]
            .insert()
            .values(organization_id=org_id, revision=1)
        )
        users = list(
            bind.execute(
                sa.text("SELECT id, role FROM users WHERE organization_id=:org"), {"org": org_id}
            ).mappings()
        )
        for user in users:
            role = {"admin": "it_admin"}.get(user["role"], user["role"])
            bind.execute(
                Base.metadata.tables["memberships"]
                .insert()
                .values(id=uuid4(), organization_id=org_id, user_id=user["id"], active=True)
            )
            bind.execute(
                Base.metadata.tables["role_assignments"]
                .insert()
                .values(
                    id=uuid4(),
                    organization_id=org_id,
                    user_id=user["id"],
                    role=role,
                    unit_id=root,
                    descendants=True,
                )
            )
        owner = next(
            (u["id"] for u in users if u["role"] == "owner"), users[0]["id"] if users else None
        )
        count = bind.scalar(
            sa.text("SELECT count(*) FROM agents WHERE organization_id=:org"), {"org": org_id}
        )
        if count and owner is None:
            raise RuntimeError(
                f"Organization {org_id} has agents but no accountable user; "
                "repair ownership before migrating"
            )
        bind.execute(
            sa.text("UPDATE agents SET unit_id=:root, owner_id=:owner WHERE organization_id=:org"),
            {"root": root, "owner": owner, "org": org_id},
        )
        bind.execute(
            sa.text("UPDATE audit_log_cache SET unit_id=:root WHERE organization_id=:org"),
            {"root": root, "org": org_id},
        )
        concepts = [
            dict(r)
            for r in bind.execute(
                sa.text(
                    "SELECT label, kind, bindings, aliases FROM tenant_concepts "
                    "WHERE organization_id=:org AND status='approved'"
                ),
                {"org": org_id},
            ).mappings()
        ]
        for rule in bind.execute(
            sa.text("SELECT * FROM rules WHERE organization_id=:org"), {"org": org_id}
        ).mappings():
            turtle = compile_artifact(rule["dsl_source"], rule["id"], rule["version"], concepts)
            bind.execute(
                Base.metadata.tables["rule_versions"]
                .insert()
                .values(
                    id=uuid4(),
                    organization_id=org_id,
                    rule_id=rule["id"],
                    version=rule["version"],
                    dsl_source=rule["dsl_source"],
                    turtle=turtle,
                )
            )
            if rule["enabled"]:
                bind.execute(
                    Base.metadata.tables["rule_assignments"]
                    .insert()
                    .values(
                        id=uuid4(),
                        organization_id=org_id,
                        rule_id=rule["id"],
                        unit_id=root,
                        mandatory=True,
                    )
                )
    op.create_foreign_key(
        "fk_audit_unit_tenant",
        "audit_log_cache",
        "organizational_units",
        ["organization_id", "unit_id"],
        ["organization_id", "id"],
    )
    op.alter_column("agents", "unit_id", nullable=False)
    op.alter_column("agents", "owner_id", nullable=False)
    op.create_foreign_key(
        "fk_agents_unit",
        "agents",
        "organizational_units",
        ["organization_id", "unit_id"],
        ["organization_id", "id"],
    )
    op.create_foreign_key(
        "fk_agents_owner",
        "agents",
        "memberships",
        ["organization_id", "owner_id"],
        ["organization_id", "user_id"],
    )
    for name in TABLES:
        if name == "role_definitions":
            continue
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {name} "
            f"USING (organization_id = {CURRENT_ORG}) "
            f"WITH CHECK (organization_id = {CURRENT_ORG})"
        )
    for table in (
        "organizations",
        "users",
        "agents",
        "rules",
        "tenant_concepts",
        "audit_log_cache",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY tenant_isolation ON users")
    op.drop_constraint("users_organization_id_fkey", "users", type_="foreignkey")
    op.alter_column("users", "organization_id", nullable=True)
    op.create_foreign_key(
        "users_organization_id_fkey",
        "users",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        f"""CREATE POLICY identity_access ON users USING (
            organization_id = {CURRENT_ORG}
            OR id = NULLIF(current_setting('app.current_user', true), '')::uuid
            OR EXISTS (SELECT 1 FROM memberships m
                WHERE m.user_id=users.id AND m.organization_id={CURRENT_ORG})
        ) WITH CHECK (organization_id = {CURRENT_ORG}
            OR id = NULLIF(current_setting('app.current_user', true), '')::uuid)"""
    )
    op.execute("""CREATE FUNCTION lookup_invitation(candidate_hash text)
        RETURNS TABLE (organization_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT organization_id FROM invitations WHERE token_hash=candidate_hash
        AND consumed_at IS NULL AND expires_at > now() LIMIT 1 $$""")
    op.execute("""CREATE FUNCTION lookup_user_organizations(candidate_user uuid)
        RETURNS TABLE (id uuid, name text, slug text) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT o.id, o.name, o.slug FROM organizations o
        JOIN memberships m ON m.organization_id=o.id
        WHERE m.user_id=candidate_user AND m.active AND o.status='active' $$""")
    op.execute("REVOKE ALL ON FUNCTION lookup_user_organizations(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_user_organizations(uuid) TO PUBLIC")
    op.execute("""CREATE OR REPLACE FUNCTION lookup_dashboard_user(candidate_email text)
        RETURNS TABLE (id uuid, organization_id uuid, email text, password_hash text,
            role text, email_verified_at timestamptz, organization_name text,
            organization_slug text, organization_settings jsonb, organization_status text)
        LANGUAGE sql SECURITY DEFINER SET search_path=public AS $$
        SELECT u.id, o.id, u.email, u.password_hash, u.role, u.email_verified_at,
            o.name, o.slug, o.settings, o.status FROM users u
        LEFT JOIN LATERAL (
            SELECT org.* FROM organizations org
            JOIN memberships m ON m.organization_id=org.id
            WHERE m.user_id=u.id AND m.active AND org.status='active'
            ORDER BY (org.id=u.organization_id) DESC, org.created_at LIMIT 1
        ) o ON true WHERE lower(u.email)=lower(candidate_email) LIMIT 1 $$""")
    op.execute("REVOKE ALL ON FUNCTION lookup_invitation(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_invitation(text) TO PUBLIC")
    op.execute("""CREATE FUNCTION immutable_rule_version() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Published rule versions are immutable'; END $$""")
    op.execute(
        "CREATE TRIGGER immutable_rule_versions BEFORE UPDATE OR DELETE ON rule_versions "
        "FOR EACH ROW EXECUTE FUNCTION immutable_rule_version()"
    )


def downgrade():
    raise RuntimeError(
        "Kernel migration cannot be downgraded safely after scoped grants are created; "
        "restore the pre-migration backup"
    )
