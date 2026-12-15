"""Tests for the conversational AEGIS agent helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

import aegis.api.chat_agent as chat_agent
from aegis.api.chat_agent import (
    ChatAgentService,
    SanitizedEvent,
    _rule_creator_correction_prompt,
    _rule_creator_prompt,
    sdk_session_id,
    sse,
    summarize_audit_events,
)
from aegis.api.routes import approve_chat_action
from aegis.api.rule_authoring import (
    ConceptBinding,
    ConceptProposal,
    RuleDraftArtifact,
)
from aegis.api.schemas import ChatActionApproveRequest
from aegis.db.models import ChatAction, ChatConversation


def test_rule_draft_hides_internal_dsl_from_sse() -> None:
    payload = sse(
        [
            SanitizedEvent(
                "action_pending",
                {"public_summary": "Deny high-risk transfers"},
            )
        ]
    )

    assert "dsl_source" not in payload
    assert "policy" not in payload


def test_audit_summary_uses_visible_counts_only() -> None:
    summary = summarize_audit_events(
        [
            SimpleNamespace(decision="deny", violations=["aegis:PIIUserContextShape"]),
            SimpleNamespace(decision="deny", violations=["aegis:PIIUserContextShape"]),
            SimpleNamespace(decision="escalate", violations=["aegis:FinancialApprovalShape"]),
        ],
        decision=None,
    )

    assert "3 matching activity records" in summary
    assert "Blocked: 2" in summary
    assert "aegis:PIIUserContextShape (2)" in summary
    assert "SELECT" not in summary


async def test_approve_chat_action_refreshes_action_before_serializing() -> None:
    action = _RefreshRequiredAction()
    session = _RefreshingSession()
    chat_agent = _ApprovingChatAgent(action)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(chat_agent=chat_agent)))
    principal = SimpleNamespace(organization_id=uuid4(), subject=None)

    response = await approve_chat_action(
        action.id,
        ChatActionApproveRequest(approved=True),
        request,
        session,
        principal,
    )

    assert session.refreshed is action
    assert response.updated_at == action.refreshed_at


async def test_no_llm_rule_creator_creates_no_pending_rule_action() -> None:
    session = _AddingSession()
    org_id = uuid4()
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=org_id,
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )
    service = _NoArtifactChatAgent()

    events = await service.stream_turn(
        session,
        org_id,
        None,
        conversation,
        content="Limit database read row count: allow less than 1000 rows and block 1000 or more",
        provider=None,
        model=None,
    )

    payload = sse(events)

    assert payload.startswith("event: status")
    assert "event: action_pending" not in payload
    assert "Rule generation is temporarily unavailable" in payload
    assert not any(isinstance(item, ChatAction) for item in session.added)


async def test_rule_drafting_fails_when_sdk_returns_no_artifact() -> None:
    service = _NoArtifactChatAgent()
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=uuid4(),
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )

    with pytest.raises(RuntimeError, match="Rule generation is temporarily unavailable"):
        await service._build_rule_artifact(
            _AddingSession(),
            conversation.organization_id,
            conversation,
            "Create a rule to deny financial transfers over $10,000 without human approval",
        )


async def test_mocked_llm_rule_artifact_creates_pending_rule_action_and_sse() -> None:
    session = _AddingSession()
    org_id = uuid4()
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=org_id,
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )
    service = _ArtifactChatAgent(_llm_rule_artifact())

    events = await service.stream_turn(
        session,
        org_id,
        None,
        conversation,
        content="Create a rule to deny Customer Agent deletion operations",
        provider=None,
        model=None,
    )

    action = next(item for item in session.added if isinstance(item, ChatAction))
    payload = sse(events)

    assert action.status == "pending"
    assert action.kind == "rule_draft"
    assert action.internal_payload["shape_iri"].endswith("BlockCustomerAgentDeletionShape")
    assert 'policy "block-customer-agent-deletion"' in action.internal_payload["dsl_source"]
    assert "event: action_pending" in payload


async def test_rule_artifact_conflict_rejects_duplicate_rule_name() -> None:
    service = _ArtifactChatAgent(_llm_rule_artifact())
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=uuid4(),
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )

    with pytest.raises(ValueError, match="Rule name already exists"):
        await service._build_rule_artifact(
            _QueuedScalarSession([SimpleNamespace()]),
            conversation.organization_id,
            conversation,
            "Create a rule",
        )


async def test_rule_artifact_conflict_rejects_incompatible_concept_binding() -> None:
    artifact = _llm_rule_artifact().model_copy(
        update={
            "concept_proposals": [
                ConceptProposal(
                    label="Customer Agent",
                    kind="tool",
                    bindings=[
                        ConceptBinding(
                            property="tool_name",
                            operator="equals",
                            value="Customer Agent",
                        )
                    ],
                )
            ]
        }
    )
    service = _ArtifactChatAgent(artifact)
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=uuid4(),
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )
    existing_concept = SimpleNamespace(
        bindings=[
            {
                "property": "tool_name",
                "operator": "equals",
                "value": "Different Tool",
            }
        ]
    )

    with pytest.raises(ValueError, match="Concept binding conflict"):
        await service._build_rule_artifact(
            _QueuedScalarSession([None, None, existing_concept]),
            conversation.organization_id,
            conversation,
            "Create a rule",
        )


async def test_overlapping_tool_rule_creates_grouped_replacement_action() -> None:
    org_id = uuid4()
    existing = SimpleNamespace(
        id=uuid4(),
        name="block-customer-agent-deletion",
        dsl_source=_llm_rule_artifact().dsl_source,
        enabled=True,
    )
    session = _RuleScalarSession([existing])
    service = _ArtifactChatAgent(_finance_bott_rule_artifact())
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=org_id,
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )

    await service.stream_turn(
        session,
        org_id,
        None,
        conversation,
        content="Create a rule to deny Finance bott deletion operations",
        provider=None,
        model=None,
    )

    action = next(item for item in session.added if isinstance(item, ChatAction))

    assert action.internal_payload["replace_rule_id"] == str(existing.id)
    assert 'policy "block-restricted-tools-deletion"' in action.internal_payload["dsl_source"]
    assert (
        'tool_name in ["Customer Agent", "Finance bott"]' in action.internal_payload["dsl_source"]
    )


def test_sdk_session_id_is_stable_and_tenant_scoped() -> None:
    org_id = uuid4()
    conversation_id = uuid4()

    assert sdk_session_id(org_id, conversation_id) == sdk_session_id(org_id, conversation_id)
    assert str(org_id) in sdk_session_id(org_id, conversation_id)
    assert str(conversation_id) in sdk_session_id(org_id, conversation_id)


def test_rule_creator_prompt_enforces_bounded_compile_workflow() -> None:
    prompt = _rule_creator_prompt("Create a rule")

    assert "embedded authoring metadata" in prompt
    assert "Authoring metadata JSON" in prompt
    assert "tool_args_text" in prompt
    assert "Return a complete RuleDraftArtifact" in prompt
    assert "dsl_source must contain the complete AEGIS DSL" in prompt
    assert "Do not output SHACL" in prompt
    assert "Do not explore alternatives" in prompt


async def test_rule_creator_prompt_metadata_includes_approved_tenant_concepts() -> None:
    service = _NoArtifactChatAgent()
    concept = SimpleNamespace(
        label="Customer Agent",
        kind="tool",
        bindings=[{"property": "tool_name", "operator": "equals", "value": "Customer Agent"}],
        aliases=["customer sub-agent"],
        positive_examples=["Use Customer Agent"],
        negative_examples=["Use Billing Agent"],
        version=3,
    )

    metadata = await service._rule_authoring_metadata_for_prompt(
        _ConceptScalarSession([concept]),
        uuid4(),
    )

    assert metadata["tenant_concepts"] == [
        {
            "label": "Customer Agent",
            "kind": "tool",
            "bindings": [
                {
                    "property": "tool_name",
                    "operator": "equals",
                    "value": "Customer Agent",
                }
            ],
            "aliases": ["customer sub-agent"],
            "positive_examples": ["Use Customer Agent"],
            "negative_examples": ["Use Billing Agent"],
            "version": 3,
        }
    ]
    assert "Customer Agent" in _rule_creator_prompt("Create a rule", metadata)


def test_rule_creator_correction_prompt_returns_validation_feedback() -> None:
    prompt = _rule_creator_correction_prompt(
        "Create a rule",
        "Rule artifact is missing dsl_source",
        {"dsl_source": ""},
    )

    assert "Rule artifact is missing dsl_source" in prompt
    assert "Return DSL only" in prompt
    assert "Do not return SHACL" in prompt
    assert "kind described" in prompt
    assert "only for exact formats" in prompt


async def test_rule_creator_retries_once_with_validation_feedback(monkeypatch) -> None:
    _FakeRuleCreatorRetryRunner.outputs = [
        {
            "name": "deny-customer-agent-data-deletion",
            "summary": "Deny use of Customer Agent for deleting data.",
            "dsl_source": "",
            "confidence": 0.82,
        },
        _llm_rule_artifact(),
    ]
    _FakeRuleCreatorRetryRunner.prompts = []
    monkeypatch.setattr(chat_agent, "Runner", _FakeRuleCreatorRetryRunner)
    monkeypatch.setattr(chat_agent, "RunConfig", object)
    service = _SdkRetryChatAgent()

    artifact = await service._run_sdk_rule_creator(
        _AddingSession(),
        uuid4(),
        provider="openai",
        model="gpt-5.5",
        content="Create a rule to deny Customer Agent deletion operations",
    )

    assert artifact is not None
    assert 'policy "block-customer-agent-deletion"' in artifact.dsl_source
    assert len(_FakeRuleCreatorRetryRunner.prompts) == 2
    assert "Rule artifact is missing dsl_source" in _FakeRuleCreatorRetryRunner.prompts[1]


async def test_delete_conversation_clears_sdk_session_and_deletes_visible_thread() -> None:
    org_id = uuid4()
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=org_id,
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )
    sdk_session = _ClearingSdkSession()
    session = _DeletingSession()
    service = _DeletingChatAgent(conversation, sdk_session)

    deleted = await service.delete_conversation(session, org_id, None, conversation.id)

    assert deleted is True
    assert sdk_session.cleared is True
    assert session.deleted is conversation
    assert session.flushed is True


async def test_create_rule_from_action_payload_reuses_existing_rule_confirmation() -> None:
    org_id = uuid4()
    rule = SimpleNamespace(id=uuid4(), name="deny-delete", shape_iri="aegis:DenyDeleteShape")
    session = _ExistingRuleSession(rule)
    action = ChatAction(
        id=uuid4(),
        organization_id=org_id,
        conversation_id=uuid4(),
        kind="rule_draft",
        status="pending",
        public_summary="Deny delete",
        internal_payload={
            "name": "deny-delete",
            "dsl_source": 'policy "deny-delete" when DestructiveAction then deny',
            "shape_iri": "aegis:DenyDeleteShape",
        },
    )
    service = ChatAgentService(
        audit_event_store=SimpleNamespace(),
        agent_store=SimpleNamespace(),
        auth_service=SimpleNamespace(),
        engine_provider=SimpleNamespace(storage_backend=None),
        platform_api_keys=None,
    )

    result = await service._create_rule_from_action_payload(session, org_id, None, action)

    assert result == {
        "rule_id": str(rule.id),
        "name": "deny-delete",
        "shape_iri": "aegis:DenyDeleteShape",
    }


class _RefreshRequiredAction:
    def __init__(self) -> None:
        self.id = uuid4()
        self.conversation_id = uuid4()
        self.kind = "rule_draft"
        self.status = "completed"
        self.public_summary = "Create a rule"
        self.result_payload = {"ok": True}
        self.created_at = datetime.now(UTC)
        self.refreshed_at = datetime.now(UTC)
        self._refreshed = False

    @property
    def updated_at(self):
        if not self._refreshed:
            raise AssertionError("updated_at was accessed before refresh")
        return self.refreshed_at


class _RefreshingSession:
    def __init__(self) -> None:
        self.refreshed = None

    async def refresh(self, action) -> None:
        action._refreshed = True
        self.refreshed = action


class _ApprovingChatAgent:
    def __init__(self, action: _RefreshRequiredAction) -> None:
        self.action = action

    async def approve_action(self, *args, **kwargs):
        return self.action


class _AddingSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, value: object) -> None:
        self.added.append(value)

    async def scalar(self, _statement):
        return None

    async def scalars(self, _statement):
        return _ScalarResult([])

    async def flush(self) -> None:
        for value in self.added:
            if getattr(value, "id", None) is None:
                value.id = uuid4()
            if getattr(value, "created_at", None) is None:
                value.created_at = datetime.now(UTC)
            if getattr(value, "updated_at", None) is None:
                value.updated_at = datetime.now(UTC)


class _ClearingSdkSession:
    def __init__(self) -> None:
        self.cleared = False

    async def clear_session(self) -> None:
        self.cleared = True


class _DeletingSession:
    def __init__(self) -> None:
        self.deleted = None
        self.flushed = False

    async def delete(self, value) -> None:
        self.deleted = value

    async def flush(self) -> None:
        self.flushed = True


class _ExistingRuleSession:
    def __init__(self, rule) -> None:
        self.rule = rule

    async def scalar(self, _statement):
        return self.rule


class _QueuedScalarSession(_AddingSession):
    def __init__(self, values) -> None:
        super().__init__()
        self.values = list(values)

    async def scalar(self, _statement):
        return self.values.pop(0) if self.values else None


class _ConceptScalarSession(_AddingSession):
    def __init__(self, concepts) -> None:
        super().__init__()
        self.concepts = concepts

    async def scalars(self, _statement):
        return _ScalarResult(self.concepts)


class _RuleScalarSession(_AddingSession):
    def __init__(self, rules) -> None:
        super().__init__()
        self.rules = rules

    async def scalars(self, _statement):
        return _ScalarResult(self.rules)


class _ScalarResult:
    def __init__(self, values) -> None:
        self.values = list(values)

    def __iter__(self):
        return iter(self.values)

    def all(self):
        return self.values


class _DeletingChatAgent(ChatAgentService):
    def __init__(self, conversation, sdk_session) -> None:
        super().__init__(
            audit_event_store=SimpleNamespace(),
            agent_store=SimpleNamespace(),
            auth_service=SimpleNamespace(),
            engine_provider=SimpleNamespace(storage_backend=None),
            platform_api_keys=None,
        )
        self.conversation = conversation
        self.sdk_session = sdk_session

    async def get_conversation(self, *args, **kwargs):
        return self.conversation

    async def _sdk_session(self, *args, **kwargs):
        return self.sdk_session


class _NoArtifactChatAgent(ChatAgentService):
    def __init__(self) -> None:
        super().__init__(
            audit_event_store=SimpleNamespace(),
            agent_store=SimpleNamespace(),
            auth_service=SimpleNamespace(),
            engine_provider=SimpleNamespace(storage_backend=None),
            platform_api_keys={"openai": "sk-test"},
        )

    async def _run_sdk_rule_creator(self, *args, **kwargs):
        return None


class _ArtifactChatAgent(ChatAgentService):
    def __init__(self, artifact: RuleDraftArtifact, storage_backend=None) -> None:
        super().__init__(
            audit_event_store=SimpleNamespace(),
            agent_store=SimpleNamespace(),
            auth_service=SimpleNamespace(),
            engine_provider=SimpleNamespace(storage_backend=storage_backend),
            platform_api_keys={"openai": "sk-test"},
        )
        self.artifact = artifact

    async def _run_sdk_rule_creator(self, *args, **kwargs):
        return self.artifact


class _SdkRetryChatAgent(ChatAgentService):
    def __init__(self) -> None:
        super().__init__(
            audit_event_store=SimpleNamespace(),
            agent_store=SimpleNamespace(),
            auth_service=SimpleNamespace(),
            engine_provider=SimpleNamespace(storage_backend=None),
            platform_api_keys={"openai": "sk-test"},
        )
        self._rule_creator_agent = SimpleNamespace()

    async def _run_config(self, *args, **kwargs):
        return SimpleNamespace()


class _FakeRuleCreatorRetryRunner:
    outputs = []
    prompts = []

    @classmethod
    async def run(cls, _agent, prompt, **kwargs):
        cls.prompts.append(prompt)
        return SimpleNamespace(final_output=cls.outputs.pop(0))


def _llm_rule_artifact() -> RuleDraftArtifact:
    return RuleDraftArtifact(
        name="block-customer-agent-deletion",
        summary="Deny Customer Agent deletion operations.",
        dsl_source=(
            'concept "Customer Agent"\n'
            "  kind tool\n"
            '  match tool_name = "Customer Agent"\n\n'
            'concept "data deletion operation"\n'
            "  kind operation\n"
            "  match tool_args_text matches "
            '"[Dd]elete|[Dd]eletion|[Rr]emove|[Pp]urge|[Ee]rase"\n\n'
            'policy "block-customer-agent-deletion"\n'
            "  when Action\n"
            '  where concept "Customer Agent"\n'
            '  where concept "data deletion operation"\n'
            "  then deny\n"
            '  reason "Customer Agent cannot perform deletion operations."'
        ),
        confidence=0.9,
    )


def _finance_bott_rule_artifact() -> RuleDraftArtifact:
    return RuleDraftArtifact(
        name="block-finance-bott-deletion",
        summary="Deny Finance bott deletion operations.",
        dsl_source=(
            'concept "Finance bott"\n'
            "  kind tool\n"
            '  match tool_name = "Finance bott"\n\n'
            'concept "data deletion operation"\n'
            "  kind operation\n"
            "  match tool_args_text matches "
            '"[Dd]elete|[Dd]eletion|[Rr]emove|[Pp]urge|[Ee]rase"\n\n'
            'policy "block-finance-bott-deletion"\n'
            "  when Action\n"
            '  where concept "Finance bott"\n'
            '  where concept "data deletion operation"\n'
            "  then deny\n"
            '  reason "Finance bott cannot perform deletion operations."'
        ),
        confidence=0.9,
    )


def test_specific_audit_explanation_uses_rule_name_and_record_link():
    from aegis.api.chat_agent import explain_audit_event

    identity = uuid4()
    rule_id = str(uuid4())
    event = SimpleNamespace(
        id=identity,
        decision="deny",
        tool_name="delete_inventory",
        violations=[f"Node [large internal validator dump] shape urn:aegis:rule:{rule_id}:v1"],
        full_payload={
            "action": {"context": {"agent_name": "Finance Agent", "tool_args": {"key": "secret"}}},
            "kernel": {"policies": [{"rule_id": rule_id, "name": "Prevent inventory deletion"}]},
        },
    )
    explanation = explain_audit_event(event)
    assert "Prevent inventory deletion" in explanation
    assert "Finance Agent" in explanation
    assert f"/audit/{identity}" in explanation
    assert "Contact IT" in explanation
    assert "internal validator dump" not in explanation
    assert "secret" not in explanation


async def test_manager_context_is_bounded_and_contains_no_credentials():
    class SnapshotSession:
        def __init__(self):
            self.responses = iter(
                [
                    [],
                    [
                        SimpleNamespace(
                            name="Finance Agent",
                            status="active",
                            unit_id="finance",
                            metadata={"api_key": "sk-planted-credential"},
                        )
                    ],
                    [
                        SimpleNamespace(
                            name="Block deletion",
                            enabled=True,
                            version=1,
                            dsl_source="sk-planted-credential source",
                        )
                    ],
                    [SimpleNamespace(id="finance", name="Finance")],
                ]
            )
            self.statements = []

        async def scalars(self, statement):
            self.statements.append(str(statement))
            return _ScalarResult(next(self.responses))

    session = SnapshotSession()
    conversation = SimpleNamespace(id=uuid4())
    prompt = await ChatAgentService._manager_prompt(
        SimpleNamespace(), session, uuid4(), conversation, "What is configured?"
    )
    assert "Finance Agent" in prompt and "Block deletion" in prompt
    assert "Definitions do not imply assignments" in prompt
    assert "sk-planted-credential" not in prompt
    assert all("LIMIT" in statement for statement in session.statements)


async def test_conversation_queries_are_scoped_to_their_author() -> None:
    from sqlalchemy.dialects import postgresql

    captured = []

    class _CapturingSession:
        async def scalar(self, statement):
            captured.append(statement)

        async def scalars(self, statement):
            captured.append(statement)
            return []

    service = _NoArtifactChatAgent()
    session = _CapturingSession()
    org_id, user_id = uuid4(), uuid4()

    await service.list_conversations(session, org_id, user_id)
    await service.get_conversation(session, org_id, user_id, uuid4())
    await service.approve_action(session, org_id, user_id, uuid4(), approved=True)

    assert len(captured) == 3
    for statement in captured:
        compiled = statement.compile(dialect=postgresql.dialect())
        assert "chat_conversations.user_id = " in str(compiled)
        assert user_id in compiled.params.values()


async def test_rule_drafting_streams_rule_creator_progress_before_the_result() -> None:
    class _ProgressChatAgent(_ArtifactChatAgent):
        async def _run_sdk_rule_creator(self, *args, emit=None, **kwargs):
            emit(SanitizedEvent("thinking_delta", {"delta": "Matching .env paths."}))
            return self.artifact

    session = _AddingSession()
    org_id = uuid4()
    conversation = ChatConversation(
        id=uuid4(),
        organization_id=org_id,
        title="AEGIS Agent",
        provider="openai",
        model="gpt-5.5",
    )
    service = _ProgressChatAgent(_llm_rule_artifact())

    events = await service.stream_turn(
        session,
        org_id,
        None,
        conversation,
        content="Create a rule to deny Customer Agent deletion operations",
        provider=None,
        model=None,
    )

    kinds = [event.type for event in events]
    assert kinds.index("thinking_delta") < kinds.index("action_pending")
    assert {"delta": "Matching .env paths."} in [event.payload for event in events]


def test_rule_card_explains_the_rule_with_examples_and_overlaps() -> None:
    from aegis.api.chat_agent import _rule_card_summary

    draft = RuleDraftArtifact(
        name="block-env-variants",
        summary="Block agents from reading .env variants.",
        dsl_source='policy "block-env-variants"\n  when Action\n  then deny',
        description="Blocks file access to .env.local and .env.production.",
        category="code",
        examples=[
            {"scenario": "Read /app/.env.production", "outcome": "blocked"},
            {"scenario": "Read /app/README.md", "outcome": "allowed"},
        ],
        confidence=0.9,
    )
    draft._overlaps = [
        {
            "existing": {"id": "x", "name": "Platform: High-risk action governance"},
            "proposed_effect": "deny",
            "existing_effect": "escalate",
            "related": True,
        }
    ]

    card = _rule_card_summary(draft)

    assert "Blocks file access to .env.local" in card
    assert "• Blocked: Read /app/.env.production" in card
    assert "• Allowed: Read /app/README.md" in card
    assert "“Approval for destructive actions” (mandatory)" in card
    assert "block takes precedence" in card


async def test_rule_verification_error_is_explained_in_plain_language() -> None:
    from aegis.kernel.constraints import ConstraintVerificationError

    class _DuplicateChatAgent(_ArtifactChatAgent):
        async def _build_rule_artifact(self, *args, **kwargs):
            raise ConstraintVerificationError(
                "equivalent_constraint",
                "'block-env' already provides the same behavior",
                existing={"id": "x", "name": "block-env", "version": 1},
            )

    org_id = uuid4()
    conversation = ChatConversation(
        id=uuid4(), organization_id=org_id, title="AEGIS Agent", provider="openai", model="m"
    )
    events = await _DuplicateChatAgent(_llm_rule_artifact()).stream_turn(
        _AddingSession(),
        org_id,
        None,
        conversation,
        content="Create a rule to block reading .env",
        provider=None,
        model=None,
    )

    assert "`block-env` already does exactly this" in sse(events)


def test_change_requests_route_to_rule_editing() -> None:
    from aegis.api.chat_agent import _classify_intent

    assert _classify_intent("Change the block-customer-agent-deletion rule to escalate") == (
        "rule_edit"
    )
    assert _classify_intent("Update that rule so it also covers purge") == "rule_edit"
    assert _classify_intent("Why did the rule change?") != "rule_edit"
    assert _classify_intent("Create a rule to deny Customer Agent deletion") == "rule"


async def test_editing_a_named_rule_drafts_a_signed_replacement_of_that_rule() -> None:
    org_id = uuid4()
    existing = SimpleNamespace(
        id=uuid4(),
        name="block-customer-agent-deletion",
        dsl_source=_llm_rule_artifact().dsl_source,
        description="Stops the customer agent deleting data.",
        category="custom",
        examples=[],
        enabled=True,
    )
    captured = {}

    class _EditingChatAgent(_ArtifactChatAgent):
        async def _run_sdk_rule_creator(self, *args, content, **kwargs):
            captured["request"] = content
            return self.artifact

    # The revised rule keeps its name: the conflict check must not count the rule itself.
    session = _EditSession([existing], same_name=existing)
    conversation = ChatConversation(
        id=uuid4(), organization_id=org_id, title="AEGIS Agent", provider="openai", model="m"
    )
    events = await _EditingChatAgent(_llm_rule_artifact()).stream_turn(
        session,
        org_id,
        None,
        conversation,
        content="Change the block-customer-agent-deletion rule to also block purges",
        provider=None,
        model=None,
    )

    action = next(item for item in session.added if isinstance(item, ChatAction))
    assert action.internal_payload["replace_rule_id"] == str(existing.id)
    assert action.internal_payload["edit"] is True
    assert "Stops the customer agent deleting data." in captured["request"]
    assert "also block purges" in captured["request"]
    assert "drafted changes to `block-customer-agent-deletion`" in sse(events)


async def test_editing_without_naming_a_rule_asks_which_one() -> None:
    rule = SimpleNamespace(id=uuid4(), name="block-customer-agent-deletion")
    session = _EditSession([rule])
    conversation = ChatConversation(
        id=uuid4(), organization_id=uuid4(), title="AEGIS Agent", provider="openai", model="m"
    )
    events = await _ArtifactChatAgent(_llm_rule_artifact()).stream_turn(
        session,
        conversation.organization_id,
        None,
        conversation,
        content="Please modify my rule so it escalates",
        provider=None,
        model=None,
    )

    assert not any(isinstance(item, ChatAction) for item in session.added)
    assert "Which rule should I change?" in sse(events)
    assert "block-customer-agent-deletion" in sse(events)


class _EditSession(_RuleScalarSession):
    def __init__(self, rules, same_name=None) -> None:
        super().__init__(rules)
        self.same_name = same_name

    async def scalar(self, statement):
        # Rule lookups (by name or shape) find the rule being edited; nothing else exists.
        return self.same_name if "FROM rules" in str(statement) else None
