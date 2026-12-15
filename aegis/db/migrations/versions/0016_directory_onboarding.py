"""Directory onboarding: connections, synced people, SCIM groups, and invitation delivery."""

from alembic import op

revision = "0016_directory_onboarding"
down_revision = "0015_tokenomics"
branch_labels = None
depends_on = None

TABLES = ("directory_connections", "directory_users", "directory_groups")
CURRENT_ORG = "NULLIF(current_setting('app.current_org', true), '')::uuid"
INVITATION_COLUMNS = {
    "name": "text",
    "invited_by": "uuid",
    "source": "text NOT NULL DEFAULT 'manual'",
    "directory_user_id": "uuid",
    "revoked_at": "timestamptz",
    "last_sent_at": "timestamptz",
    "send_count": "integer NOT NULL DEFAULT 0",
    "delivery_error": "text",
    "created_at": "timestamptz DEFAULT now()",
}


def upgrade():
    from aegis.db.models import Base
    from aegis.directory import models as _directory  # noqa: F401

    # 0009 creates invitations from the current model, so fresh databases already have these.
    for column, ddl in INVITATION_COLUMNS.items():
        op.execute(f"ALTER TABLE invitations ADD COLUMN IF NOT EXISTS {column} {ddl}")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_invitations_pending ON invitations "
        "(organization_id, email) WHERE consumed_at IS NULL AND revoked_at IS NULL"
    )

    bind = op.get_bind()
    for name in TABLES:
        Base.metadata.tables[name].create(bind)
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {name} "
            f"USING (organization_id = {CURRENT_ORG}) "
            f"WITH CHECK (organization_id = {CURRENT_ORG})"
        )

    # Revoked invitations must stop resolving for acceptance and preview.
    op.execute("""CREATE OR REPLACE FUNCTION lookup_invitation(candidate_hash text)
        RETURNS TABLE (organization_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT organization_id FROM invitations WHERE token_hash=candidate_hash
        AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at > now() LIMIT 1 $$""")
    # SCIM clients authenticate with a bearer token before any tenant context exists.
    op.execute("""CREATE FUNCTION lookup_scim_token(candidate_hash text)
        RETURNS TABLE (organization_id uuid, connection_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT organization_id, id FROM directory_connections
        WHERE scim_token_hash=candidate_hash AND provider='scim' AND status <> 'disconnected'
        LIMIT 1 $$""")
    op.execute("REVOKE ALL ON FUNCTION lookup_scim_token(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION lookup_scim_token(text) TO PUBLIC")
    # The periodic sync job discovers which tenants have pull-based directories.
    op.execute("""CREATE FUNCTION directory_sync_connections()
        RETURNS TABLE (organization_id uuid, connection_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT c.organization_id, c.id FROM directory_connections c
        JOIN organizations o ON o.id=c.organization_id
        WHERE c.provider IN ('google', 'microsoft') AND c.status <> 'disconnected'
        AND o.status='active' $$""")
    op.execute("REVOKE ALL ON FUNCTION directory_sync_connections() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION directory_sync_connections() TO PUBLIC")


def downgrade():
    op.execute("DROP FUNCTION IF EXISTS directory_sync_connections()")
    op.execute("DROP FUNCTION IF EXISTS lookup_scim_token(text)")
    op.execute("""CREATE OR REPLACE FUNCTION lookup_invitation(candidate_hash text)
        RETURNS TABLE (organization_id uuid) LANGUAGE sql
        SECURITY DEFINER SET search_path=public AS $$
        SELECT organization_id FROM invitations WHERE token_hash=candidate_hash
        AND consumed_at IS NULL AND expires_at > now() LIMIT 1 $$""")
    for name in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {name}")
    op.execute("DROP INDEX IF EXISTS ix_invitations_pending")
    for column in reversed(INVITATION_COLUMNS):
        op.execute(f"ALTER TABLE invitations DROP COLUMN IF EXISTS {column}")
