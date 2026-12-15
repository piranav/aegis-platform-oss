"""Database-backed agent inventory: manifests, observed usage, catalog, scoping, and RLS.

Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.pool import NullPool

from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.inventory.models import AgentDependency, InventoryComponent
from tests.test_kernel_integration import URL, platform, setup_teams  # noqa: F401
from tests.test_telemetry_integration import create_agent, ingest

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=10)

SUPPORT_MANIFEST = {
    "framework": "openai-agents",
    "components": [
        {"kind": "model", "name": "gpt-4.1-mini", "provider": "openai"},
        {"kind": "tool", "name": "lookup_order"},
        {
            "kind": "mcp_server",
            "name": "warehouse",
            "transport": "stdio",
            "locator": "/usr/bin/python3 warehouse_mcp.py --api-key s3cret",
            "children": [
                {"kind": "tool", "name": "check_stock", "fingerprint": "a"},
                {"kind": "tool", "name": "reserve_stock", "fingerprint": "a"},
            ],
        },
        {
            "kind": "connector",
            "name": "deepwiki",
            "transport": "hosted",
            "locator": "https://mcp.deepwiki.com/mcp?token=abc",
        },
        {"kind": "skill", "name": "refund-policy", "description": "How refunds work"},
    ],
}


def put_manifest(c, key, manifest):
    response = c.put("/v1/inventory/manifest", headers=key, json=manifest)
    assert response.status_code == 200, response.text
    return response.json()


def flatten(nodes):
    for node in nodes:
        yield node
        yield from flatten(node["children"])


def by_path(inventory):
    return {node["path"]: node for node in flatten(inventory["dependencies"])}


def test_inventory_end_to_end(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    agent_id, key = create_agent(c, admin, "support-agent", a)

    first = put_manifest(c, key, SUPPORT_MANIFEST)
    assert first == {"declared": 7, "changed": 0, "undeclared": 0}

    # Observed through the paths agents already use: governed tool calls...
    for tool_name in ("lookup_order", "mcp__github__get_issue"):
        decision = c.post(
            "/v1/evaluate",
            headers=key,
            json={"agent_name": "support-agent", "tool_name": tool_name, "tool_args": {}},
        )
        assert decision.status_code == 200, decision.text
    # ...model calls in session telemetry...
    ingest(
        c,
        key,
        [
            {
                "type": "llm.call",
                "session_id": "run-1",
                "call_id": "resp-1",
                "model": "gpt-4.1-mini",
                "occurred_at": T0.isoformat(),
            }
        ],
    )
    # ...and explicit usage for what Aegis cannot see (hosted and MCP calls).
    usage = c.post(
        "/v1/inventory/usage",
        headers=key,
        json={
            "usages": [
                {
                    "component": [
                        {"kind": "mcp_server", "name": "warehouse"},
                        {"kind": "tool", "name": "check_stock"},
                    ],
                    "count": 2,
                    "occurred_at": T0.isoformat(),
                },
                {
                    "component": [{"kind": "tool", "name": "x" * 500}],
                    "occurred_at": T0.isoformat(),
                },
            ]
        },
    )
    assert usage.status_code == 202, usage.text
    assert usage.json()["accepted"] == 1 and len(usage.json()["rejected"]) == 1

    inventory = c.get(f"/v1/agents/{agent_id}/inventory", headers=admin).json()
    nodes = by_path(inventory)
    assert nodes["warehouse"]["details"] == {"transport": "stdio", "locator": "python3"}
    assert nodes["deepwiki"]["details"]["locator"] == "https://mcp.deepwiki.com/mcp"
    assert (nodes["warehouse"]["status"], nodes["warehouse"]["use_count"]) == ("in_use", 2)
    assert nodes["warehouse / reserve_stock"]["status"] == "unused"
    assert nodes["lookup_order"]["status"] == "in_use"
    assert nodes["gpt-4.1-mini"]["use_count"] == 1
    assert nodes["github"]["status"] == "undeclared"  # a shadow MCP dependency
    assert [child["name"] for child in nodes["warehouse"]["children"]] == [
        "check_stock",
        "reserve_stock",
    ]
    assert inventory["summary"]["by_kind"]["mcp_server"] == 2

    # A new snapshot replaces the old one and flags changed configuration.
    changed = {
        **SUPPORT_MANIFEST,
        "components": [
            node
            if node["name"] != "warehouse"
            else {
                **node,
                "children": [{"kind": "tool", "name": "check_stock", "fingerprint": "b"}],
            }
            for node in SUPPORT_MANIFEST["components"]
            if node["name"] != "refund-policy"
        ],
    }
    second = put_manifest(c, key, changed)
    assert (second["changed"], second["undeclared"]) == (2, 2)
    nodes = by_path(c.get(f"/v1/agents/{agent_id}/inventory", headers=admin).json())
    assert "refund-policy" not in nodes and "warehouse / reserve_stock" not in nodes
    assert nodes["warehouse"]["config_changed_at"] is not None
    all_nodes = by_path(
        c.get(f"/v1/agents/{agent_id}/inventory?include_removed=true", headers=admin).json()
    )
    assert all_nodes["refund-policy"]["status"] == "removed"
    # Removed declarations drop out of the org catalog, used or declared ones stay.
    skills = c.get("/v1/inventory/components?kind=skill", headers=admin).json()["components"]
    assert skills == []
    servers = c.get("/v1/inventory/components?kind=mcp_server", headers=admin).json()
    assert sorted(e["name"] for e in servers["components"]) == ["github", "warehouse"]


def test_catalog_aggregates_across_agents_and_pages(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    _, first = create_agent(c, admin, "agent-one", a)
    _, second = create_agent(c, admin, "agent-two", a)
    put_manifest(c, first, SUPPORT_MANIFEST)
    put_manifest(c, second, {"components": [SUPPORT_MANIFEST["components"][2]]})

    servers = c.get("/v1/inventory/components?kind=mcp_server", headers=admin).json()
    (warehouse,) = servers["components"]
    assert (warehouse["agent_count"], warehouse["declaring_agents"]) == (2, 2)

    detail = c.get(f"/v1/inventory/components/{warehouse['id']}", headers=admin).json()
    assert sorted(agent["agent_name"] for agent in detail["agents"]) == ["agent-one", "agent-two"]
    assert [child["name"] for child in detail["children"]] == ["check_stock", "reserve_stock"]

    seen, cursor = [], None
    while True:
        query = "/v1/inventory/components?roots_only=true&limit=2"
        page = c.get(query + (f"&cursor={cursor}" if cursor else ""), headers=admin).json()
        seen += [(entry["kind"], entry["name"]) for entry in page["components"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == sorted(seen) and len(seen) == 5
    assert c.get("/v1/inventory/components?q=STOCK", headers=admin).json()["components"]
    assert c.get("/v1/inventory/components?cursor=bogus", headers=admin).status_code == 400


def test_inventory_is_unit_scoped_and_reported_with_agent_keys(platform):  # noqa: F811
    c, admin, dev, a, b, *_ = setup_teams(platform)
    _, team_a = create_agent(c, admin, "team-a-agent", a)
    hidden_id, team_b = create_agent(c, admin, "team-b-agent", b)
    put_manifest(c, team_a, {"components": [{"kind": "tool", "name": "a_only"}]})
    put_manifest(c, team_b, {"components": [{"kind": "tool", "name": "b_only"}]})

    names = [
        e["name"] for e in c.get("/v1/inventory/components", headers=dev).json()["components"]
    ]
    assert names == ["a_only"]
    assert c.get(f"/v1/agents/{hidden_id}/inventory", headers=dev).status_code in (403, 404)
    assert c.put("/v1/inventory/manifest", headers=admin, json={}).status_code == 403
    invalid = {
        "components": [{"kind": "tool", "name": "t", "children": [{"kind": "tool", "name": "u"}]}]
    }
    assert c.put("/v1/inventory/manifest", headers=team_a, json=invalid).status_code == 422


def test_rls_hides_inventory_from_other_tenants(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    org_id = platform[5]
    _, key = create_agent(c, admin, "isolated-agent", a)
    put_manifest(c, key, SUPPORT_MANIFEST)

    async def counts(tenant):
        engine = create_async_engine_from_url(URL, poolclass=NullPool)
        try:
            async with create_session_factory(engine)() as session:
                async with session.begin():
                    await set_current_org(session, tenant)
                    return (
                        await session.scalar(select(func.count()).select_from(InventoryComponent)),
                        await session.scalar(select(func.count()).select_from(AgentDependency)),
                    )
        finally:
            await engine.dispose()

    assert asyncio.run(counts(org_id)) == (7, 7)
    assert asyncio.run(counts(uuid4())) == (0, 0)


def test_people_view_groups_assistants_and_summarizes_their_inventory(platform):  # noqa: F811
    from tests.test_subscriptions import connect, invite

    c, admin, dev, a, _b, person, _ = setup_teams(platform)
    keys = {}
    for tool in ("claude-code", "codex"):
        sent = invite(c, admin, person, tool=tool)
        connected = connect(c, sent["code"], tool=tool)
        assert connected.status_code == 200, connected.text
        keys[tool] = {"x-api-key": connected.json()["api_key"]}
    put_manifest(
        c,
        keys["codex"],
        {
            "scope": "project:abc",
            "framework": "codex",
            "components": [
                {
                    "kind": "mcp_server",
                    "name": "docs",
                    "children": [{"kind": "tool", "name": "search"}],
                },
                {
                    "kind": "plugin",
                    "name": "github",
                    "children": [{"kind": "skill", "name": "review"}],
                },
            ],
        },
    )
    used = c.post(
        "/v1/evaluate",
        headers=keys["claude-code"],
        json={
            "agent_name": "claude-code",
            "tool_name": "mcp__linear__create_issue",
            "tool_args": {},
        },
    )
    assert used.status_code == 200, used.text

    person_view = c.get(f"/v1/subscriptions/people/{person}", headers=admin).json()
    assistants = {s["tool"]: s for s in person_view["assistants"]}
    assert set(assistants) == {"claude-code", "codex"}
    assert c.get(f"/v1/subscriptions/people/{person}", headers=dev).status_code == 403
    assert c.get(f"/v1/subscriptions/people/{uuid4()}", headers=admin).status_code == 404

    query = "&".join(f"agent_id={s['agent_id']}" for s in assistants.values())
    summaries = {
        s["agent_id"]: s
        for s in c.get(f"/v1/inventory/agent-summaries?{query}", headers=admin).json()["summaries"]
    }
    codex = summaries[assistants["codex"]["agent_id"]]
    assert codex["top_level_by_kind"] == {"mcp_server": 1, "plugin": 1}
    assert codex["by_status"] == {"unused": 4}
    claude = summaries[assistants["claude-code"]["agent_id"]]
    assert claude["top_level_by_kind"] == {"mcp_server": 1}
    assert claude["by_status"] == {"undeclared": 2}
    assert c.get("/v1/inventory/agent-summaries", headers=admin).json() == {"summaries": []}
