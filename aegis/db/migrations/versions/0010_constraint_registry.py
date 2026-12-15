"""Add normalized constraint versions and tenant packs without changing key identities."""

from uuid import NAMESPACE_URL, uuid4, uuid5

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010_constraint_registry"
down_revision = "0009_kernel_governance"
branch_labels = None
depends_on = None

TABLES = ("constraint_packs", "constraint_pack_versions", "constraint_pack_assignments")


def upgrade():
    from rdflib import Graph

    from aegis.db.models import Base
    from aegis.kernel import models  # noqa: F401
    from aegis.kernel.constraints import (
        builtin_artifacts,
        normalize,
        selector_metadata,
        semantic_fingerprint,
    )

    bind = op.get_bind()
    # 0009 uses current ORM metadata on a fresh install; upgrades need the columns.
    inspector = sa.inspect(bind)
    if "normalized" not in {c["name"] for c in inspector.get_columns("rule_versions")}:
        op.add_column(
            "rule_versions",
            sa.Column("normalized", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        )
    if "selectors" not in {c["name"] for c in inspector.get_columns("rule_versions")}:
        op.add_column(
            "rule_versions",
            sa.Column("selectors", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        )
    if "registry_enforced" not in {c["name"] for c in inspector.get_columns("governance_state")}:
        op.add_column(
            "governance_state",
            sa.Column(
                "registry_enforced", sa.Boolean, nullable=False, server_default=sa.text("false")
            ),
        )
    for name in TABLES:
        Base.metadata.tables[name].create(bind)
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {name} USING "
            "(organization_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
            "WITH CHECK (organization_id = "
            "NULLIF(current_setting('app.current_org', true), '')::uuid)"
        )
    op.execute(
        "CREATE TRIGGER immutable_constraint_pack_versions BEFORE UPDATE OR DELETE "
        "ON constraint_pack_versions FOR EACH ROW EXECUTE FUNCTION immutable_rule_version()"
    )
    # Migration role is privileged; runtime access remains tenant isolated.
    # Only derived metadata is backfilled; restore the existing immutability guard.
    op.execute("ALTER TABLE rule_versions DISABLE TRIGGER immutable_rule_versions")
    for row in bind.execute(sa.text("SELECT id, turtle FROM rule_versions")).mappings():
        ir = normalize(Graph().parse(data=row["turtle"], format="turtle"))
        bind.execute(
            sa.text(
                "UPDATE rule_versions SET normalized=:ir, selectors=:selectors WHERE id=:id"
            ).bindparams(sa.bindparam("ir", type_=JSONB), sa.bindparam("selectors", type_=JSONB)),
            {"ir": ir, "selectors": selector_metadata(ir), "id": row["id"]},
        )
    op.execute("ALTER TABLE rule_versions ENABLE TRIGGER immutable_rule_versions")
    for org in bind.execute(sa.text("SELECT organization_id FROM governance_state")).scalars():
        root = bind.execute(
            sa.text(
                "SELECT id FROM organizational_units WHERE "
                "organization_id=:org AND parent_id IS NULL"
            ),
            {"org": org},
        ).scalar_one()
        seen, ids = {}, []
        for artifact in builtin_artifacts():
            fingerprint = semantic_fingerprint(artifact.ir)
            if fingerprint in seen:
                continue
            identity = uuid5(NAMESPACE_URL, f"aegis:{org}:{artifact.id}")
            seen[fingerprint] = identity
            ids.append(str(identity))
            ir = {**artifact.ir, "platform": True, "legacy_shape": artifact.id}
            bind.execute(
                Base.metadata.tables["rules"]
                .insert()
                .values(
                    id=identity,
                    organization_id=org,
                    name=f"Platform: {artifact.name}",
                    dsl_source=f"# Imported platform constraint: {artifact.id}",
                    shape_iri=artifact.id,
                    enabled=True,
                    version=1,
                )
            )
            bind.execute(
                Base.metadata.tables["rule_versions"]
                .insert()
                .values(
                    id=uuid4(),
                    organization_id=org,
                    rule_id=identity,
                    version=1,
                    dsl_source=f"# Imported platform constraint: {artifact.id}",
                    turtle=artifact.turtle,
                    normalized=ir,
                    selectors=selector_metadata(ir),
                )
            )
            bind.execute(
                Base.metadata.tables["rule_assignments"]
                .insert()
                .values(
                    id=uuid4(), organization_id=org, rule_id=identity, unit_id=root, mandatory=True
                )
            )
        pack_id = uuid5(NAMESPACE_URL, f"aegis:{org}:platform-pack")
        bind.execute(
            Base.metadata.tables["constraint_packs"]
            .insert()
            .values(id=pack_id, organization_id=org, name="Platform baseline", version=1)
        )
        bind.execute(
            Base.metadata.tables["constraint_pack_versions"]
            .insert()
            .values(
                id=uuid4(), organization_id=org, pack_id=pack_id, version=1, constraint_ids=ids
            )
        )


def downgrade():
    raise RuntimeError("Restore the pre-migration backup to roll back the constraint registry")
