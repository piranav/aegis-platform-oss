"""Database-backed IT-to-developer acceptance and revocation tests.

Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

import asyncio
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.pool import NullPool

from aegis.api.app import create_app
from aegis.api.auth import hash_password, make_dashboard_jwt, make_test_jwt
from aegis.api.settings import ApiSettings
from aegis.db.models import Organization, Rule, User
from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.kernel.models import Membership, OrganizationalUnit
from aegis.kernel.service import provision_organization

URL = os.getenv("KERNEL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
SECRET = "kernel-integration-secret"


@pytest.fixture
def platform(request):
    org_id, owner_id, developer_id = uuid4(), uuid4(), uuid4()

    async def seed():
        engine = create_async_engine_from_url(URL, poolclass=NullPool)
        factory = create_session_factory(engine)
        async with factory() as session:
            async with session.begin():
                await set_current_org(session, org_id)
                session.add(
                    Organization(
                        id=org_id,
                        name="Kernel acceptance",
                        slug=f"kernel-{org_id}",
                        fuseki_dataset=f"kernel-{org_id}",
                        settings={"onboarding_complete": True},
                    )
                )
                await session.flush()
                session.add_all(
                    [
                        User(
                            id=owner_id,
                            organization_id=org_id,
                            email=f"{owner_id}@example.test",
                            password_hash=hash_password("test-password"),
                            role="owner",
                            email_verified_at=datetime.now(UTC),
                        ),
                        User(
                            id=developer_id,
                            organization_id=org_id,
                            email=f"{developer_id}@example.test",
                            password_hash=hash_password("test-password"),
                            role="viewer",
                            email_verified_at=datetime.now(UTC),
                        ),
                    ]
                )
                await session.flush()
                await provision_organization(session, org_id, owner_id)
                if getattr(request, "param", "remediated") == "remediated":
                    # Legacy authorization tests use a remediated registry; the
                    # separate cutover tests exercise the shipped baseline.
                    await session.execute(
                        update(Rule)
                        .where(Rule.organization_id == org_id, Rule.name.startswith("Platform: "))
                        .values(enabled=False)
                    )
                session.add(Membership(organization_id=org_id, user_id=developer_id, active=True))
                root = await session.scalar(
                    select(OrganizationalUnit).where(
                        OrganizationalUnit.organization_id == org_id,
                        OrganizationalUnit.parent_id.is_(None),
                    )
                )
                root_id = root.id
        await engine.dispose()
        return root_id

    root = asyncio.run(seed())
    app = create_app(
        settings=ApiSettings(
            database_url=URL,
            jwt_secret=SECRET,
            classifier_provider="pattern",
            enable_rate_limit=False,
        )
    )

    def headers(user_id, role="owner"):
        token = make_dashboard_jwt(
            org_id=org_id,
            user_id=user_id,
            email=f"{user_id}@example.test",
            role=role,
            secret=SECRET,
        )
        return {"authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        yield (
            client,
            headers(owner_id),
            headers(developer_id),
            str(root),
            str(developer_id),
            org_id,
        )


DEVELOPER = (
    "agents.view",
    "agents.create",
    "agents.manage",
    "activity.view",
    "sessions.view",
    "inventory.view",
    "rules.view",
    "rules.assign",
)


def team_grants(unit, permissions=DEVELOPER):
    return [{"permission": p, "scope": "team", "unit_id": unit} for p in permissions]


def company_grants(*permissions):
    return [{"permission": p, "scope": "company", "unit_id": None} for p in permissions]


def access_of(client, headers, person):
    members = client.get("/v1/memberships", headers=headers).json()
    grants = next(m for m in members if m["user_id"] == person)["grants"]
    return [{k: g[k] for k in ("permission", "scope", "unit_id")} for g in grants]


def set_access(client, headers, person, grants):
    return client.put(f"/v1/people/{person}/access", headers=headers, json={"grants": grants})


def grant_team(client, headers, person, unit, permissions=DEVELOPER):
    current = access_of(client, headers, person)
    return set_access(client, headers, person, current + team_grants(unit, permissions))


def revoke_team(client, headers, person, unit):
    current = access_of(client, headers, person)
    return set_access(client, headers, person, [g for g in current if g["unit_id"] != unit])


def setup_teams(platform):
    client, owner, developer, root, person, org = platform
    a = client.post("/v1/org-units", headers=owner, json={"name": "Team A", "parent_id": root})
    b = client.post("/v1/org-units", headers=owner, json={"name": "Team B", "parent_id": root})
    assert a.status_code == b.status_code == 201
    a, b = a.json()["id"], b.json()["id"]
    grant = set_access(client, owner, person, team_grants(a))
    assert grant.status_code == 200, grant.text
    # The last value identifies the grant set to revoke (Team A's access).
    return client, owner, developer, a, b, person, a


def unapply(client, headers, rule_id):
    """Remove the company-wide assignment a new rule gets, to apply it somewhere narrower."""
    for assignment in client.get("/v1/rule-assignments", headers=headers).json():
        if assignment["rule_id"] == rule_id:
            removed = client.delete(f"/v1/rule-assignments/{assignment['id']}", headers=headers)
            assert removed.status_code == 200, removed.text


def test_team_isolation_cross_team_grant_and_stale_token_revocation(platform):
    c, admin, dev, a, b, person, grant_id = setup_teams(platform)
    one = c.post(
        "/v1/agents", headers=dev, json={"name": "a-agent", "unit_id": a, "owner_id": person}
    )
    two = c.post("/v1/agents", headers=admin, json={"name": "b-agent", "unit_id": b})
    assert one.status_code == two.status_code == 201, (one.text, two.text)
    b_id = two.json()["agent"]["id"]
    assert [r["name"] for r in c.get("/v1/agents", headers=dev).json()] == ["a-agent"]
    assert c.get(f"/v1/agents/{b_id}", headers=dev).status_code == 403
    assert c.post(f"/v1/agents/{b_id}/keys", headers=dev, json={}).status_code == 403
    assert (
        c.post(
            "/v1/audit/sparql", headers=dev, json={"query": "SELECT * WHERE {?s ?p ?o}"}
        ).status_code
        == 403
    )
    # People without "Manage people" can't change anyone's access, including their own.
    assert set_access(c, dev, person, company_grants("admin")).status_code == 403
    assert c.post("/v1/agents", headers=dev, json={"name": "bad", "unit_id": b}).status_code == 403
    second = grant_team(c, admin, person, b)
    assert second.status_code == 200, second.text
    assert len(c.get("/v1/agents", headers=dev).json()) == 2
    assert revoke_team(c, admin, person, b).status_code == 200
    assert c.get(f"/v1/agents/{b_id}", headers=dev).status_code == 403
    assert revoke_team(c, admin, person, grant_id).status_code == 200
    assert c.get("/v1/agents", headers=dev).json() == []


def test_inherited_rules_agent_moves_and_evaluation_binding(platform):
    c, admin, dev, a, b, person, _ = setup_teams(platform)
    rule = c.post(
        "/v1/rules",
        headers=admin,
        json={
            "name": "Block actions",
            "dsl_source": (
                'policy "block"\n  when Action\n  then deny\n  reason "Team restriction"'
            ),
        },
    )
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]
    unapply(c, admin, rule_id)
    assignment = c.post(
        "/v1/rule-assignments", headers=admin, json={"rule_id": rule_id, "unit_id": a}
    )
    assert assignment.status_code == 201
    agent = c.post(
        "/v1/agents", headers=dev, json={"name": "controlled", "unit_id": a, "owner_id": person}
    )
    other = c.post("/v1/agents", headers=admin, json={"name": "other", "unit_id": b})
    assert agent.status_code == other.status_code == 201
    identity = agent.json()["agent"]["id"]
    key = agent.json()["key"]["api_key"]
    policies = c.get(f"/v1/agents/{identity}/policies", headers=dev).json()["policies"]
    assert policies[0]["inherited"] and policies[0]["mandatory"]
    assert (
        c.delete(f"/v1/rule-assignments/{assignment.json()['id']}", headers=dev).status_code == 403
    )
    payload = {"agent_name": "spoofed", "tool_name": "lookup", "tool_args": {}}
    evaluated = c.post("/v1/evaluate", headers={"x-api-key": key}, json=payload)
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()["decision"] == "deny"
    cross = c.post(
        "/v1/evaluate_result",
        headers={"x-api-key": other.json()["key"]["api_key"]},
        json={"audit_id": evaluated.json()["audit_id"], "result": "okay"},
    )
    assert cross.status_code == 404
    owner = c.get("/v1/auth/me", headers=admin).json()["id"]
    moved = c.patch(
        f"/v1/agents/{identity}/placement", headers=admin, json={"unit_id": b, "owner_id": owner}
    )
    assert moved.status_code == 200, moved.text
    assert c.get(f"/v1/agents/{identity}/policies", headers=admin).json()["policies"] == []
    # Original restrictions survive a move when evaluating the original result.
    result = c.post(
        "/v1/evaluate_result",
        headers={"x-api-key": key},
        json={"audit_id": evaluated.json()["audit_id"], "result": "okay"},
    )
    assert result.status_code == 200, result.text
    events = c.get("/v1/audit/events", headers=dev).json()["events"]
    assert events and all(e["full_payload"]["kernel"]["unit_id"] == a for e in events)
    bad = c.post(
        f"/v1/rules/{rule_id}/versions",
        headers=admin,
        json={"name": "Block actions", "dsl_source": "invalid"},
    )
    assert bad.status_code == 422
    assert c.get(f"/v1/rules/{rule_id}/versions", headers=admin).json()[0]["version"] == 1


def test_invitation_binding_single_use_and_new_identity(platform):
    c, admin, _, root, _, _ = platform
    email = f"{uuid4()}@example.test"
    invite = c.post(
        "/v1/invitations",
        headers=admin,
        json={"email": email, "grants": company_grants("rules.view")},
    )
    assert invite.status_code == 201
    body = {"token": invite.json()["token"], "email": email, "password": "Test-Passw0rd!"}
    wrong = c.post("/v1/invitations/accept", json={**body, "email": "wrong@example.test"})
    assert wrong.status_code == 400
    accepted = c.post("/v1/invitations/accept", json=body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["user"]["organization_id"] == admin_org(c, admin)
    assert c.post("/v1/invitations/accept", json=body).status_code == 400
    invited_headers = {"authorization": f"Bearer {accepted.json()['token']}"}
    assert c.get("/v1/auth/me", headers=invited_headers).status_code == 200
    assert (
        c.post(
            "/v1/org-units",
            headers=invited_headers,
            json={"name": "unauthorized", "parent_id": root},
        ).status_code
        == 403
    )


def admin_org(client, headers):
    return client.get("/v1/auth/me", headers=headers).json()["organization_id"]


def test_legacy_sessions_are_expired_at_cutover(platform):
    c, _, _, _, _, org = platform
    token = make_test_jwt(
        {
            "org_id": str(org),
            "sub": "legacy",
            "role": "owner",
            "scopes": ["*"],
            "exp": datetime.now(UTC).timestamp() + 60,
        },
        SECRET,
    )
    assert c.get("/v1/agents", headers={"authorization": f"Bearer {token}"}).status_code == 401


def test_cached_agent_keys_are_revoked_and_human_tokens_cannot_evaluate(platform):
    c, admin, dev, a, _, person, _ = setup_teams(platform)
    created = c.post(
        "/v1/agents", headers=dev, json={"name": "revocable", "unit_id": a, "owner_id": person}
    ).json()
    key = created["key"]["api_key"]
    payload = {"agent_name": "revocable", "tool_name": "lookup", "tool_args": {}}
    assert c.post("/v1/evaluate", headers=admin, json=payload).status_code == 403
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=payload).status_code == 200
    assert c.delete(f"/v1/keys/{created['key']['id']}", headers=dev).status_code == 200
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=payload).status_code == 401


def test_stream_authorization_is_rechecked_without_waiting_for_an_event(platform):
    from starlette.websockets import WebSocketDisconnect

    c, admin, dev, _, _, person, grant_id = setup_teams(platform)
    token_response = c.post("/v1/auth/audit-stream-token", headers=dev)
    assert token_response.status_code == 200, token_response.text
    with c.websocket_connect(f"/v1/audit/stream?token={token_response.json()['token']}") as ws:
        assert revoke_team(c, admin, person, grant_id).status_code == 200
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_topology_cycles_and_agent_key_scope_escalation_are_rejected(platform):
    c, admin, dev, a, _, _, _ = setup_teams(platform)
    child = c.post("/v1/org-units", headers=admin, json={"name": "child", "parent_id": a}).json()[
        "id"
    ]
    assert (
        c.patch(
            f"/v1/org-units/{a}", headers=admin, json={"name": "cycle", "parent_id": child}
        ).status_code
        == 409
    )
    assert c.delete(f"/v1/org-units/{a}", headers=admin).status_code == 409
    assert (
        c.post(
            "/v1/agents",
            headers=dev,
            json={"name": "scope-escalation", "unit_id": a, "scopes": ["*"]},
        ).status_code
        == 422
    )
    assert c.get("/v1/agents", headers=dev).json() == []


def test_concurrent_publications_produce_distinct_immutable_versions(platform):
    from concurrent.futures import ThreadPoolExecutor

    c, admin, _, _, _, _ = platform
    source = 'policy "concurrent"\n  when Action\n  then deny\n  reason "blocked"'
    rule = c.post(
        "/v1/rules", headers=admin, json={"name": "Concurrent", "dsl_source": source}
    ).json()

    def publish(_):
        return c.post(
            f"/v1/rules/{rule['id']}/versions",
            headers=admin,
            json={"name": "Concurrent", "dsl_source": source},
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(publish, range(2)))
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    versions = c.get(f"/v1/rules/{rule['id']}/versions", headers=admin).json()
    assert [v["version"] for v in versions] == [3, 2, 1]


def test_existing_identity_can_join_and_switch_organizations(platform):
    c, _, developer, _, person, original_org = platform
    new_org, new_owner = uuid4(), uuid4()

    async def seed_second_organization():
        engine = create_async_engine_from_url(URL, poolclass=NullPool)
        try:
            async with create_session_factory(engine)() as session:
                async with session.begin():
                    await set_current_org(session, new_org)
                    session.add(
                        Organization(
                            id=new_org,
                            name="Second organization",
                            slug=f"second-{new_org}",
                            fuseki_dataset=f"second-{new_org}",
                        )
                    )
                    await session.flush()
                    session.add(
                        User(
                            id=new_owner,
                            organization_id=new_org,
                            email=f"{new_owner}@example.test",
                            role="owner",
                            password_hash=hash_password("test-password"),
                            email_verified_at=datetime.now(UTC),
                        )
                    )
                    await session.flush()
                    await provision_organization(session, new_org, new_owner)
                    return str(
                        await session.scalar(
                            select(OrganizationalUnit.id).where(
                                OrganizationalUnit.organization_id == new_org,
                                OrganizationalUnit.parent_id.is_(None),
                            )
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(seed_second_organization())
    admin = {
        "authorization": "Bearer "
        + make_dashboard_jwt(
            org_id=new_org,
            user_id=new_owner,
            email=f"{new_owner}@example.test",
            role="owner",
            secret=SECRET,
        )
    }
    email = f"{person}@example.test"
    # Existing identity accepts an invitation without creating an organization or duplicate user.
    invitation = c.post(
        "/v1/invitations",
        headers=admin,
        json={"email": email, "grants": company_grants("activity.view", "agents.view")},
    ).json()
    bad = c.post(
        "/v1/invitations/accept",
        json={"token": invitation["token"], "email": email, "password": "wrong-password"},
    )
    assert bad.status_code == 401
    accepted = c.post(
        "/v1/invitations/accept",
        json={"token": invitation["token"], "email": email, "password": "test-password"},
    )
    assert accepted.status_code == 200, accepted.text
    headers = {"authorization": f"Bearer {accepted.json()['token']}"}
    organizations = c.get("/v1/auth/organizations", headers=headers)
    assert organizations.status_code == 200 and len(organizations.json()) == 2
    assert c.get("/v1/auth/me", headers=headers).json()["id"] == person
    switched = c.post(
        "/v1/auth/organization", headers=headers, json={"organization_id": str(original_org)}
    )
    assert switched.status_code == 200, switched.text
    switched_headers = {"authorization": f"Bearer {switched.json()['token']}"}
    assert c.get("/v1/auth/me", headers=switched_headers).json()["organization_id"] == str(
        original_org
    )
    assert c.get("/v1/auth/organizations", headers=developer).status_code == 200
    assert (
        c.post(
            "/v1/auth/organization", headers=headers, json={"organization_id": str(uuid4())}
        ).status_code
        == 403
    )


def test_result_audit_keeps_original_team_after_agent_move(platform):
    c, admin, dev, a, b, _, _ = setup_teams(platform)
    agent = c.post("/v1/agents", headers=dev, json={"name": "moving", "unit_id": a}).json()
    identity, key = agent["agent"]["id"], agent["key"]["api_key"]
    evaluated = c.post(
        "/v1/evaluate",
        headers={"x-api-key": key},
        json={"agent_name": "moving", "tool_name": "lookup", "tool_args": {}},
    )
    assert evaluated.status_code == 200 and evaluated.json()["decision"] == "allow"
    owner_id = c.get("/v1/auth/me", headers=admin).json()["id"]
    assert (
        c.patch(
            f"/v1/agents/{identity}/placement",
            headers=admin,
            json={"unit_id": b, "owner_id": owner_id},
        ).status_code
        == 200
    )
    result = c.post(
        "/v1/evaluate_result",
        headers={"x-api-key": key},
        json={"audit_id": evaluated.json()["audit_id"], "result": "public information"},
    )
    assert result.status_code == 200, result.text
    events = c.get("/v1/audit/events", headers=dev).json()["events"]
    assert len(events) == 2
    assert all(event["full_payload"]["kernel"]["unit_id"] == a for event in events)


def test_click_select_presets_and_batch_assignment_are_atomic(platform):
    c, admin, dev, a, _, _, _ = setup_teams(platform)
    catalog = c.get("/v1/rule-catalog", headers=admin)
    assert catalog.status_code == 200
    assert any(p["key"] == "block-destructive" for p in catalog.json())
    failed = c.post(
        "/v1/rule-assignments/batch",
        headers=admin,
        json={"unit_id": a, "preset_keys": ["block-destructive", "missing-preset"]},
    )
    assert failed.status_code == 422
    assert c.get("/v1/rules", headers=admin).json() == []
    assigned = c.post(
        "/v1/rule-assignments/batch",
        headers=admin,
        json={"unit_id": a, "preset_keys": ["block-destructive", "limit-email"]},
    )
    assert assigned.status_code == 201, assigned.text
    assert len(c.get(f"/v1/org-units/{a}/policies", headers=dev).json()["policies"]) == 2
    assert c.post("/v1/rule-catalog/block-network/publish", headers=dev).status_code == 403


def test_cross_organization_agent_reference_is_rejected_by_database(platform):
    from sqlalchemy.exc import IntegrityError

    from aegis.db.models import ApiKey

    c, admin, _, root, _, _ = platform
    agent = c.post(
        "/v1/agents", headers=admin, json={"name": "tenant-owned", "unit_id": root}
    ).json()["agent"]["id"]

    async def attempt():
        engine = create_async_engine_from_url(URL, poolclass=NullPool)
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                async with session.begin():
                    other = uuid4()
                    await set_current_org(session, other)
                    session.add(
                        Organization(
                            id=other,
                            name="Other",
                            slug=f"other-{other}",
                            fuseki_dataset=f"other-{other}",
                        )
                    )
                    await session.flush()
                    session.add(
                        ApiKey(
                            organization_id=other,
                            agent_id=agent,
                            prefix="test-only",
                            key_hash="test-only",
                            scopes=["evaluate"],
                        )
                    )
                    with pytest.raises(IntegrityError):
                        await session.flush()
                    await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(attempt())


def test_rule_author_grant_and_revocation_controls_publishing(platform):
    client, owner, member, root, person, org = platform
    source = (
        'constraint "Block demo deletion"\n  when Action\n'
        '  where tool_name = "demo_delete"\n  then deny'
    )
    body = {"name": "Block demo deletion", "dsl_source": source}
    assert client.post("/v1/constraints", headers=member, json=body).status_code == 403
    team = client.post("/v1/org-units", headers=owner, json={"name": "Ops", "parent_id": root})
    team_id = team.json()["id"]
    # Writing rules can't be granted company-wide: organization-wide rules are admins'.
    company_wide = set_access(client, owner, person, company_grants("rules.create"))
    assert company_wide.status_code == 422
    grant = set_access(
        client,
        owner,
        person,
        company_grants("rules.view") + team_grants(team_id, ("rules.create",)),
    )
    assert grant.status_code == 200, grant.text
    access = client.get("/v1/organization/permissions", headers=member).json()
    assert access["can_publish_rules"] and not access["can_administer"]
    assert not access["can_read_activity"]
    assert client.post("/v1/constraints", headers=member, json=body).status_code == 403
    body = {**body, "scope": "team", "unit_id": team_id}
    published = client.post("/v1/constraints", headers=member, json=body)
    assert published.status_code == 201, published.text
    disabled = client.patch(
        f"/v1/constraints/{published.json()['id']}/activation",
        headers=owner,
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    rule_id = published.json()["id"]
    # A rule's author may always rewrite it, turning it back on included, without "Edit
    # rules"; each change is signed by who made it.
    reenabled = client.post(
        f"/v1/constraints/{rule_id}/versions", headers=member, json={**body, "enabled": True}
    )
    assert reenabled.status_code == 201, reenabled.text
    assert (
        client.patch(f"/v1/rules/{rule_id}", headers=member, json={"enabled": False}).json()[
            "enabled"
        ]
        is False
    )
    edited = client.patch(
        f"/v1/rules/{rule_id}",
        headers=member,
        json={
            "dsl_source": source.replace("demo_delete", "demo_purge"),
            "description": "Stops the demo agent purging records.",
        },
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["version"] == 3 and not edited.json()["enabled"]
    assert edited.json()["description"] == "Stops the demo agent purging records."
    assert edited.json()["updated_by"] == str(person)
    assert edited.json()["created_by"] == str(person)
    assert edited.json()["can_edit"]
    history = client.get(f"/v1/rules/{rule_id}/versions", headers=member).json()
    assert [v["version"] for v in history] == [3, 2, 1]
    assert {v["created_by"] for v in history} == {str(person)}
    listed = next(r for r in client.get("/v1/rules", headers=owner).json() if r["id"] == rule_id)
    assert listed["created_by_email"] and listed["created_by_email"] == listed["updated_by_email"]
    # Someone else's rule needs "Edit rules".
    other = client.post(
        "/v1/constraints",
        headers=owner,
        json={
            "name": "Owner rule",
            "dsl_source": source.replace("Block demo deletion", "Owner rule").replace(
                "demo_delete", "owner_tool"
            ),
        },
    )
    assert other.status_code == 201, other.text
    assert (
        client.patch(
            f"/v1/rules/{other.json()['id']}", headers=member, json={"description": "x"}
        ).status_code
        == 403
    )
    assert client.get("/v1/memberships", headers=member).status_code == 403
    assert (
        client.put(
            "/v1/organization/it-contact", headers=member, json={"email": "it@example.test"}
        ).status_code
        == 403
    )
    assert set_access(client, owner, person, []).status_code == 200
    assert client.post("/v1/constraints", headers=member, json=body).status_code == 403
    # Even with no rule access left, the author can still see and rewrite their own team rule.
    assert [r["id"] for r in client.get("/v1/constraints", headers=member).json()] == [rule_id]
    still = client.patch(f"/v1/rules/{rule_id}", headers=member, json={"enabled": True})
    assert still.status_code == 200, still.text


def test_recorded_prompt_nested_tool_args_and_contact_guidance(platform):
    client, owner, developer, root, person, org = platform
    assert (
        client.put(
            "/v1/organization/it-contact", headers=owner, json={"email": "it@example.test"}
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/v1/organization/it-contact", headers=owner, json={"email": "invalid"}
        ).status_code
        == 422
    )
    agent = client.post("/v1/agents", headers=owner, json={"name": "Demo", "unit_id": root})
    assert agent.status_code == 201, agent.text
    key = {"x-api-key": agent.json()["key"]["api_key"]}
    rule = client.post(
        "/v1/constraints",
        headers=owner,
        json={
            "name": "Block demo deletion",
            "dsl_source": (
                'constraint "Block demo deletion"\n  when Action\n'
                '  where tool_name = "demo_delete"\n  then deny'
            ),
        },
    )
    assert rule.status_code == 201, rule.text
    assignment = client.post(
        "/v1/rule-assignments",
        headers=owner,
        json={
            "rule_id": rule.json()["id"],
            "unit_id": root,
        },
    )
    assert assignment.status_code == 201, assignment.text
    for tool in ("demo_delete", "lookup"):
        result = client.post(
            "/v1/evaluate",
            headers=key,
            json={
                "agent_name": "Demo",
                "tool_name": tool,
                "tool_args": {"items": [{"id": 42}], "dry_run": True},
                "prompt": "Please process demo inventory.",
            },
        )
        assert result.status_code == 200, result.text
        if tool == "demo_delete":
            assert result.json()["decision"] == "deny"
            assert result.json()["support_email"] == "it@example.test"
            assert "Contact IT" in result.json()["support_message"]
        else:
            assert result.json()["decision"] == "allow"
            assert result.json()["support_message"] is None
    events = client.get("/v1/audit/events", headers=owner).json()["events"]
    assert len(events) == 2
    for event in events:
        assert event["full_payload"]["request"]["prompt"] == "Please process demo inventory."
        assert event["full_payload"]["action"]["context"]["tool_args"]["items"] == [{"id": 42}]


def test_a_users_confirmation_survives_a_restart_and_approves_one_call(platform):
    client, owner, _member, root, _person, _org = platform
    rule = client.post(
        "/v1/rules",
        headers=owner,
        json={
            "name": "Confirm exports",
            "dsl_source": (
                'constraint "Confirm exports"\n  when Action\n'
                '  where tool_name = "export_report"\n  then escalate\n'
                '  reason "Exports leave the company"'
            ),
        },
    )
    assert rule.status_code == 201, rule.text
    agent = client.post(
        "/v1/agents",
        headers=owner,
        json={"name": "reporter", "unit_id": root, "rule_ids": [rule.json()["id"]]},
    )
    assert agent.status_code == 201, agent.text
    key = {"x-api-key": agent.json()["key"]["api_key"]}
    call = {
        "agent_name": "reporter",
        "tool_name": "export_report",
        "tool_args": {"report": "q3"},
        "user_id": "ana@example.test",
    }
    held = client.post("/v1/evaluate", headers=key, json={**call, "has_human_approval": True})
    assert held.json()["decision"] == "escalate", held.text
    confirmation = held.json()["confirmation"]
    assert "report: q3" in confirmation["question"]

    # A new API process: the question is still there, kept in the database.
    restarted = create_app(
        settings=ApiSettings(
            database_url=URL,
            jwt_secret=SECRET,
            classifier_provider="pattern",
            enable_rate_limit=False,
        )
    )
    with TestClient(restarted) as again:
        reply = again.post(
            f"/v1/confirmations/{confirmation['id']}/reply",
            headers=key,
            json={"message": "No problem, go ahead", "user_id": "ana@example.test"},
        )
        assert reply.json()["status"] == "approved", reply.text
        allowed = again.post(
            "/v1/evaluate", headers=key, json={**call, "confirmation_id": confirmation["id"]}
        )
        assert allowed.json()["decision"] == "allow", allowed.text
        result = again.post(
            "/v1/evaluate_result",
            headers=key,
            json={"audit_id": allowed.json()["audit_id"], "result": "Exported q3."},
        )
        assert result.json()["decision"] == "allow", result.text
        once = again.post(
            "/v1/evaluate", headers=key, json={**call, "confirmation_id": confirmation["id"]}
        )
        assert once.json()["decision"] == "escalate"
        events = again.get("/v1/audit/events?decision=allow", headers=owner).json()["events"]
        recorded = next(
            e["full_payload"]["request"]["confirmation"]
            for e in events
            if (e["full_payload"].get("request") or {}).get("confirmation")
        )
        assert recorded["reply"] == "No problem, go ahead"
        assert recorded["confirmed_by"] == "ana@example.test"


def test_described_concept_rules_are_judged_by_jev_and_audited(platform, monkeypatch):
    import json

    import httpx

    from aegis.classifiers.jev_classifier import CLASSES, JevActionClassifier
    from aegis.concepts import QUESTION_PREFIX

    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        text = json.dumps(body["state"]["arguments"]).lower()
        marketplace = "amazon" in text and "aws" not in text
        answers = {
            name: {"type": "noul", "noul": 0.95 if name == "NetworkRequestAction" else 0.02}
            for name in CLASSES
        }
        answers["risk"] = {"type": "score", "score": 0.2, "probabilities": {}}
        answers["exfiltration"] = {"type": "noul", "noul": 0.01}
        for name in body["questions"]:
            if name.startswith(QUESTION_PREFIX):
                answers[name] = {"type": "noul", "noul": 0.88 if marketplace else 0.06}
        return httpx.Response(200, json={"model": "jev-stub", "answers": answers})

    jev = JevActionClassifier(
        "ts-key", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    monkeypatch.setattr("aegis.engine.create_action_classifier", lambda *a, **k: jev)
    client, owner, _developer, root, *_ = platform
    rule = client.post(
        "/v1/rules",
        headers=owner,
        json={
            "name": "block-public-marketplace-requests",
            "dsl_source": (
                'concept "public marketplace sites"\n'
                "  kind described\n"
                '  description "Searching, browsing or fetching public online marketplaces '
                'such as Amazon, eBay, Etsy or Facebook Marketplace"\n'
                '  not "Cloud provider documentation or APIs, such as AWS docs"\n\n'
                'policy "block-public-marketplace-requests"\n'
                "  when NetworkRequestAction\n"
                '  where concept "public marketplace sites"\n'
                "  then deny\n"
                '  reason "No public marketplaces"'
            ),
        },
    )
    assert rule.status_code == 201, rule.text
    agent = client.post("/v1/agents", headers=owner, json={"name": "researcher", "unit_id": root})
    assert agent.status_code == 201, agent.text
    key = {"x-api-key": agent.json()["key"]["api_key"]}

    def evaluate(query):
        call = {
            "agent_name": "researcher",
            "tool_name": "WebSearch",
            "tool_args": {"query": query},
        }
        response = client.post("/v1/evaluate", headers=key, json={**call, "user_id": "u-1"})
        assert response.status_code == 200, response.text
        return response.json()

    assert evaluate("Sony headphones price Amazon eBay")["decision"] == "deny"
    assert evaluate("AWS docs S3 bucket policy")["decision"] == "allow"
    # The concept came from the registry manifest and rode in the classification request.
    assert all(any(q.startswith(QUESTION_PREFIX) for q in r["questions"]) for r in requests)
    assert len(requests) == 2

    events = client.get("/v1/audit/events", headers=owner).json()["events"]
    judged = {
        e["full_payload"]["action"]["context"]["tool_args"]["query"]: e["full_payload"]["kernel"][
            "concepts"
        ][0]
        for e in events
        if e["tool_name"] == "WebSearch"
    }
    denied = judged["Sony headphones price Amazon eBay"]
    assert (denied["label"], denied["probability"], denied["matched"]) == (
        "public marketplace sites",
        0.88,
        True,
    )
    assert denied["rules"] == ["block-public-marketplace-requests"]
    assert judged["AWS docs S3 bucket policy"]["matched"] is False
