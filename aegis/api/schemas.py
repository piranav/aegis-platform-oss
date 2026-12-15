"""Pydantic request and response schemas for the gateway."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from aegis.api.rule_authoring import RuleExample
from aegis.types import ActionContext, GovernanceDecision


class EvaluateRequest(ActionContext):
    prompt: str | None = Field(default=None, max_length=32000)
    # Retrying a call the user confirmed in the conversation (see aegis.api.confirmations).
    confirmation_id: str | None = Field(default=None, max_length=64)
    # Set by the gateway from a redeemed confirmation; whatever a client sends is replaced.
    confirmation: dict | None = None


class ConfirmationRequest(BaseModel):
    """What the agent should ask its user before an escalated call can run."""

    id: str
    question: str
    agent_instruction: str
    expires_at: datetime


class EvaluationResponse(GovernanceDecision):
    # Present when a rule holds the call for the user's confirmation.
    confirmation: ConfirmationRequest | None = None
    support_message: str | None = None
    support_email: str | None = None
    audit_id: str = Field(description="Input audit/action IRI for later result evaluation")


class EvaluateResultRequest(BaseModel):
    audit_id: str
    result: str
    result_metadata: dict = Field(default_factory=dict)


class AgentCreateRequest(BaseModel):
    unit_id: UUID | None = None
    owner_id: UUID | None = None
    rule_ids: list[UUID] = Field(default_factory=list)
    name: str
    description: str | None = None
    framework: str | None = None
    authorized_by: str | None = None
    metadata: dict = Field(default_factory=dict)
    scopes: list[str] = Field(default_factory=lambda: ["evaluate"])


class ViolationBreakdownItem(BaseModel):
    label: str
    count: int


class AgentResponse(BaseModel):
    unit_id: UUID | None = None
    owner_id: UUID | None = None
    capabilities: list[str] = Field(default_factory=list)
    id: UUID
    organization_id: UUID
    name: str
    description: str | None = None
    framework: str | None = None
    authorized_by: str | None = None
    status: str
    metadata: dict = Field(default_factory=dict)
    created_at: datetime | None = None
    last_seen: datetime | None = None
    total_decisions: int = 0
    violation_rate: float = 0.0
    violation_breakdown: list[ViolationBreakdownItem] = Field(default_factory=list)


class AgentUpdateRequest(BaseModel):
    status: Literal["active", "disabled", "archived"] | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    framework: str | None = None


class ApiKeyCreatedResponse(BaseModel):
    id: UUID
    prefix: str
    scopes: list[str]
    api_key: str
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class ApiKeyResponse(BaseModel):
    id: UUID
    agent_id: UUID | None = None
    prefix: str
    scopes: list[str]
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class AgentKeyCreateRequest(BaseModel):
    scopes: list[str] = Field(default_factory=lambda: ["evaluate"])


class AgentCreateResponse(BaseModel):
    agent: AgentResponse
    key: ApiKeyCreatedResponse


class SignupStartRequest(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=8)
    organization_name: str = Field(min_length=1, max_length=120)
    # Required when AEGIS_SIGNUP_MODE=invite.
    invite_code: str | None = Field(default=None, max_length=64)


class SignupStartResponse(BaseModel):
    email: str
    organization_id: UUID
    verification_required: bool = True


class SignupVerifyRequest(BaseModel):
    email: str
    code: str = Field(min_length=6, max_length=6)


class SignupResendRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class SignupResendResponse(BaseModel):
    email: str
    retry_after_seconds: int


class LoginRequest(BaseModel):
    email: str
    password: str


class DashboardSessionResponse(BaseModel):
    token: str
    user: DashboardUserResponse


class DashboardUserResponse(BaseModel):
    id: UUID
    email: str
    role: str
    organization_id: UUID
    organization_name: str
    organization_slug: str
    email_verified: bool
    onboarding_complete: bool


class OnboardingCompleteRequest(BaseModel):
    # Omit the agent to finish setup now (for example, to invite the team first).
    agent_name: str | None = Field(default=None, min_length=1, max_length=120)
    agent_framework: str = "custom"


class OnboardingCompleteResponse(BaseModel):
    user: DashboardUserResponse
    agent: AgentResponse | None = None
    key: ApiKeyCreatedResponse | None = None


class RuleResponse(BaseModel):
    id: UUID
    name: str
    dsl_source: str
    shape_iri: str
    enabled: bool
    version: int
    updated_at: datetime | None = None
    # Where the rule lives: "company", "team" (unit_id), or "own" (created_by's personal rule).
    scope: Literal["company", "team", "own"] = "company"
    unit_id: UUID | None = None
    created_by: UUID | None = None
    # The signature: who wrote the rule and who last changed it, by email.
    created_by_email: str | None = None
    updated_by: UUID | None = None
    updated_by_email: str | None = None
    # What the signed-in person may do with this rule. Its author may always edit it.
    can_edit: bool = False
    can_delete: bool = False
    can_assign: bool = False
    # Provided by AEGIS (platform rules and presets): read-only, admins may turn it on or off.
    from_aegis: bool = False
    description: str | None = None
    category: str = "custom"
    examples: list[RuleExample] = Field(default_factory=list)


class RuleCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    dsl_source: str = Field(min_length=1)
    enabled: bool = True
    scope: Literal["company", "team", "own"] = "company"
    unit_id: UUID | None = None
    description: str | None = Field(default=None, max_length=1200)
    category: str | None = None
    examples: list[RuleExample] = Field(default_factory=list, max_length=6)


class RuleUpdateRequest(BaseModel):
    """Change a rule. Omitted fields stay as they are; a new name or source publishes a
    new version, while description, group, and examples change in place."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    dsl_source: str | None = Field(default=None, min_length=1)
    enabled: bool | None = None
    description: str | None = Field(default=None, max_length=1200)
    category: str | None = None
    examples: list[RuleExample] | None = Field(default=None, max_length=6)


class CatalogGroup(BaseModel):
    key: str
    title: str
    description: str


class CatalogRuleResponse(BaseModel):
    key: str
    source_name: str
    group: str
    title: str
    outcome: Literal["block", "review", "block_or_review", "record"]
    summary: str
    details: str
    why: str
    examples: list[RuleExample]


class RuleCatalogResponse(BaseModel):
    groups: list[CatalogGroup]
    outcome_labels: dict[str, str]
    rules: list[CatalogRuleResponse]


ChatProvider = Literal["openai", "anthropic"]
ChatRole = Literal["user", "assistant", "system"]
ChatActionKind = Literal["rule_draft", "audit_insight", "onboarding", "agent_create"]
ChatActionStatus = Literal["pending", "approved", "rejected", "completed", "failed"]


class ChatModelOption(BaseModel):
    provider: ChatProvider
    model: str
    label: str
    tier: str | None = None
    reasoning_efforts: list[str] = Field(default_factory=list)
    default_reasoning_effort: str | None = None


class ChatConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    provider: ChatProvider = "openai"
    model: str | None = None
    initial_prompt: str | None = None
    reasoning_effort: str | None = None


class ChatConversationResponse(BaseModel):
    id: UUID
    title: str
    provider: ChatProvider
    model: str
    reasoning_effort: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ChatMessageResponse(BaseModel):
    id: UUID
    conversation_id: UUID
    role: ChatRole
    content: str
    created_at: datetime | None = None


class ChatActionResponse(BaseModel):
    id: UUID
    conversation_id: UUID
    kind: ChatActionKind
    status: ChatActionStatus
    public_summary: str
    # A draft that rewrites an existing rule keeps that rule's home.
    edits_rule: bool = False
    result_payload: dict = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ChatConversationDetailResponse(ChatConversationResponse):
    messages: list[ChatMessageResponse] = Field(default_factory=list)
    actions: list[ChatActionResponse] = Field(default_factory=list)
    model_options: list[ChatModelOption] = Field(default_factory=list)


class ChatMessageCreateRequest(BaseModel):
    content: str = Field(min_length=1)
    provider: ChatProvider | None = None
    model: str | None = None
    reasoning_effort: str | None = None


class ChatActionApproveRequest(BaseModel):
    approved: bool = True
    # Where a new rule lives; defaults to the widest place this person may create rules.
    scope: Literal["company", "team", "own"] | None = None
    unit_id: UUID | None = None


class AgentDecisionResponse(BaseModel):
    id: UUID
    tool_name: str
    action_types: list[str] = Field(default_factory=list)
    risk_level: str | None = None
    decision: str
    violations: list[str] = Field(default_factory=list)
    timestamp: datetime
    full_payload: dict = Field(default_factory=dict)


class AuditEventResponse(BaseModel):
    id: UUID
    organization_id: UUID
    agent_id: UUID | None = None
    audit_id: str | None = None
    tool_name: str
    action_types: list[str] = Field(default_factory=list)
    risk_level: str | None = None
    decision: str
    violations: list[str] = Field(default_factory=list)
    timestamp: datetime
    evaluation_phase: str = "input"
    full_payload: dict = Field(default_factory=dict)


class AuditEventsResponse(BaseModel):
    events: list[AuditEventResponse] = Field(default_factory=list)


class AuditSparqlRequest(BaseModel):
    query: str = Field(min_length=1)


class AuditSparqlResponse(BaseModel):
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, str]] = Field(default_factory=list)


class AgentDecisionsResponse(BaseModel):
    agent_id: UUID
    last_seen: datetime | None = None
    total_decisions: int = 0
    violation_rate: float = 0.0
    violation_breakdown: list[ViolationBreakdownItem] = Field(default_factory=list)
    recent_decisions: list[AgentDecisionResponse] = Field(default_factory=list)


class KeyRevokeResponse(BaseModel):
    id: UUID
    revoked: bool = True


class ErrorResponse(BaseModel):
    detail: str
