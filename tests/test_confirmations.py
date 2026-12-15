"""The agent asks its user to confirm an escalated call; a clear yes approves it once."""

from __future__ import annotations

from fastapi.testclient import TestClient

import aegis.api.confirmations as confirmations
from aegis.api.app import create_app
from aegis.api.cache import InMemoryCache
from aegis.api.settings import ApiSettings
from aegis.confirmation_judge import Judgement, read_reply
from aegis.types import ClassifiedAction, DecisionVerdict, EvaluationPhase, GovernanceDecision

from .test_api_gateway import (
    AGENT_ID,
    JWT_SECRET,
    ORG_ID,
    FakeEngine,
    FakeEngineProvider,
    InMemoryGatewayStore,
)

KEY = "aegk_confirm_test_key"


def test_reading_replies_by_rules_without_a_model() -> None:
    def outcome(text):
        return read_reply(text).outcome

    assert outcome("Yes, go ahead") == "approved"
    assert outcome("ok") == "approved"
    # Negative words that mean yes.
    assert outcome("No problem, go ahead") == "approved"
    assert outcome("No worries, do it") == "approved"
    assert outcome("I don't mind") == "approved"
    # Refusals, second thoughts, and conditions are not a yes.
    assert outcome("No, don't do that") == "declined"
    assert outcome("yes... actually wait") == "declined"
    assert outcome("Yes, but only C-1001") == "declined"
    assert outcome("what does that mean?") == "unclear"
    assert outcome("hmm") == "unclear"


def test_escalated_call_runs_once_after_the_user_confirms() -> None:
    client, engine = _client()
    call = {"agent_name": "support", "tool_name": "delete_customer", "tool_args": {"id": "c-9"}}

    # Claiming approval does nothing: only a confirmation the user gave counts.
    held = client.post("/v1/evaluate", headers=_auth(), json={**call, "has_human_approval": True})
    assert held.json()["decision"] == "escalate"
    confirmation = held.json()["confirmation"]
    # The question names the call and its arguments, so the person knows what they approve.
    assert "delete_customer" in confirmation["question"] and "id: c-9" in confirmation["question"]
    assert "Ask the user" in confirmation["agent_instruction"]

    reply = f"/v1/confirmations/{confirmation['id']}/reply"
    unclear = client.post(reply, headers=_auth(), json={"message": "hmm, why?"})
    assert unclear.json()["status"] == "pending"
    yes = client.post(reply, headers=_auth(), json={"message": "Yes, go ahead", "user_id": "u-1"})
    assert yes.json()["status"] == "approved"

    # The approval covers exactly the call that was asked about.
    other = {**call, "tool_args": {"id": "c-10"}, "confirmation_id": confirmation["id"]}
    assert client.post("/v1/evaluate", headers=_auth(), json=other).json()["decision"] == (
        "escalate"
    )
    retried = client.post(
        "/v1/evaluate", headers=_auth(), json={**call, "confirmation_id": confirmation["id"]}
    )
    assert retried.json()["decision"] == "allow"
    assert engine.seen[-1].confirmation["reply"] == "Yes, go ahead"
    assert engine.seen[-1].confirmation["confirmed_by"] == "u-1"

    # Once.
    again = client.post(
        "/v1/evaluate", headers=_auth(), json={**call, "confirmation_id": confirmation["id"]}
    )
    assert again.json()["decision"] == "escalate"


def test_a_declined_confirmation_never_approves() -> None:
    client, _engine = _client()
    call = {"agent_name": "support", "tool_name": "delete_customer", "tool_args": {"id": "c-9"}}
    confirmation = client.post("/v1/evaluate", headers=_auth(), json=call).json()["confirmation"]
    reply = f"/v1/confirmations/{confirmation['id']}/reply"
    assert client.post(reply, headers=_auth(), json={"message": "no"}).json()["status"] == (
        "declined"
    )
    assert client.post(reply, headers=_auth(), json={"message": "yes"}).json()["status"] == (
        "declined"
    )
    retried = client.post(
        "/v1/evaluate", headers=_auth(), json={**call, "confirmation_id": confirmation["id"]}
    )
    assert retried.json()["decision"] == "escalate"


class _ReviewingEngine(FakeEngine):
    """Holds every call for review unless a person approved it."""

    def __init__(self) -> None:
        self.seen = []

    async def evaluate(self, ctx, *, audit_agent_id=None):
        self.seen.append(ctx)
        approved = ctx.has_human_approval
        return GovernanceDecision(
            action=ClassifiedAction(
                context=ctx, action_types=["aegis:Action"], risk_level="aegis:LowRisk"
            ),
            allowed=approved,
            violations=[] if approved else ["Deleting customers needs the user's OK"],
            decision=DecisionVerdict.ALLOW if approved else DecisionVerdict.ESCALATE,
            action_id=f"audit-{len(self.seen)}",
            evaluation_phase=EvaluationPhase.INPUT,
        )


def _client():
    store = InMemoryGatewayStore()
    store.add_api_key(KEY, org_id=ORG_ID, agent_id=AGENT_ID)
    provider = FakeEngineProvider()
    provider.engine = _ReviewingEngine()
    app = create_app(
        settings=ApiSettings(jwt_secret=JWT_SECRET),
        cache=InMemoryCache(),
        api_key_store=store,
        agent_store=store,
        audit_event_store=store,
        engine_provider=provider,
    )
    return TestClient(app), provider.engine


def _auth() -> dict[str, str]:
    return {"authorization": f"Bearer {KEY}"}


def test_a_model_reads_the_reply_in_context(monkeypatch) -> None:
    seen = {}

    async def judge(**kwargs):
        seen.update(kwargs)
        return Judgement(outcome="approved", reason="They agreed to delete c-9.")

    monkeypatch.setattr(confirmations, "judge_reply", judge)
    client, engine = _client()
    call = {"agent_name": "support", "tool_name": "delete_customer", "tool_args": {"id": "c-9"}}
    confirmation = client.post("/v1/evaluate", headers=_auth(), json=call).json()["confirmation"]
    reply = client.post(
        f"/v1/confirmations/{confirmation['id']}/reply",
        headers=_auth(),
        json={"message": "No problem, go ahead", "user_id": "u-1"},
    )
    assert reply.json()["status"] == "approved"
    assert '"id": "c-9"' in seen["action"] and not seen["asked_by_agent"]
    client.post(
        "/v1/evaluate", headers=_auth(), json={**call, "confirmation_id": confirmation["id"]}
    )
    assert engine.seen[-1].confirmation["judgement"] == "They agreed to delete c-9."


def test_an_agents_own_question_needs_a_model_to_count() -> None:
    # With no model configured, the agent's own wording can't be checked: Aegis asks instead.
    client, _engine = _client()
    call = {"agent_name": "support", "tool_name": "delete_customer", "tool_args": {"id": "c-9"}}
    confirmation = client.post("/v1/evaluate", headers=_auth(), json=call).json()["confirmation"]
    reply = client.post(
        f"/v1/confirmations/{confirmation['id']}/reply",
        headers=_auth(),
        json={"message": "yes", "agent_question": "Should I tidy things up?"},
    )
    assert reply.json()["status"] == "pending"


def test_only_coding_assistants_report_their_permission_prompt() -> None:
    client, _engine = _client()
    call = {"agent_name": "support", "tool_name": "delete_customer", "tool_args": {"id": "c-9"}}
    confirmation = client.post("/v1/evaluate", headers=_auth(), json=call).json()["confirmation"]
    reply = client.post(
        f"/v1/confirmations/{confirmation['id']}/reply",
        headers=_auth(),
        json={"message": "approved", "source": "assistant_prompt"},
    )
    assert reply.status_code == 403
