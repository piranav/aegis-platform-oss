"""Drop tenant-supplied LLM provider keys: AEGIS now uses its own platform keys."""

from alembic import op

revision = "0017_drop_tenant_provider_keys"
down_revision = "0016_directory_onboarding"
branch_labels = None
depends_on = None


def upgrade():
    # Dropping the table destroys every stored customer key (encrypted at rest).
    op.execute("DROP TABLE IF EXISTS classifier_credentials CASCADE")


def downgrade():
    # Keys are intentionally not recoverable; recreate the empty 0004 table shape.
    op.execute("""CREATE TABLE classifier_credentials (
        id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
        organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
        provider text NOT NULL CHECK (provider IN ('openai', 'anthropic')),
        encrypted_api_key text NOT NULL,
        key_fingerprint text NOT NULL,
        key_hint text NOT NULL,
        is_default boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_classifier_credentials_org_provider UNIQUE (organization_id, provider)
    )""")
    op.execute("ALTER TABLE classifier_credentials ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE classifier_credentials FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON classifier_credentials "
        "USING (organization_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )
