"""Create fictional local personas and recorded actions for the UX walkthrough.

Uses only loopback services and the local pattern classifier. Credentials are kept
in .local/ux-demo/access.json with owner-only filesystem permissions.
"""

import asyncio
import json
import re
import secrets
import time
from pathlib import Path

import httpx
from sqlalchemy import select

from aegis.db.models import Organization
from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.kernel.permissions import LEGACY_ROLE_GRANTS
from scripts.local_deploy import settings, write_private

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / ".local" / "ux-demo"


async def complete_local_setup(org_id, env):
    from uuid import UUID

    engine = create_async_engine_from_url(env["AEGIS_LOCAL_ADMIN_URL"])
    try:
        async with create_session_factory(engine)() as session:
            async with session.begin():
                await set_current_org(session, UUID(org_id))
                org = await session.scalar(
                    select(Organization).where(Organization.id == UUID(org_id))
                )
                if not org or not org.name.startswith("Aegis UX Demo"):
                    raise RuntimeError("Refusing to change a non-demo organization")
                org.settings = {**org.settings, "onboarding_complete": True}
    finally:
        await engine.dispose()


def main():
    env = settings()
    DEST.mkdir(parents=True, exist_ok=True)
    if (DEST / "access.json").exists():
        print("Demo already seeded; identities are in .local/ux-demo/access.json")
        return
    api = httpx.Client(base_url="http://127.0.0.1:8080", timeout=60)

    def call(method, path, body=None, token=None, expected=200):
        response = api.request(
            method,
            "/v1/" + path,
            json=body,
            headers={"authorization": f"Bearer {token}"} if token else {},
        )
        if response.status_code != expected:
            raise RuntimeError(f"{path}: {response.status_code}: {response.text}")
        return response.json()

    tag = str(int(time.time()))
    password = secrets.token_urlsafe(24)
    owner_email = f"alex.owner.{tag}@example.test"
    signup = call(
        "POST",
        "auth/signup/start",
        {
            "email": owner_email,
            "password": password,
            "organization_name": "Aegis UX Demo · Northstar",
        },
        expected=201,
    )
    log = (ROOT / ".local/deploy/api.log").read_text()
    code = re.findall(re.escape(owner_email) + r": (\d{6})", log)[-1]
    owner = call("POST", "auth/signup/verify", {"email": owner_email, "code": code})
    token = owner["token"]
    asyncio.run(complete_local_setup(signup["organization_id"], env))
    root = next(u["id"] for u in call("GET", "org-units", token=token) if not u["parent_id"])
    finance = call("POST", "org-units", {"name": "Finance", "parent_id": root}, token, 201)["id"]
    research = call("POST", "org-units", {"name": "Research", "parent_id": root}, token, 201)["id"]
    people = [
        {
            "name": "Alex Morgan",
            "role": "owner",
            "email": owner_email,
            "password": password,
            "user_id": owner["user"]["id"],
        }
    ]
    for name, handle, role, unit in [
        ("Sam Patel", "sam.it", "it_admin", root),
        ("Jordan Lee", "jordan.author", "rule_author", finance),
        ("Maya Chen", "maya.developer", "agent_developer", finance),
        ("Noah Rivera", "noah.operator", "agent_operator", finance),
        ("Priya Shah", "priya.auditor", "auditor", root),
        ("Taylor Kim", "taylor.viewer", "viewer", research),
    ]:
        email = f"{handle}.{tag}@example.test"
        # Demo personas are only labels: each person gets the explicit grants behind them.
        grants = [
            {
                "permission": permission,
                "scope": "company" if company or unit == root else "team",
                "unit_id": None if company or unit == root else unit,
            }
            for permission, company in LEGACY_ROLE_GRANTS[role]
        ]
        invitation = call("POST", "invitations", {"email": email, "grants": grants}, token, 201)
        accepted = call(
            "POST",
            "invitations/accept",
            {
                "token": invitation["token"],
                "email": email,
                "password": password,
            },
        )
        people.append(
            {
                "name": name,
                "email": email,
                "role": role,
                "password": password,
                "user_id": accepted["user"]["id"],
            }
        )
    call("PUT", "organization/it-contact", {"email": "it@northstar.example"}, token)
    # This isolated demo uses explicit rules. Remediate imported legacy copies
    # before enabling the registry; existing organizations are never touched.
    for rule in call("GET", "constraints", token=token):
        if rule["name"].startswith("Platform:"):
            call("PATCH", f"constraints/{rule['id']}/activation", {"enabled": False}, token)
    specs = [
        ("Prevent inventory deletion", "delete_inventory", "deny", finance),
        ("Review external transfers", "transfer_funds", "escalate", finance),
        ("Protect research data", "delete_research", "deny", research),
    ]
    for name, tool, outcome, unit in specs:
        source = (
            f'constraint "{name}"\n  when Action\n  where tool_name = "{tool}"\n  then {outcome}'
        )
        rule = call("POST", "constraints", {"name": name, "dsl_source": source}, token, 201)
        call("POST", "rule-assignments", {"rule_id": rule["id"], "unit_id": unit}, token, 201)
    preflight = call("GET", "constraint-registry/preflight", token=token)
    if not preflight["ok"]:
        raise RuntimeError("Demo rules did not pass enforcement preflight")
    call("POST", "constraint-registry/activate", token=token)
    developer = next(p for p in people if p["role"] == "agent_developer")
    agents = []
    for name, unit, owner_id in [
        ("Finance Assistant", finance, developer["user_id"]),
        ("Research Assistant", research, owner["user"]["id"]),
    ]:
        created = call(
            "POST",
            "agents",
            {
                "name": name,
                "description": "Fictional local walkthrough agent",
                "framework": "custom",
                "unit_id": unit,
                "owner_id": owner_id,
            },
            token,
            201,
        )
        agents.append(created)
    for tool, prompt, args in [
        (
            "lookup_inventory",
            "Show the current inventory for our demo workspace.",
            {"warehouse": "demo", "filters": {"status": ["available", "reserved"]}},
        ),
        (
            "delete_inventory",
            "Delete the obsolete demo inventory records.",
            {"items": [{"id": "DEMO-042"}], "dry_run": True},
        ),
        (
            "transfer_funds",
            "Transfer the demo balance to an external account.",
            {"amount": 2500, "currency": "USD", "destination": "demo-external"},
        ),
    ]:
        result = api.post(
            "/v1/evaluate",
            headers={"x-api-key": agents[0]["key"]["api_key"]},
            json={
                "agent_name": "Finance Assistant",
                "tool_name": tool,
                "tool_args": args,
                "prompt": prompt,
            },
        )
        result.raise_for_status()
        expected = {
            "lookup_inventory": "allow",
            "delete_inventory": "deny",
            "transfer_funds": "escalate",
        }[tool]
        assert result.json()["decision"] == expected, result.text
    result = api.post(
        "/v1/evaluate",
        headers={"x-api-key": agents[1]["key"]["api_key"]},
        json={
            "agent_name": "Research Assistant",
            "tool_name": "lookup_research",
            "tool_args": {"dataset": "public-demo"},
            "prompt": "Find public research summaries.",
        },
    )
    result.raise_for_status()
    for p in people:
        login = call("POST", "auth/login", {"email": p["email"], "password": p["password"]})
        access = call("GET", "organization/permissions", token=login["token"])
        assert access["can_publish_rules"] == (p["role"] in {"owner", "it_admin", "rule_author"})
        if p["role"] not in {"owner", "it_admin", "rule_author"}:
            denied = api.post(
                "/v1/constraints",
                headers={"authorization": f"Bearer {login['token']}"},
                json={"name": "Unauthorized rule", "dsl_source": specs[0][0]},
            )
            assert denied.status_code == 403
        if p["role"] in {"viewer", "rule_author"}:
            restricted = api.get(
                "/v1/audit/events", headers={"authorization": f"Bearer {login['token']}"}
            )
            assert restricted.status_code == 403 or not restricted.json().get("events")
        p["permissions"] = access
    records = call("GET", "audit/events", token=token)["events"]
    write_private(
        DEST / "access.json",
        json.dumps(
            {
                "organization_id": signup["organization_id"],
                "people": people,
                "events": [{"id": e["id"], "decision": e["decision"]} for e in records],
            },
            indent=2,
        ),
    )
    write_private(
        DEST / "results.json",
        json.dumps(
            {
                "personas": [{k: v for k, v in p.items() if k != "password"} for p in people],
                "recorded_outcomes": [e["decision"] for e in records],
            },
            indent=2,
        ),
    )
    print("Seeded seven fictional identities, two teams, two agents, and four recorded actions.")


if __name__ == "__main__":
    main()
