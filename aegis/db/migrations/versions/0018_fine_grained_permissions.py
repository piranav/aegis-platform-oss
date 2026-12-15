"""Replace persona roles with fine-grained permissions at Company / Team / Own scope.

Grants keep living in ``role_assignments`` (``role`` now holds a permission key). Persona
grants, pending invitations, and directory role mappings are converted; rules gain a home
scope that decides who may edit or delete them.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0018_fine_grained_permissions"
down_revision = "0017_drop_tenant_provider_keys"
branch_labels = None
depends_on = None

# Frozen copies of aegis.kernel.permissions at this revision.
PERMISSIONS = {
    "admin": ["*"],
    "rules.view": ["rule.read", "unit.read"],
    "rules.create": ["rule.create", "rule.read", "unit.read"],
    "rules.edit": ["rule.edit", "rule.read", "unit.read"],
    "rules.delete": ["rule.delete", "rule.read", "unit.read"],
    "rules.assign": ["agent.read", "rule.attach", "rule.read", "unit.read"],
    "agents.view": ["agent.read", "unit.read"],
    "agents.create": ["agent.create", "agent.read", "unit.read"],
    "agents.manage": ["agent.configure", "agent.keys", "agent.operate", "agent.read", "unit.read"],
    "activity.view": ["audit.read", "unit.read"],
    "sessions.view": ["sessions.read", "unit.read"],
    "inventory.view": ["inventory.read", "unit.read"],
    "subscriptions.view": ["subscription.read", "unit.read"],
    "subscriptions.manage": ["subscription.manage", "subscription.read", "unit.read"],
    "subscriptions.rules": ["rule.read", "subscription.read", "subscription.rules", "unit.read"],
    "people.manage": ["people.manage", "unit.read"],
    "teams.manage": ["unit.manage", "unit.read"],
}
LEGACY = {
    "owner": [("admin", True)],
    "it_admin": [("admin", True)],
    "rule_author": [("rules.view", True), ("rules.create", True), ("rules.edit", True)],
    "agent_developer": [
        (p, False)
        for p in (
            "agents.view",
            "agents.create",
            "agents.manage",
            "activity.view",
            "sessions.view",
            "inventory.view",
            "rules.view",
            "rules.assign",
        )
    ],
    "agent_operator": [
        (p, False)
        for p in ("agents.view", "agents.manage", "activity.view", "sessions.view", "rules.view")
    ],
    "auditor": [
        (p, False)
        for p in ("agents.view", "activity.view", "sessions.view", "inventory.view", "rules.view")
    ],
    "viewer": [(p, False) for p in ("agents.view", "rules.view")],
}
TOUCHED = ("role_assignments", "invitations", "rules", "directory_connections", "users")


def _scope(company, unit_id, root_id):
    if company or str(unit_id) == str(root_id):
        return {"scope": "company", "unit_id": None}
    return {"scope": "team", "unit_id": str(unit_id)}


def _grants(role, unit_id, root_id):
    return [{"permission": p, **_scope(company, unit_id, root_id)} for p, company in LEGACY[role]]


def upgrade():
    bind = op.get_bind()
    for name in TOUCHED:
        op.execute(f"ALTER TABLE {name} DISABLE ROW LEVEL SECURITY")

    for name, actions in PERMISSIONS.items():
        bind.execute(
            sa.text(
                "INSERT INTO role_definitions (name, permissions) VALUES (:n, CAST(:p AS jsonb)) "
                "ON CONFLICT (name) DO UPDATE SET permissions = EXCLUDED.permissions"
            ),
            {"n": name, "p": json.dumps(actions)},
        )

    # Grants: an "own" flag, and uniqueness that distinguishes own from company grants.
    op.execute(
        "ALTER TABLE role_assignments ADD COLUMN IF NOT EXISTS own boolean NOT NULL DEFAULT false"
    )
    for constraint in sa.inspect(bind).get_unique_constraints("role_assignments"):
        if constraint["name"] != "uq_role_assignment_grant":
            op.drop_constraint(constraint["name"], "role_assignments", type_="unique")
    if not any(
        c["name"] == "uq_role_assignment_grant"
        for c in sa.inspect(bind).get_unique_constraints("role_assignments")
    ):
        op.create_unique_constraint(
            "uq_role_assignment_grant",
            "role_assignments",
            ["organization_id", "user_id", "role", "unit_id", "own"],
        )

    roots = dict(
        bind.execute(
            sa.text("SELECT organization_id, id FROM organizational_units WHERE parent_id IS NULL")
        ).all()
    )
    legacy = tuple(LEGACY)
    for row in bind.execute(
        sa.text(
            "SELECT id, organization_id, user_id, role, unit_id FROM role_assignments "
            "WHERE role = ANY(:legacy)"
        ),
        {"legacy": list(legacy)},
    ).all():
        root = roots[row.organization_id]
        for grant in _grants(row.role, row.unit_id, root):
            bind.execute(
                sa.text(
                    "INSERT INTO role_assignments "
                    "(id, organization_id, user_id, role, unit_id, descendants, own) "
                    "VALUES (uuid_generate_v4(), :org, :user, :role, :unit, true, false) "
                    "ON CONFLICT DO NOTHING"
                ),
                {
                    "org": row.organization_id,
                    "user": row.user_id,
                    "role": grant["permission"],
                    "unit": grant["unit_id"] or root,
                },
            )
        bind.execute(sa.text("DELETE FROM role_assignments WHERE id = :id"), {"id": row.id})

    # Invitations carry a list of grants instead of one persona at one team.
    op.execute(
        "ALTER TABLE invitations ADD COLUMN IF NOT EXISTS grants jsonb NOT NULL DEFAULT '[]'"
    )
    op.execute("ALTER TABLE invitations ALTER COLUMN role DROP NOT NULL")
    op.execute("ALTER TABLE invitations ALTER COLUMN unit_id DROP NOT NULL")
    for row in bind.execute(
        sa.text(
            "SELECT id, organization_id, role, unit_id FROM invitations WHERE role IS NOT NULL"
        )
    ).all():
        grants = (
            _grants(row.role, row.unit_id, roots[row.organization_id])
            if row.role in LEGACY
            else []
        )
        bind.execute(
            sa.text(
                "UPDATE invitations SET grants = CAST(:g AS jsonb), role = NULL, unit_id = NULL "
                "WHERE id = :id"
            ),
            {"g": json.dumps(grants), "id": row.id},
        )

    # Directory role mappings become access sets.
    for row in bind.execute(
        sa.text("SELECT id, organization_id, settings FROM directory_connections")
    ).all():
        settings = dict(row.settings or {})
        root = roots.get(row.organization_id)
        default_unit = settings.pop("default_unit_id", None) or root
        default_role = settings.pop("default_role", "viewer")
        settings["default_access"] = (
            None
            if default_role == "none" or default_role not in LEGACY
            else {"grants": _grants(default_role, default_unit, root)}
        )
        settings["rules"] = [
            {
                "field": rule["field"],
                "value": rule["value"],
                "access": {"grants": _grants(rule["role"], rule.get("unit_id") or root, root)},
            }
            for rule in settings.get("rules") or []
            if rule.get("role") in LEGACY
        ]
        bind.execute(
            sa.text(
                "UPDATE directory_connections SET settings = CAST(:s AS jsonb) WHERE id = :id"
            ),
            {"s": json.dumps(settings), "id": row.id},
        )

    bind.execute(
        sa.text("DELETE FROM role_definitions WHERE name = ANY(:legacy)"), {"legacy": list(legacy)}
    )
    # The coarse dashboard role follows the grants: admin or member.
    op.execute("UPDATE users SET role = 'admin' WHERE role IN ('owner', 'admin')")
    op.execute("UPDATE users SET role = 'viewer' WHERE role NOT IN ('admin')")

    # Rules get a home scope: existing rules are company-wide.
    op.execute("ALTER TABLE rules ADD COLUMN IF NOT EXISTS scope text NOT NULL DEFAULT 'company'")
    op.execute("ALTER TABLE rules ADD COLUMN IF NOT EXISTS unit_id uuid")
    op.execute("ALTER TABLE rules ADD COLUMN IF NOT EXISTS deleted_at timestamptz")
    checks = {c["name"] for c in sa.inspect(bind).get_check_constraints("rules")}
    if "ck_rules_scope" not in checks:
        op.create_check_constraint(
            "ck_rules_scope", "rules", "scope IN ('company', 'team', 'own')"
        )
    if "ck_rules_scope_unit" not in checks:
        op.create_check_constraint(
            "ck_rules_scope_unit", "rules", "(scope = 'team') = (unit_id IS NOT NULL)"
        )
    if not any(
        fk["name"] == "fk_rules_home_unit" for fk in sa.inspect(bind).get_foreign_keys("rules")
    ):
        op.create_foreign_key(
            "fk_rules_home_unit",
            "rules",
            "organizational_units",
            ["organization_id", "unit_id"],
            ["organization_id", "id"],
        )

    for name in TOUCHED:
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")


def downgrade():
    raise NotImplementedError(
        "Persona roles can't be reconstructed from fine-grained grants; restore a backup."
    )
