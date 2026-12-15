"""Organization-wide rules belong to admins.

Writing, changing, deleting, and applying rules can no longer be granted company-wide, so
existing company-wide grants of those permissions are removed from people (each removal is
recorded in the organization's history), pending invitations, and directory access rules.
Team and own grants stay.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0025_admin_owned_company_rules"
down_revision = "0024_action_confirmations"
branch_labels = None
depends_on = None

ADMIN_ONLY = ("rules.create", "rules.edit", "rules.delete", "rules.assign")
TABLES = ("role_assignments", "invitations", "directory_connections", "administrative_audit")


def _allowed(grant) -> bool:
    return not (grant.get("permission") in ADMIN_ONLY and grant.get("scope") == "company")


def _strip(access):
    if not isinstance(access, dict):
        return access
    return {**access, "grants": [g for g in access.get("grants") or [] if _allowed(g)]}


def upgrade():
    bind = op.get_bind()
    # Row security is lifted for this cross-tenant cleanup, then restored as it was.
    forced = {
        name: bind.scalar(
            sa.text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"), {"t": name}
        )
        for name in TABLES
    }
    for name in TABLES:
        op.execute(f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY")

    removed = bind.execute(
        sa.text(
            """
            DELETE FROM role_assignments a
            USING organizational_units u
            WHERE u.organization_id = a.organization_id AND u.id = a.unit_id
              AND u.parent_id IS NULL AND NOT a.own AND a.role = ANY(:roles)
            RETURNING a.organization_id, a.user_id, a.role
            """
        ),
        {"roles": list(ADMIN_ONLY)},
    ).all()
    for row in removed:
        bind.execute(
            sa.text(
                "INSERT INTO administrative_audit (id, organization_id, actor_id, action, "
                "resource_id, details) VALUES (uuid_generate_v4(), :org, NULL, "
                "'access.revoke', :user, CAST(:details AS jsonb))"
            ),
            {
                "org": row.organization_id,
                "user": row.user_id,
                "details": json.dumps(
                    {
                        "permission": row.role,
                        "scope": "company",
                        "reason": "Organization-wide rules are now managed by admins only",
                    }
                ),
            },
        )

    for row in bind.execute(sa.text("SELECT id, grants FROM invitations")).all():
        grants = [g for g in row.grants or [] if _allowed(g)]
        if grants != (row.grants or []):
            bind.execute(
                sa.text("UPDATE invitations SET grants = CAST(:g AS jsonb) WHERE id = :id"),
                {"g": json.dumps(grants), "id": row.id},
            )

    for row in bind.execute(sa.text("SELECT id, settings FROM directory_connections")).all():
        settings = dict(row.settings or {})
        cleaned = dict(settings)
        if "default_access" in settings:
            cleaned["default_access"] = _strip(settings["default_access"])
        if "rules" in settings:
            cleaned["rules"] = [
                {**rule, "access": _strip(rule.get("access"))} for rule in settings["rules"] or []
            ]
        if cleaned != settings:
            bind.execute(
                sa.text(
                    "UPDATE directory_connections SET settings = CAST(:s AS jsonb) WHERE id = :id"
                ),
                {"s": json.dumps(cleaned), "id": row.id},
            )

    for name in TABLES:
        if forced[name]:
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")


def downgrade():
    # Removed grants aren't restored; the history records who held them.
    pass
