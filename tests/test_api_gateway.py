"""FastAPI gateway tests for Task B1."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from aegis.api.app import create_app
from aegis.api.audit_events import AuditEventFilters
from aegis.api.auth import make_test_jwt
from aegis.api.cache import InMemoryCache
from aegis.api.settings import ApiSettings
from aegis.api.stores import (
    AgentCreate,
    AgentDecisionRow,
    AgentDecisionSummary,
    AgentUpdate,
    ApiKeyCandidate,
    ViolationBreakdown,
)
from aegis.types import (
    ActionContext,
    ClassifiedAction,
    DecisionVerdict,
    EvaluationPhase,
    GovernanceDecision,
)

ORG_ID = UUID("20000000-0000-0000-0000-000000000001")
AGENT_ID = UUID("20000000-0000-0000-0000-0000000000aa")
JWT_SECRET = "test-secret"


def test_bad_api_key_returns_401() -> None:
    client, _store = _client()

    response = client.post(
        "/v1/evaluate",
        headers={"x-api-key": "bad_key_material"},
        json=_action_payload(),
    )

    assert response.status_code == 401
    assert response.headers["x-request-id"]


def test_valid_api_key_evaluates_and_result_eval_uses_audit_id() -> None:
    api_key = "aegk_good_test_key"
    client, store = _client()
    store.add_api_key(api_key, org_id=ORG_ID, agent_id=AGENT_ID)

    response = client.post(
        "/v1/evaluate",
        headers={"x-api-key": api_key},
        json=_action_payload(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["decision"] == "allow"
    assert payload["audit_id"] == "audit-input-1"

    result_response = client.post(
        "/v1/evaluate_result",
        headers={"authorization": f"Bearer {api_key}"},
        json={"audit_id": payload["audit_id"], "result": "ok", "result_metadata": {"rows": 1}},
    )

    assert result_response.status_code == 200
    assert result_response.json()["evaluation_phase"] == "output"


def test_register_and_list_agents_require_admin_jwt() -> None:
    client, _store = _client()
    token = _admin_jwt()

    create_response = client.post(
        "/v1/agents",
        headers={"authorization": f"Bearer {token}"},
        json={"name": "production-bank-bot", "framework": "openai-agents"},
    )

    assert create_response.status_code == 201
    body = create_response.json()
    assert body["agent"]["name"] == "production-bank-bot"
    assert body["key"]["api_key"].startswith("aegk_")
    assert body["key"]["prefix"] == body["key"]["api_key"][:8]

    list_response = client.get("/v1/agents", headers={"authorization": f"Bearer {token}"})
    assert list_response.status_code == 200
    assert [agent["name"] for agent in list_response.json()] == ["production-bank-bot"]


def test_agent_detail_status_keys_and_rotation_lifecycle() -> None:
    client, _store = _client()
    token = _admin_jwt()

    create_response = client.post(
        "/v1/agents",
        headers={"authorization": f"Bearer {token}"},
        json={"name": "lifecycle-agent", "framework": "custom"},
    )
    assert create_response.status_code == 201
    created = create_response.json()
    agent_id = created["agent"]["id"]
    original_key = created["key"]["api_key"]

    detail = client.get(f"/v1/agents/{agent_id}", headers={"authorization": f"Bearer {token}"})
    assert detail.status_code == 200
    assert detail.json()["name"] == "lifecycle-agent"
    assert detail.json()["total_decisions"] == 0

    patch = client.patch(
        f"/v1/agents/{agent_id}",
        headers={"authorization": f"Bearer {token}"},
        json={"status": "disabled"},
    )
    assert patch.status_code == 200
    assert patch.json()["status"] == "disabled"

    keys = client.get(
        f"/v1/agents/{agent_id}/keys",
        headers={"authorization": f"Bearer {token}"},
    )
    assert keys.status_code == 200
    assert len(keys.json()) == 1
    assert "api_key" not in keys.json()[0]

    rotated = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers={"authorization": f"Bearer {token}"},
        json={"scopes": ["evaluate"]},
    )
    assert rotated.status_code == 201
    rotated_body = rotated.json()
    assert rotated_body["api_key"].startswith("aegk_")

    disabled_eval = client.post(
        "/v1/evaluate",
        headers={"x-api-key": original_key},
        json=_action_payload(),
    )
    assert disabled_eval.status_code == 401

    reenable = client.patch(
        f"/v1/agents/{agent_id}",
        headers={"authorization": f"Bearer {token}"},
        json={"status": "active"},
    )
    assert reenable.status_code == 200

    original_eval = client.post(
        "/v1/evaluate",
        headers={"x-api-key": original_key},
        json=_action_payload(),
    )
    assert original_eval.status_code == 200

    revoke = client.delete(
        f"/v1/keys/{created['key']['id']}",
        headers={"authorization": f"Bearer {token}"},
    )
    assert revoke.status_code == 200

    revoked_eval = client.post(
        "/v1/evaluate",
        headers={"x-api-key": original_key},
        json=_action_payload(),
    )
    assert revoked_eval.status_code == 401

    rotated_eval = client.post(
        "/v1/evaluate",
        headers={"x-api-key": rotated_body["api_key"]},
        json=_action_payload(),
    )
    assert rotated_eval.status_code == 200


def test_agent_decision_summary_uses_audit_cache_shape() -> None:
    client, store = _client()
    token = _admin_jwt()
    create_response = client.post(
        "/v1/agents",
        headers={"authorization": f"Bearer {token}"},
        json={"name": "summary-agent"},
    )
    agent_id = UUID(create_response.json()["agent"]["id"])
    first_id = uuid4()
    store.add_decision(
        agent_id=agent_id,
        audit_id=first_id,
        decision="deny",
        violations=["PII access requires user context"],
        timestamp=datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
    )
    store.add_decision(
        agent_id=agent_id,
        audit_id=uuid4(),
        decision="allow",
        violations=[],
        timestamp=datetime(2026, 5, 1, 12, 5, tzinfo=UTC),
    )

    response = client.get(
        f"/v1/agents/{agent_id}/decisions",
        headers={"authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total_decisions"] == 2
    assert body["violation_rate"] == 50.0
    assert body["violation_breakdown"] == [
        {"label": "PII access requires user context", "count": 1}
    ]
    assert body["recent_decisions"][1]["id"] == str(first_id)


def test_list_audit_events_filters_by_decision() -> None:
    client, store = _client()
    token = _admin_jwt()
    store.add_decision(
        agent_id=AGENT_ID,
        audit_id=uuid4(),
        decision="deny",
        violations=["PII access requires user context"],
        timestamp=datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
    )
    store.add_decision(
        agent_id=AGENT_ID,
        audit_id=uuid4(),
        decision="allow",
        violations=[],
        timestamp=datetime(2026, 5, 1, 12, 5, tzinfo=UTC),
    )

    response = client.get(
        "/v1/audit/events?decision=deny",
        headers={"authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body["events"]) == 1
    assert body["events"][0]["decision"] == "deny"
    assert body["events"][0]["audit_id"]


def test_list_audit_events_filters_by_violated_shape_and_accepts_10k_limit() -> None:
    client, store = _client()
    token = _admin_jwt()
    store.add_decision(
        agent_id=AGENT_ID,
        audit_id=uuid4(),
        decision="deny",
        violations=["aegis:FinancialApprovalShape"],
        timestamp=datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
    )
    store.add_decision(
        agent_id=AGENT_ID,
        audit_id=uuid4(),
        decision="deny",
        violations=["aegis:PIIUserContextShape"],
        timestamp=datetime(2026, 5, 1, 12, 5, tzinfo=UTC),
    )

    response = client.get(
        "/v1/audit/events?limit=10000&violated_shape=aegis:FinancialApprovalShape",
        headers={"authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body["events"]) == 1
    assert body["events"][0]["violations"] == ["aegis:FinancialApprovalShape"]


def test_audit_sparql_runs_authenticated_select_query() -> None:
    client, _store = _client()
    token = _admin_jwt()

    response = client.post(
        "/v1/audit/sparql",
        headers={"authorization": f"Bearer {token}"},
        json={
            "query": (
                "PREFIX aegis: <http://aegis.dev/ontology#>\nSELECT ?audit_id ?decision WHERE {}"
            ),
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "columns": ["audit_id", "decision"],
        "rows": [{"audit_id": "audit-input-1", "decision": "deny"}],
    }


def test_audit_sparql_rejects_mutating_and_external_queries() -> None:
    client, _store = _client()
    token = _admin_jwt()

    update_response = client.post(
        "/v1/audit/sparql",
        headers={"authorization": f"Bearer {token}"},
        json={"query": "DELETE WHERE { ?s ?p ?o }"},
    )
    service_response = client.post(
        "/v1/audit/sparql",
        headers={"authorization": f"Bearer {token}"},
        json={"query": "SELECT ?s WHERE { SERVICE <https://example.test/sparql> { ?s ?p ?o } }"},
    )

    assert update_response.status_code == 400
    assert service_response.status_code == 400


def test_agent_api_keys_cannot_subscribe_to_organization_audit_streams() -> None:
    import pytest
    from starlette.websockets import WebSocketDisconnect

    api_key = "aegk_stream"
    client, store = _client()
    store.add_api_key(api_key, org_id=ORG_ID, agent_id=AGENT_ID)
    with client, pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/v1/audit/stream?token={api_key}"):
            pass


def test_key_revocation_is_org_scoped() -> None:
    client, store = _client()
    other_key = store.add_api_key(
        "aegk_other_org_key",
        org_id=UUID("20000000-0000-0000-0000-000000000002"),
        agent_id=AGENT_ID,
    )

    response = client.delete(
        f"/v1/keys/{other_key.id}",
        headers={"authorization": f"Bearer {_admin_jwt()}"},
    )

    assert response.status_code == 404
    assert other_key.revoked_at is None


def test_agent_registration_rejects_api_key_principal() -> None:
    api_key = "aegk_eval_only"
    client, store = _client()
    store.add_api_key(api_key, org_id=ORG_ID, agent_id=AGENT_ID)

    response = client.post(
        "/v1/agents",
        headers={"x-api-key": api_key},
        json={"name": "not-admin"},
    )

    assert response.status_code == 403


def test_disabled_agent_api_key_is_rejected_after_cached_use() -> None:
    client, _store = _client()
    token = _admin_jwt()
    created = client.post(
        "/v1/agents",
        headers={"authorization": f"Bearer {token}"},
        json={"name": "disable-cache-agent"},
    ).json()
    agent_id = created["agent"]["id"]
    api_key = created["key"]["api_key"]

    first = client.post("/v1/evaluate", headers={"x-api-key": api_key}, json=_action_payload())
    assert first.status_code == 200

    patch = client.patch(
        f"/v1/agents/{agent_id}",
        headers={"authorization": f"Bearer {token}"},
        json={"status": "disabled"},
    )
    assert patch.status_code == 200

    second = client.post("/v1/evaluate", headers={"x-api-key": api_key}, json=_action_payload())
    assert second.status_code == 401


def test_revoke_key_invalidates_cached_api_key() -> None:
    api_key = "aegk_revoke_me"
    client, store = _client()
    created = store.add_api_key(api_key, org_id=ORG_ID, agent_id=AGENT_ID)

    first = client.post("/v1/evaluate", headers={"x-api-key": api_key}, json=_action_payload())
    assert first.status_code == 200
    assert store.lookup_count == 1

    revoke = client.delete(
        f"/v1/keys/{created.id}",
        headers={"authorization": f"Bearer {_admin_jwt()}"},
    )
    assert revoke.status_code == 200

    second = client.post("/v1/evaluate", headers={"x-api-key": api_key}, json=_action_payload())
    assert second.status_code == 401
    assert store.lookup_count == 2


def test_rate_limit_returns_429() -> None:
    api_key = "aegk_limited"
    client, store = _client(
        settings=ApiSettings(
            jwt_secret=JWT_SECRET,
            rate_limit_requests=1,
            rate_limit_window_seconds=60,
        )
    )
    store.add_api_key(api_key, org_id=ORG_ID, agent_id=AGENT_ID)

    first = client.post("/v1/evaluate", headers={"x-api-key": api_key}, json=_action_payload())
    second = client.post("/v1/evaluate", headers={"x-api-key": api_key}, json=_action_payload())

    assert first.status_code == 200
    assert second.status_code == 429


def test_ops_endpoints_are_unauthenticated() -> None:
    client, _store = _client()

    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 503
    metrics = client.get("/metrics")

    assert metrics.status_code == 200
    assert "aegis_api_requests_total" in metrics.text


def test_public_auth_rate_limits_cannot_be_bypassed_with_forwarded_header() -> None:
    client, _ = _client(settings=ApiSettings(jwt_secret=JWT_SECRET, rate_limit_requests=1))
    first = client.post("/v1/auth/login", json={"email": "u@test", "password": "test"})
    assert first.status_code == 503  # No database in this test app.
    second = client.post(
        "/v1/auth/signup/start",
        headers={"x-forwarded-for": "1.2.3.4"},
        json={"email": "u@test", "password": "password", "organization_name": "test"},
    )
    assert second.status_code == 429
    assert client.post("/v1/auth/login-extra").status_code == 401


def _client(settings: ApiSettings | None = None) -> tuple[TestClient, InMemoryGatewayStore]:
    settings = settings or ApiSettings(jwt_secret=JWT_SECRET)
    store = InMemoryGatewayStore()
    app = create_app(
        settings=settings,
        cache=InMemoryCache(),
        api_key_store=store,
        agent_store=store,
        audit_event_store=store,
        engine_provider=FakeEngineProvider(),
    )
    return TestClient(app), store


def _action_payload() -> dict:
    return {
        "agent_name": "bank-agent",
        "tool_name": "lookup_balance",
        "tool_args": {"account_id": "acct-1"},
        "user_id": "user-1",
        "timestamp": "2026-05-01T12:00:00Z",
    }


def _admin_jwt() -> str:
    return make_test_jwt(
        {
            "org_id": str(ORG_ID),
            "sub": "admin@example.test",
            "role": "admin",
            "scopes": ["*"],
            "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
        },
        JWT_SECRET,
    )


class FakeEngineProvider:
    def __init__(self) -> None:
        self.engine = FakeEngine()

    async def get_engine(self, tenant_id: UUID) -> FakeEngine:
        return self.engine

    async def aclose(self) -> None:
        return None


class FakeEngine:
    async def evaluate(
        self,
        ctx: ActionContext,
        *,
        audit_agent_id: UUID | None = None,
    ) -> GovernanceDecision:
        return GovernanceDecision(
            action=ClassifiedAction(
                context=ctx,
                action_types=["aegis:Action"],
                risk_level="aegis:LowRisk",
                reasoning="test",
            ),
            allowed=True,
            decision=DecisionVerdict.ALLOW,
            action_id="audit-input-1",
            evaluation_phase=EvaluationPhase.INPUT,
        )

    async def evaluate_result(
        self,
        ctx: ActionContext,
        result: str,
        input_decision: GovernanceDecision,
        result_metadata: dict | None = None,
        audit_agent_id: UUID | None = None,
    ) -> GovernanceDecision:
        return GovernanceDecision(
            action=input_decision.action,
            allowed=True,
            decision=DecisionVerdict.ALLOW,
            action_id=input_decision.action_id,
            evaluation_phase=EvaluationPhase.OUTPUT,
        )

    async def query_audit(self, sparql: str) -> list[dict[str, str]]:
        assert "SELECT" in sparql
        return [{"audit_id": "audit-input-1", "decision": "deny"}]


@dataclass
class StoredKey:
    id: UUID
    organization_id: UUID
    agent_id: UUID | None
    prefix: str
    key_hash: str
    scopes: list[str]
    revoked: bool = False
    created_at: datetime = datetime.now(UTC)
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class InMemoryGatewayStore:
    def __init__(self) -> None:
        self._hasher = PasswordHasher()
        self.keys: dict[UUID, StoredKey] = {}
        self.agents: list[SimpleNamespace] = []
        self.decisions: list[SimpleNamespace] = []
        self.lookup_count = 0

    def add_api_key(
        self,
        plain_key: str,
        *,
        org_id: UUID,
        agent_id: UUID | None,
        scopes: list[str] | None = None,
    ) -> StoredKey:
        if agent_id is not None and not any(
            agent.id == agent_id and agent.organization_id == org_id for agent in self.agents
        ):
            self.agents.append(
                SimpleNamespace(
                    id=agent_id,
                    organization_id=org_id,
                    name=f"agent-{agent_id}",
                    description=None,
                    framework="custom",
                    authorized_by="test",
                    status="active",
                    metadata_={},
                    created_at=datetime.now(UTC),
                )
            )
        stored = StoredKey(
            id=uuid4(),
            organization_id=org_id,
            agent_id=agent_id,
            prefix=plain_key[:8],
            key_hash=self._hasher.hash(plain_key),
            scopes=scopes or ["evaluate"],
        )
        self.keys[stored.id] = stored
        return stored

    async def lookup_active_by_prefix(self, prefix: str) -> list[ApiKeyCandidate]:
        self.lookup_count += 1
        return [
            ApiKeyCandidate(
                id=key.id,
                organization_id=key.organization_id,
                agent_id=key.agent_id,
                prefix=key.prefix,
                key_hash=key.key_hash,
                scopes=tuple(key.scopes),
            )
            for key in self.keys.values()
            if key.prefix == prefix
            and key.revoked_at is None
            and (key.expires_at is None or key.expires_at > datetime.now(UTC))
            and self._agent_is_active(key.agent_id)
        ]

    async def touch_last_used(self, key_id: UUID, org_id: UUID) -> None:
        key = self.keys.get(key_id)
        if key is not None and key.organization_id == org_id:
            key.last_used_at = datetime.now(UTC)

    async def list_agents(self, session, org_id: UUID) -> list[SimpleNamespace]:
        return [agent for agent in self.agents if agent.organization_id == org_id]

    async def get_agent(self, session, org_id: UUID, agent_id: UUID) -> SimpleNamespace | None:
        return next(
            (
                agent
                for agent in self.agents
                if agent.id == agent_id and agent.organization_id == org_id
            ),
            None,
        )

    async def update_agent(
        self,
        session,
        org_id: UUID,
        agent_id: UUID,
        update: AgentUpdate,
    ) -> SimpleNamespace | None:
        agent = await self.get_agent(session, org_id, agent_id)
        if agent is None:
            return None
        agent.status = update.status
        return agent

    async def create_agent_with_key(
        self,
        session,
        org_id: UUID,
        create: AgentCreate,
        *,
        prefix: str,
        key_hash: str,
    ) -> tuple[SimpleNamespace, StoredKey]:
        agent = SimpleNamespace(
            id=uuid4(),
            organization_id=org_id,
            name=create.name,
            description=create.description,
            framework=create.framework,
            authorized_by=create.authorized_by,
            status="active",
            metadata_=create.metadata or {},
            created_at=datetime.now(UTC),
        )
        key = StoredKey(
            id=uuid4(),
            organization_id=org_id,
            agent_id=agent.id,
            prefix=prefix,
            key_hash=key_hash,
            scopes=list(create.scopes),
            created_at=datetime.now(UTC),
        )
        self.agents.insert(0, agent)
        self.keys[key.id] = key
        return agent, key

    async def list_agent_keys(self, session, org_id: UUID, agent_id: UUID) -> list[StoredKey]:
        if await self.get_agent(session, org_id, agent_id) is None:
            return []
        return [
            key
            for key in self.keys.values()
            if key.organization_id == org_id and key.agent_id == agent_id
        ]

    async def create_agent_key(
        self,
        session,
        org_id: UUID,
        agent_id: UUID,
        *,
        prefix: str,
        key_hash: str,
        scopes: tuple[str, ...],
    ) -> StoredKey | None:
        if await self.get_agent(session, org_id, agent_id) is None:
            return None
        key = StoredKey(
            id=uuid4(),
            organization_id=org_id,
            agent_id=agent_id,
            prefix=prefix,
            key_hash=key_hash,
            scopes=list(scopes),
            created_at=datetime.now(UTC),
        )
        self.keys[key.id] = key
        return key

    async def revoke_key(self, session, org_id: UUID, key_id: UUID) -> StoredKey | None:
        key = self.keys.get(key_id)
        if key is None or key.organization_id != org_id:
            return None
        key.revoked = True
        key.revoked_at = datetime.now(UTC)
        return key

    async def summarize_agent_decisions(
        self,
        session,
        org_id: UUID,
        agent_id: UUID,
        *,
        limit: int = 25,
    ) -> AgentDecisionSummary:
        events = sorted(
            [
                decision
                for decision in self.decisions
                if decision.organization_id == org_id and decision.agent_id == agent_id
            ],
            key=lambda event: event.timestamp,
            reverse=True,
        )
        total = len(events)
        violating = sum(1 for event in events if event.decision != "allow")
        breakdown: dict[str, int] = {}
        for event in events:
            if event.decision == "allow":
                continue
            for label in event.violations or [event.decision]:
                breakdown[label] = breakdown.get(label, 0) + 1
        return AgentDecisionSummary(
            agent_id=agent_id,
            last_seen=events[0].timestamp if events else None,
            total_decisions=total,
            violation_rate=(violating / total * 100.0) if total else 0.0,
            violation_breakdown=tuple(
                ViolationBreakdown(label=label, count=count)
                for label, count in sorted(
                    breakdown.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )
            ),
            recent_decisions=tuple(
                AgentDecisionRow(
                    id=event.id,
                    tool_name=event.tool_name,
                    action_types=tuple(event.action_types),
                    risk_level=event.risk_level,
                    decision=event.decision,
                    violations=tuple(event.violations),
                    timestamp=event.timestamp,
                    full_payload=event.full_payload,
                )
                for event in events[:limit]
            ),
        )

    async def list_events(
        self,
        session,
        org_id: UUID,
        filters: AuditEventFilters,
    ) -> list[SimpleNamespace]:
        events = [
            decision
            for decision in self.decisions
            if decision.organization_id == org_id
            and (filters.decision is None or decision.decision == filters.decision)
            and (filters.agent_id is None or decision.agent_id == filters.agent_id)
            and (filters.action_type is None or filters.action_type in decision.action_types)
            and (filters.violated_shape is None or filters.violated_shape in decision.violations)
            and (filters.since is None or decision.timestamp >= filters.since)
            and (filters.before is None or decision.timestamp < filters.before)
        ]
        return sorted(events, key=lambda event: event.timestamp, reverse=True)[: filters.limit]

    def add_decision(
        self,
        *,
        agent_id: UUID,
        audit_id: UUID,
        decision: str,
        violations: list[str],
        timestamp: datetime,
    ) -> None:
        self.decisions.append(
            SimpleNamespace(
                id=audit_id,
                organization_id=ORG_ID,
                agent_id=agent_id,
                tool_name="lookup_customer",
                action_types=["aegis:PIIAccess"],
                risk_level="aegis:HighRisk",
                decision=decision,
                violations=violations,
                timestamp=timestamp,
                full_payload={
                    "test": True,
                    "audit_id": f"http://aegis.dev/ontology#action_{audit_id}",
                    "evaluation_phase": "input",
                },
            )
        )

    def _agent_is_active(self, agent_id: UUID | None) -> bool:
        if agent_id is None:
            return True
        agent = next((item for item in self.agents if item.id == agent_id), None)
        return agent is None or agent.status == "active"
