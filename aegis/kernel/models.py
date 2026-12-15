"""Persisted governance state. Every resource is tenant scoped."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aegis.db.models import Base, Rule


class TenantRow:
    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False, index=True
    )


class OrganizationalUnit(TenantRow, Base):
    __tablename__ = "organizational_units"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        ForeignKeyConstraint(
            ["organization_id", "parent_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
    )
    name: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))


class UnitClosure(Base):
    __tablename__ = "unit_closure"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "ancestor_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "descendant_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("depth >= 0"),
    )
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    ancestor_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    descendant_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, index=True
    )
    depth: Mapped[int] = mapped_column(Integer)


class Membership(TenantRow, Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("organization_id", "user_id"),)
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("users.id"))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class RoleDefinition(Base):
    __tablename__ = "role_definitions"
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    permissions: Mapped[list] = mapped_column(JSONB)


class RoleAssignment(TenantRow, Base):
    __tablename__ = "role_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "user_id"], ["memberships.organization_id", "memberships.user_id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
        UniqueConstraint(
            "organization_id", "user_id", "role", "unit_id", "own", name="uq_role_assignment_grant"
        ),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    # A permission key from aegis.kernel.permissions (historically a persona name).
    role: Mapped[str] = mapped_column(Text, ForeignKey("role_definitions.name"))
    unit_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    descendants: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # "Own" scope: applies only to resources this person created or owns.
    own: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class RuleVersion(TenantRow, Base):
    __tablename__ = "rule_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "rule_id", "version"),
        ForeignKeyConstraint(
            ["organization_id", "rule_id"], ["rules.organization_id", "rules.id"]
        ),
    )
    rule_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(Integer)
    dsl_source: Mapped[str] = mapped_column(Text)
    turtle: Mapped[str] = mapped_column(Text)
    normalized: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    selectors: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    # Who published this version.
    created_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RuleAssignment(TenantRow, Base):
    __tablename__ = "rule_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "agent_id"], ["agents.organization_id", "agents.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "rule_id"], ["rules.organization_id", "rules.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "user_id"], ["memberships.organization_id", "memberships.user_id"]
        ),
        CheckConstraint(
            "num_nonnulls(unit_id, agent_id, user_id) = 1", name="ck_rule_assignment_target"
        ),
        CheckConstraint(
            "applies_to IN ('all', 'agents', 'subscriptions')",
            name="ck_rule_assignment_applies_to",
        ),
    )
    rule_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    unit_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    agent_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # Person-level assignments apply to that person's subscriptions only.
    user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # Narrows a team assignment to custom agents or subscriptions.
    applies_to: Mapped[str] = mapped_column(Text, default="all", server_default=text("'all'"))
    assigned_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("users.id"))
    mandatory: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class GovernanceState(Base):
    __tablename__ = "governance_state"
    organization_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    registry_enforced: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class ConstraintPack(TenantRow, Base):
    __tablename__ = "constraint_packs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "name"),
    )
    name: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)


class ConstraintPackVersion(TenantRow, Base):
    __tablename__ = "constraint_pack_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "pack_id", "version"),
        ForeignKeyConstraint(
            ["organization_id", "pack_id"],
            ["constraint_packs.organization_id", "constraint_packs.id"],
        ),
    )
    pack_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(Integer)
    constraint_ids: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ConstraintPackAssignment(TenantRow, Base):
    __tablename__ = "constraint_pack_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "pack_id"],
            ["constraint_packs.organization_id", "constraint_packs.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "agent_id"], ["agents.organization_id", "agents.id"]
        ),
        CheckConstraint("(unit_id IS NULL) <> (agent_id IS NULL)"),
    )
    pack_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    unit_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    agent_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True)


# Canonical kernel names preserve the existing physical IDs and SQL tables.
Constraint = Rule

ConstraintVersion = RuleVersion
ConstraintAssignment = RuleAssignment


class AdministrativeAudit(TenantRow, Base):
    __tablename__ = "administrative_audit"
    actor_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(Text)
    resource_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Invitation(TenantRow, Base):
    __tablename__ = "invitations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
    )
    email: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    # Legacy persona columns; new invitations carry ``grants`` instead.
    role: Mapped[str | None] = mapped_column(Text, ForeignKey("role_definitions.name"))
    unit_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # [{"permission": "rules.edit", "scope": "team", "unit_id": "..."}]
    grants: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Delivery and provenance: who invited, from which directory, and email status.
    name: Mapped[str | None] = mapped_column(Text)
    invited_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    source: Mapped[str] = mapped_column(Text, server_default=text("'manual'"))
    directory_user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    delivery_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Subscription(TenantRow, Base):
    """A person's company-managed coding assistant, backed by a subscription agent."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "user_id", "tool"),
        UniqueConstraint("organization_id", "agent_id"),
        ForeignKeyConstraint(
            ["organization_id", "user_id"], ["memberships.organization_id", "memberships.user_id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "agent_id"], ["agents.organization_id", "agents.id"]
        ),
        CheckConstraint("tool IN ('claude-code', 'codex', 'cursor')", name="ck_subscription_tool"),
        CheckConstraint(
            "status IN ('invited', 'active', 'disconnected', 'suspended', 'revoked')",
            name="ck_subscription_status",
        ),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    tool: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'invited'"))
    invited_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the plugin first connected; reconnecting never moves it. Usage is tracked from here.
    first_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event: Mapped[str | None] = mapped_column(Text)
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disconnect_reason: Mapped[str | None] = mapped_column(Text)
    # Self-reported by the plugin; descriptive, never used for authorization.
    client: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SubscriptionInvite(TenantRow, Base):
    __tablename__ = "subscription_invites"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "subscription_id"],
            ["subscriptions.organization_id", "subscriptions.id"],
            ondelete="CASCADE",
        ),
    )
    subscription_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    created_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationSnapshot(TenantRow, Base):
    __tablename__ = "evaluation_snapshots"
    __table_args__ = (UniqueConstraint("organization_id", "audit_id"),)
    audit_id: Mapped[str] = mapped_column(Text)
    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    unit_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    revision: Mapped[int] = mapped_column(Integer)
    turtle: Mapped[str] = mapped_column(Text)
    policies: Mapped[list] = mapped_column(JSONB)
    decision: Mapped[dict] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ActionConfirmation(TenantRow, Base):
    """A question an agent asked its user before a call a rule held for review, and their
    answer (see aegis.api.confirmations). An approval lets that exact call run once."""

    __tablename__ = "action_confirmations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'declined', 'used', 'expired')",
            name="ck_action_confirmations_status",
        ),
    )
    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    session_id: Mapped[str | None] = mapped_column(Text)
    tool_name: Mapped[str] = mapped_column(Text)
    tool_args: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    # Hash of the tool and its arguments: an approval covers exactly this call.
    fingerprint: Mapped[str] = mapped_column(Text)
    reasons: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    question: Mapped[str] = mapped_column(Text)
    escalated_audit_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    # How the user answered: "conversation" (their chat message) or "assistant_prompt"
    # (the coding assistant's own permission prompt).
    source: Mapped[str | None] = mapped_column(Text)
    # The question as the agent actually put it, when it asked in its own words.
    agent_question: Mapped[str | None] = mapped_column(Text)
    reply: Mapped[str | None] = mapped_column(Text)
    # Why the reply was read as it was (the model's explanation, or the rule-based reading).
    judgement: Mapped[str | None] = mapped_column(Text)
    confirmed_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_audit_id: Mapped[str | None] = mapped_column(Text)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RuleCounterEntry(TenantRow, Base):
    """One allowed call counted by a rule with a limit (see aegis.rule_counters)."""

    __tablename__ = "rule_counter_entries"
    # SHA-256 of the rule and what it counts per (agent, person or organization).
    counter: Mapped[str] = mapped_column(Text)
    value: Mapped[float] = mapped_column(Numeric, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
