"""Exercise governance against the actual running API and dashboard proxy."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from uuid import uuid4

import httpx
import nats
from redis import Redis

from scripts.local_deploy import STATE

DEVELOPER = (
    "agents.view",
    "agents.create",
    "agents.manage",
    "activity.view",
    "sessions.view",
    "rules.view",
    "rules.assign",
)


def team(unit_id):
    return [{"permission": p, "scope": "team", "unit_id": unit_id} for p in DEVELOPER]


def main():
    credentials = json.loads((STATE / "access.json").read_text())
    with httpx.Client(base_url="http://localhost:3000", timeout=30) as dashboard:
        response = dashboard.post(
            "/api/aegis/auth/login",
            headers={"origin": "http://localhost:3000"},
            json={"email": credentials["email"], "password": credentials["password"]},
        )
        assert response.status_code == 200, response.text
        assert dashboard.cookies, "The dashboard did not establish a session"
        for path in ("/settings", "/agents", "/agents/new", "/rules"):
            assert dashboard.get(path).status_code == 200, path
        assert dashboard.get("/api/aegis/auth/me").status_code == 200
    with httpx.Client(base_url="http://127.0.0.1:8080", timeout=30) as api:

        def call(method, path, headers=None, body=None, status=200):
            response = api.request(method, path, headers=headers, json=body)
            assert response.status_code == status, (path, response.status_code, response.text)
            return response.json()

        session = call(
            "POST",
            "/v1/auth/login",
            body={"email": credentials["email"], "password": credentials["password"]},
        )
        owner = {"authorization": f"Bearer {session['token']}"}
        root = next(u["id"] for u in call("GET", "/v1/org-units", owner) if not u["parent_id"])
        tag = uuid4().hex[:10]
        a = call(
            "POST", "/v1/org-units", owner, {"name": f"Verify A {tag}", "parent_id": root}, 201
        )["id"]
        b = call(
            "POST", "/v1/org-units", owner, {"name": f"Verify B {tag}", "parent_id": root}, 201
        )["id"]
        email, password = f"developer-{tag}@example.test", f"Dev-{secrets.token_urlsafe(12)}9!"
        invitation = call(
            "POST",
            "/v1/invitations",
            owner,
            {"email": email, "grants": team(a)},
            201,
        )
        dev_session = call(
            "POST",
            "/v1/invitations/accept",
            body={"token": invitation["token"], "email": email, "password": password},
        )
        dev = {"authorization": f"Bearer {dev_session['token']}"}
        person = call("GET", "/v1/auth/me", dev)["id"]
        call(
            "POST",
            "/v1/invitations/accept",
            body={"token": invitation["token"], "email": email, "password": password},
            status=400,
        )
        call(
            "POST",
            "/v1/rule-assignments/batch",
            owner,
            {"unit_id": a, "preset_keys": ["block-destructive", "limit-email"]},
            201,
        )
        agent = call(
            "POST",
            "/v1/agents",
            dev,
            {"name": f"Verify A {tag}", "unit_id": a, "owner_id": person},
            201,
        )
        other = call("POST", "/v1/agents", owner, {"name": f"Verify B {tag}", "unit_id": b}, 201)
        identity = agent["agent"]["id"]
        policies = call("GET", f"/v1/agents/{identity}/policies", dev)["policies"]
        assert len(policies) == 2 and all(p["mandatory"] and p["inherited"] for p in policies)
        call("GET", f"/v1/agents/{other['agent']['id']}", dev, status=403)
        assert all(r["unit_id"] == a for r in call("GET", "/v1/agents", dev))
        admin = [{"permission": "admin", "scope": "company", "unit_id": None}]
        call("PUT", f"/v1/people/{person}/access", dev, {"grants": admin}, 403)
        call("PUT", f"/v1/people/{person}/access", owner, {"grants": team(a) + team(b)})
        call("GET", f"/v1/agents/{other['agent']['id']}", dev)
        call("PUT", f"/v1/people/{person}/access", owner, {"grants": team(a)})
        call("GET", f"/v1/agents/{other['agent']['id']}", dev, status=403)
        key = {"x-api-key": agent["key"]["api_key"]}
        evaluated = call(
            "POST",
            "/v1/evaluate",
            key,
            {
                "agent_name": "spoofed",
                "tool_name": "delete_file",
                "tool_args": {"path": "test.txt"},
            },
        )
        assert evaluated["decision"] == "deny", evaluated
        allowed = call(
            "POST",
            "/v1/evaluate",
            key,
            {"agent_name": "spoofed", "tool_name": "lookup", "tool_args": {}},
        )
        assert allowed["decision"] == "allow", allowed
        call(
            "POST",
            "/v1/evaluate_result",
            key,
            {"audit_id": allowed["audit_id"], "result": "public information"},
        )
        call(
            "POST",
            "/v1/evaluate_result",
            {"x-api-key": other["key"]["api_key"]},
            {"audit_id": allowed["audit_id"], "result": "public information"},
            404,
        )
        events = call("GET", "/v1/audit/events", dev)["events"]
        assert events and all(e["full_payload"]["kernel"]["unit_id"] == a for e in events)
        # Fuseki persists the audit too; exercise the IT-only SPARQL interface.
        call("POST", "/v1/audit/sparql", owner, {"query": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"})
        call(
            "POST", "/v1/audit/sparql", dev, {"query": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"}, 403
        )
        call("PATCH", f"/v1/agents/{identity}", owner, {"status": "disabled"})
        call("PATCH", f"/v1/agents/{other['agent']['id']}", owner, {"status": "disabled"})
        membership = next(
            m for m in call("GET", "/v1/memberships", owner) if m["user_id"] == person
        )
        call("PATCH", f"/v1/memberships/{membership['id']}", owner, {"active": False})
        call("GET", "/v1/agents", dev, status=403)
        print(
            "Live checks passed: dashboard session, teams, invitations, grants/revocation, "
            "inherited rules, SDK payloads, result binding, scoped audits, and Fuseki."
        )
    Redis.from_url(os.environ["VALKEY_URL"]).ping()
    print("Valkey checks passed.")
    asyncio.run(check_nats())


async def check_nats():
    connection = await nats.connect(os.environ["NATS_URL"])
    try:
        stream = await connection.jetstream().stream_info("AEGIS_AUDIT")
        assert stream.state.messages > 0, "No persisted audit messages in NATS"
        print("NATS checks passed: audit messages persisted in JetStream.")
    finally:
        await connection.close()


if __name__ == "__main__":
    main()
