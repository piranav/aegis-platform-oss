"""SQLAlchemy models for the Aegis PostgreSQL metadata schema."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.sql import func


class Base(DeclarativeBase):
    """Base metadata for Alembic autogenerate and ORM mappings."""


class Organization(Base):
    """Tenant root table."""

    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint("tier IN ('free', 'pro', 'enterprise')", name="ck_organizations_tier"),
        CheckConstraint(
            "status IN ('active', 'suspended', 'deleted')",
            name="ck_organizations_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    fuseki_dataset: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    tier: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'free'"))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    users: Mapped[list[User]] = relationship(back_populates="organization", passive_deletes=True)
    agents: Mapped[list[Agent]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    api_keys: Mapped[list[ApiKey]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    rules: Mapped[list[Rule]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    tenant_concepts: Mapped[list[TenantConcept]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    verification_codes: Mapped[list[EmailVerificationCode]] = relationship(
        cascade="all, delete-orphan"
    )
    audit_events: Mapped[list[AuditLogCache]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    chat_conversations: Mapped[list[ChatConversation]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )


class User(Base):
    """Dashboard user for an organization."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'admin', 'auditor', 'viewer')", name="ck_users_role"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
    )
    email: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    mfa_secret: Mapped[str | None] = mapped_column(Text)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    organization: Mapped[Organization] = relationship(back_populates="users")
    rules_created: Mapped[list[Rule]] = relationship(
        back_populates="creator", foreign_keys="Rule.created_by"
    )
    concepts_created: Mapped[list[TenantConcept]] = relationship(back_populates="creator")
    chat_conversations: Mapped[list[ChatConversation]] = relationship(back_populates="user")
    chat_messages: Mapped[list[ChatMessage]] = relationship(back_populates="user")


class Agent(Base):
    """Agent identity used as the API-key principal."""

    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_agents_organization_name"),
        UniqueConstraint("organization_id", "id"),
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "owner_id"], ["memberships.organization_id", "memberships.user_id"]
        ),
        CheckConstraint(
            "status IN ('active', 'disabled', 'archived')",
            name="ck_agents_status",
        ),
        CheckConstraint("kind IN ('custom', 'subscription')", name="ck_agents_kind"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    unit_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)

    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    framework: Mapped[str | None] = mapped_column(Text)
    authorized_by: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    # Subscription agents back a person's coding assistant and are managed through
    # /v1/subscriptions, never through the agent registration screens.
    kind: Mapped[str] = mapped_column(
        Text, nullable=False, default="custom", server_default=text("'custom'")
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    organization: Mapped[Organization] = relationship(back_populates="agents")
    api_keys: Mapped[list[ApiKey]] = relationship(
        back_populates="agent", foreign_keys="ApiKey.agent_id"
    )
    audit_events: Mapped[list[AuditLogCache]] = relationship(back_populates="agent")


class ApiKey(Base):
    """Hashed API key for an agent, with rotation support."""

    __tablename__ = "api_keys"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "agent_id"],
            ["agents.organization_id", "agents.id"],
            name="fk_api_key_agent_tenant",
        ),
        Index(
            "ix_api_keys_prefix_active",
            "prefix",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    agent_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="SET NULL"),
    )
    prefix: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=lambda: ["evaluate"],
        server_default=text("ARRAY['evaluate']::text[]"),
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    organization: Mapped[Organization] = relationship(back_populates="api_keys")
    agent: Mapped[Agent | None] = relationship(back_populates="api_keys", foreign_keys=[agent_id])


class SignupCode(Base):
    """Platform-level invite code that allows creating a new organization.

    Not tenant scoped: codes exist before any organization does. Only a hash is stored.
    """

    __tablename__ = "signup_codes"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    code_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    # A recognizable prefix ("AEG-7K2M") so admins can tell codes apart; never the full code.
    hint: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str | None] = mapped_column(Text)
    # When set, only this email can use the code.
    email: Mapped[str | None] = mapped_column(Text)
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SignupCodeRedemption(Base):
    """One email's use of a signup code. Restarting signup with the same email reuses it."""

    __tablename__ = "signup_code_redemptions"
    __table_args__ = (UniqueConstraint("code_id", "email"),)

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    code_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("signup_codes.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(Text, nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EmailVerificationCode(Base):
    """One-time email verification code for signup."""

    __tablename__ = "email_verification_codes"
    __table_args__ = (
        Index("ix_email_verification_codes_email", "email"),
        Index(
            "ix_email_verification_codes_user_active",
            "user_id",
            postgresql_where=text("consumed_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(Text, nullable=False)
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Rule(Base):
    """Rule authoring metadata; compiled SHACL lives in Fuseki."""

    __tablename__ = "rules"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_rules_organization_name"),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint("scope IN ('company', 'team', 'own')", name="ck_rules_scope"),
        CheckConstraint("(scope = 'team') = (unit_id IS NOT NULL)", name="ck_rules_scope_unit"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    dsl_source: Mapped[str] = mapped_column(Text, nullable=False)
    shape_iri: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    # Who last changed the rule (a new version or its description); the creator until then.
    updated_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    # Where the rule lives, which decides who may edit or delete it: "company" (everyone's),
    # "team" (``unit_id`` and below), or "own" (the creator's personal rule for their agents).
    scope: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'company'"))
    unit_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Plain-language explanation shown to people: what the rule does, the catalog group it
    # belongs to (``aegis.rule_catalog.GROUP_KEYS``), and worked examples.
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    examples: Mapped[list | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    organization: Mapped[Organization] = relationship(back_populates="rules")
    creator: Mapped[User | None] = relationship(
        back_populates="rules_created", foreign_keys=[created_by]
    )


class TenantConcept(Base):
    """Human-approved tenant vocabulary bound to existing Aegis properties."""

    __tablename__ = "tenant_concepts"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "label",
            "kind",
            name="uq_tenant_concepts_org_label_kind",
        ),
        CheckConstraint(
            "kind IN ('tool', 'agent', 'operation', 'target_entity', 'path', "
            "'command', 'data_category', 'tool_args_text', 'described')",
            name="ck_tenant_concepts_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'archived')",
            name="ck_tenant_concepts_status",
        ),
        Index("ix_tenant_concepts_org_status", "organization_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    label: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    bindings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    aliases: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    positive_examples: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    negative_examples: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    source_prompt: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'approved'"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    organization: Mapped[Organization] = relationship(back_populates="tenant_concepts")
    creator: Mapped[User | None] = relationship(back_populates="concepts_created")


class AuditLogCache(Base):
    """Recent audit rows mirrored from Fuseki for dashboard pagination."""

    __tablename__ = "audit_log_cache"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
            name="fk_audit_unit_tenant",
        ),
        CheckConstraint(
            "decision IN ('allow', 'deny', 'escalate')",
            name="ck_audit_log_cache_decision",
        ),
        Index("ix_audit_log_cache_org_timestamp", "organization_id", text("timestamp DESC")),
        Index("ix_audit_unit_timestamp", "organization_id", "unit_id", text("timestamp DESC")),
        Index("ix_audit_agent_timestamp", "organization_id", "agent_id", text("timestamp DESC")),
        Index(
            "ix_audit_log_cache_org_decision_non_allow",
            "organization_id",
            "decision",
            postgresql_where=text("decision != 'allow'"),
        ),
        Index(
            "ix_audit_log_cache_action_types_gin",
            "action_types",
            postgresql_using="gin",
        ),
        Index(
            "ix_audit_session_timestamp",
            "organization_id",
            "agent_id",
            "session_key",
            "timestamp",
            postgresql_where=text("session_key IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    agent_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="SET NULL"),
    )
    unit_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), index=True)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    # The runtime session id reported with the tool call; joins decisions to telemetry_sessions.
    session_key: Mapped[str | None] = mapped_column(Text)
    action_types: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    risk_level: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    violations: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    full_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    organization: Mapped[Organization] = relationship(back_populates="audit_events")
    agent: Mapped[Agent | None] = relationship(back_populates="audit_events")


class ChatConversation(Base):
    """Tenant-scoped visible chat thread metadata."""

    __tablename__ = "chat_conversations"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('openai', 'anthropic')",
            name="ck_chat_conversations_provider",
        ),
        Index("ix_chat_conversations_org_updated", "organization_id", text("updated_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    organization: Mapped[Organization] = relationship(back_populates="chat_conversations")
    user: Mapped[User | None] = relationship(back_populates="chat_conversations")
    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
    )
    actions: Mapped[list[ChatAction]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
    )


class ChatMessage(Base):
    """Visible chat message. Internal tool prompts and payloads live in chat_actions."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint(
            "role IN ('user', 'assistant', 'system')",
            name="ck_chat_messages_role",
        ),
        Index("ix_chat_messages_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    conversation: Mapped[ChatConversation] = relationship(back_populates="messages")
    user: Mapped[User | None] = relationship(back_populates="chat_messages")


class ChatAction(Base):
    """Internal or approval-gated chat action record."""

    __tablename__ = "chat_actions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('rule_draft', 'audit_insight', 'onboarding', 'agent_create')",
            name="ck_chat_actions_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'completed', 'failed')",
            name="ck_chat_actions_status",
        ),
        Index("ix_chat_actions_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    public_summary: Mapped[str] = mapped_column(Text, nullable=False)
    internal_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    result_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    conversation: Mapped[ChatConversation] = relationship(back_populates="actions")


# Register kernel, telemetry, and inventory tables on the same metadata for migrations.
from aegis.inventory import models as _inventory_models  # noqa: E402, F401
from aegis.kernel import models as _kernel_models  # noqa: E402, F401
from aegis.pricing import models as _pricing_models  # noqa: E402, F401
from aegis.telemetry import models as _telemetry_models  # noqa: E402, F401
from aegis.tokenomics import models as _tokenomics_models  # noqa: E402, F401
