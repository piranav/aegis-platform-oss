"""Bring every organization's platform rules up to the shipped definitions.

Platform rules are stored per organization when it is provisioned, as immutable rule
versions. When a shipped rule changes (the secret-file and catastrophic-command rules here),
each organization gets a new version of it, and its governance revision is bumped so
running engines reload. Rules an admin turned off stay off. Running it again changes
nothing, so it can be repeated for later rule updates.
"""

from uuid import NAMESPACE_URL, uuid4, uuid5

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027_platform_rules_refresh"
down_revision = "0026_described_concepts"
branch_labels = None
depends_on = None

TABLES = ("governance_state", "rules", "rule_versions", "administrative_audit")


def upgrade():
    from aegis.kernel.constraints import builtin_artifacts, selector_metadata

    bind = op.get_bind()
    # Row security is lifted for this cross-tenant update, then restored as it was.
    forced = {
        name: bind.scalar(
            sa.text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"), {"t": name}
        )
        for name in TABLES
    }
    for name in TABLES:
        op.execute(f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY")

    insert = sa.text(
        "INSERT INTO rule_versions (id, organization_id, rule_id, version, dsl_source, turtle, "
        "normalized, selectors) VALUES (:id, :org, :rule, :version, :source, :turtle, "
        ":normalized, :selectors)"
    ).bindparams(sa.bindparam("normalized", type_=JSONB), sa.bindparam("selectors", type_=JSONB))
    artifacts = builtin_artifacts()
    for org in bind.execute(sa.text("SELECT organization_id FROM governance_state")).scalars():
        updated = []
        for artifact in artifacts:
            identity = uuid5(NAMESPACE_URL, f"aegis:{org}:{artifact.id}")
            current = bind.execute(
                sa.text(
                    "SELECT r.version, v.turtle, v.dsl_source FROM rules r JOIN rule_versions v "
                    "ON v.rule_id = r.id AND v.organization_id = r.organization_id "
                    "AND v.version = r.version WHERE r.id = :rule AND r.organization_id = :org"
                ),
                {"rule": identity, "org": org},
            ).first()
            if current is None or current.turtle == artifact.turtle:
                continue
            version = current.version + 1
            normalized = {**artifact.ir, "platform": True, "legacy_shape": artifact.id}
            bind.execute(
                insert,
                {
                    "id": uuid4(),
                    "org": org,
                    "rule": identity,
                    "version": version,
                    "source": current.dsl_source,
                    "turtle": artifact.turtle,
                    "normalized": normalized,
                    "selectors": selector_metadata(normalized),
                },
            )
            bind.execute(
                sa.text(
                    "UPDATE rules SET version = :version, name = :name, updated_at = now() "
                    "WHERE id = :rule AND organization_id = :org"
                ),
                {
                    "version": version,
                    "name": f"Platform: {artifact.name}",
                    "rule": identity,
                    "org": org,
                },  # fmt: skip
            )
            updated.append(artifact.name)
        if not updated:
            continue
        bind.execute(
            sa.text(
                "UPDATE governance_state SET revision = revision + 1 WHERE organization_id = :org"
            ),
            {"org": org},
        )
        bind.execute(
            sa.text(
                "INSERT INTO administrative_audit (id, organization_id, actor_id, action, "
                "resource_id, details) VALUES (:id, :org, NULL, 'platform_rules.update', NULL, "
                ":details)"
            ).bindparams(sa.bindparam("details", type_=JSONB)),
            {"id": uuid4(), "org": org, "details": {"rules": updated}},
        )

    for name in TABLES:
        if forced[name]:
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")


def downgrade():
    # Rule versions are immutable history; the newer platform versions stay.
    pass
