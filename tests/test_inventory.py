"""Unit tests for agent inventory: identity, wire contract, resolution, and services."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from aegis.inventory.components import (
    ComponentKind,
    ComponentPath,
    InvalidComponentPathError,
    common_lineage,
)
from aegis.inventory.events import (
    InvalidManifestError,
    ManifestRequest,
    flatten_manifest,
    parse_usages,
    sanitize_locator,
)
from aegis.inventory.queries import (
    InvalidCursorError,
    InventoryQueryService,
    decode_cursor,
    dependency_status,
    encode_cursor,
)
from aegis.inventory.repository import CatalogCursor, DependencyRecord
from aegis.inventory.resolution import ToolCall, ToolCallResolver
from aegis.inventory.service import InventoryService, ModelUse

T0 = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)
AGENT = uuid4()
UNIT = uuid4()


def manifest(*components, scope="runtime"):
    return ManifestRequest.model_validate({"scope": scope, "components": list(components)})


GITHUB = {
    "kind": "mcp_server",
    "name": "github",
    "transport": "http",
    "locator": "https://api.githubcopilot.com/mcp/",
    "children": [
        {"kind": "tool", "name": "create_issue", "fingerprint": "v1"},
        {"kind": "tool", "name": "search_code"},
    ],
}


# ----------------------------------------------------------------------------- identity


def test_identity_is_stable_and_depends_on_the_whole_path():
    tool = ComponentPath.of(("mcp_server", "github"), ("tool", "create_issue"))
    same = ComponentPath.of(
        (ComponentKind.MCP_SERVER, "github"), (ComponentKind.TOOL, "create_issue")
    )
    other_server = ComponentPath.of(("mcp_server", "gitlab"), ("tool", "create_issue"))
    top_level = ComponentPath.of(("tool", "create_issue"))

    assert tool.identity == same.identity
    assert len({tool.identity, other_server.identity, top_level.identity}) == 3
    assert tool.display == "github / create_issue"
    assert [p.display for p in tool.lineage()] == ["github", "github / create_issue"]


@pytest.mark.parametrize(
    "pairs",
    [
        (("tool", "x"), ("tool", "y")),  # tools contain nothing
        (("mcp_server", "s"), ("skill", "y")),  # servers only expose tools
        (("subagent", "a"), ("plugin", "p")),  # plugins are never nested
        (("plugin", "p"), ("subagent", "a"), ("subagent", "b"), ("subagent", "c"), ("tool", "t")),
    ],
)
def test_invalid_nesting_is_rejected(pairs):
    with pytest.raises(InvalidComponentPathError):
        ComponentPath.of(*pairs)


def test_common_lineage_orders_parents_first_without_duplicates():
    a = ComponentPath.of(("mcp_server", "github"), ("tool", "create_issue"))
    b = ComponentPath.of(("mcp_server", "github"), ("tool", "search_code"))
    lineage = common_lineage([b, a])
    assert [p.display for p in lineage][0] == "github"
    assert len(lineage) == 3


# ------------------------------------------------------------------------ wire contract


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://user:secret@mcp.example.com:8443/v1/sse?token=abc#frag",
            "https://mcp.example.com:8443/v1/sse",
        ),
        ("HTTPS://api.github.com/mcp", "https://api.github.com/mcp"),
        ("/usr/local/bin/npx -y @modelcontextprotocol/server-github --token ghp_x", "npx"),
        ("uvx", "uvx"),
        ("   ", None),
        (None, None),
    ],
)
def test_locators_never_keep_credentials_or_arguments(raw, expected):
    assert sanitize_locator(raw) == expected


def test_manifest_flattens_parents_first_and_strips_secrets_from_locators():
    declared = flatten_manifest(
        manifest(
            {**GITHUB, "locator": "https://x:token@api.githubcopilot.com/mcp/?key=1"},
            {"kind": "model", "name": "gpt-4.1-mini", "provider": "openai"},
        )
    )
    assert [d.path.display for d in declared][:2] == ["github", "gpt-4.1-mini"]
    github = next(d for d in declared if d.path.display == "github")
    assert github.details() == {
        "transport": "http",
        "locator": "https://api.githubcopilot.com/mcp/",
    }


def test_config_hash_rolls_up_child_changes_to_the_server():
    before = {d.path.display: d.config_hash for d in flatten_manifest(manifest(GITHUB))}
    changed_tool = {
        **GITHUB,
        "children": [
            {"kind": "tool", "name": "create_issue", "fingerprint": "v2"},
            GITHUB["children"][1],
        ],
    }
    after = {d.path.display: d.config_hash for d in flatten_manifest(manifest(changed_tool))}

    assert before["github / create_issue"] != after["github / create_issue"]
    assert before["github"] != after["github"]
    assert before["github / search_code"] == after["github / search_code"]


def test_manifest_rejects_invalid_nesting_as_a_whole():
    bad = {"kind": "mcp_server", "name": "s", "children": [{"kind": "skill", "name": "x"}]}
    with pytest.raises(InvalidManifestError, match="cannot contain"):
        flatten_manifest(manifest(bad))


def test_manifest_ignores_unknown_fields_including_would_be_secrets():
    parsed = manifest(
        {"kind": "mcp_server", "name": "s", "env": {"TOKEN": "x"}, "headers": {"a": "b"}}
    )
    assert "env" not in parsed.components[0].model_dump()


def test_usage_items_are_validated_independently():
    usages, rejected = parse_usages(
        [
            {"component": [{"kind": "tool", "name": "lookup"}], "occurred_at": T0.isoformat()},
            {
                "component": [{"kind": "tool", "name": "a"}, {"kind": "tool", "name": "b"}],
                "occurred_at": T0.isoformat(),
            },
            {"component": [], "occurred_at": T0.isoformat()},
            {
                "component": [
                    {"kind": "connector", "name": "deepwiki"},
                    {"kind": "tool", "name": "ask"},
                ],
                "count": 3,
                "occurred_at": "2026-10-05T12:00:00",
            },
        ]
    )
    assert [(u.path.display, u.count) for u in usages] == [("lookup", 1), ("deepwiki / ask", 3)]
    assert usages[1].occurred_at.tzinfo is not None
    assert [r.index for r in rejected] == [1, 2]


# ---------------------------------------------------------------------------- resolution


@pytest.mark.parametrize(
    ("tool_name", "args", "expected"),
    [
        ("mcp__github__create_issue", {}, [("mcp_server", "github"), ("tool", "create_issue")]),
        (
            "mcp__claude_ai_Gmail__search",
            {},
            [("mcp_server", "claude_ai_Gmail"), ("tool", "search")],
        ),
        ("Skill", {"skill": "pdf"}, [("skill", "pdf")]),
        (
            "Skill",
            {"skill": "anthropic-skills:docx"},
            [("plugin", "anthropic-skills"), ("skill", "docx")],
        ),
        ("Task", {"subagent_type": "Explore", "prompt": "find"}, [("subagent", "Explore")]),
        ("Bash", {"command": "ls"}, [("tool", "Bash")]),
        ("mcp__broken", {}, [("tool", "mcp__broken")]),
        ("Skill", {}, [("tool", "Skill")]),
    ],
)
def test_tool_calls_resolve_by_runtime_naming_convention(tool_name, args, expected):
    path = ToolCallResolver().resolve(ToolCall(tool_name, args))
    assert path is not None
    assert [(s.kind.value, s.name) for s in path.segments] == expected


CODEX = {"tool": "codex", "action": "tool.other", "paths": []}


def test_codex_exec_resolves_to_the_tools_and_skills_it_ran():
    script = (
        'text(await tools.exec_command({cmd: "sed -n 1,80p '
        "/Users/me/.codex/plugins/cache/openai-primary-runtime/presentations/26.1/skills/"
        'presentations/SKILL.md"}));\n'
        "await tools.mcp__openaiDeveloperDocs__search_openai_docs({query: 'hooks'});\n"
        'await tools["write_stdin"]({session_id: 1});\n'
        "await tools.exec_command({cmd: 'cat ~/.agents/skills/release-notes/SKILL.md'});"
    )
    paths = ToolCallResolver().resolve_all(ToolCall("exec", {"input": script, "_aegis": CODEX}))
    assert [[(s.kind.value, s.name) for s in p.segments] for p in paths] == [
        [("tool", "exec_command")],
        [("mcp_server", "openaiDeveloperDocs"), ("tool", "search_openai_docs")],
        [("tool", "write_stdin")],
        [("plugin", "presentations"), ("skill", "presentations")],
        [("skill", "release-notes")],
    ]


def test_exec_from_other_agents_is_an_ordinary_tool():
    paths = ToolCallResolver().resolve_all(ToolCall("exec", {"input": "tools.x()"}))
    assert [p.display for p in paths] == ["exec"]


def test_resolution_skips_names_the_inventory_cannot_hold():
    assert ToolCallResolver().resolve(ToolCall("x" * 500)) is None


# ------------------------------------------------------------------------------ service


@dataclass
class FakeWriter:
    """In-memory InventoryWriter mirroring the SQL adapter's merge rules."""

    ids: dict[str, UUID] = field(default_factory=dict)
    paths: dict[str, ComponentPath] = field(default_factory=dict)
    edges: dict[UUID, dict] = field(default_factory=dict)
    unknown_agents: set[UUID] = field(default_factory=set)

    async def agent_unit(self, agent_id):
        if agent_id in self.unknown_agents:
            raise LookupError("no agent")
        return UNIT

    async def upsert_components(self, sightings):
        for sighting in sightings:
            for path in sighting.path.lineage():
                self.ids.setdefault(path.identity, uuid4())
                self.paths[path.identity] = path
        return dict(self.ids)

    async def declare(self, agent_id, unit_id, declarations, *, scope, declared_at):
        changed = 0
        for declaration in declarations:
            edge = self.edges.setdefault(
                declaration.component_id, {"use_count": 0, "config_hash": None}
            )
            if edge["config_hash"] not in (None, declaration.config_hash):
                changed += 1
            edge.update(
                declared=True,
                scope=scope,
                config_hash=declaration.config_hash,
                details=declaration.details,
            )
        return changed

    async def undeclare_missing(self, agent_id, scope, keep):
        removed = 0
        for component_id, edge in self.edges.items():
            if edge.get("declared") and edge.get("scope") == scope and component_id not in keep:
                edge["declared"] = False
                removed += 1
        return removed

    async def add_usage(self, agent_id, unit_id, increments):
        for increment in increments:
            edge = self.edges.setdefault(
                increment.component_id, {"use_count": 0, "config_hash": None}
            )
            edge["use_count"] += increment.count
            edge["last_used_at"] = max(
                edge.get("last_used_at") or increment.last_used_at, increment.last_used_at
            )

    async def owning_plugins(self, agent_id, identities):
        owners = {}
        for identity in identities:
            component_id = self.ids.get(identity)
            edge = self.edges.get(component_id, {}) if component_id else {}
            plugin = (edge.get("details") or {}).get("attributes", {}).get("plugin")
            if plugin:
                owners[identity] = plugin
        return owners

    def edge(self, display):
        identity = next(i for i, p in self.paths.items() if p.display == display)
        return self.edges.get(self.ids[identity], {})


def service(writer):
    return InventoryService(writer, tenant_id="t")


async def test_manifest_replaces_only_its_own_scope():
    writer = FakeWriter()
    svc = service(writer)
    first = await svc.apply_manifest(AGENT, manifest(GITHUB, {"kind": "model", "name": "gpt-4.1"}))
    assert (first.declared, first.changed, first.undeclared) == (4, 0, 0)
    await svc.apply_manifest(
        AGENT, manifest({"kind": "skill", "name": "review"}, scope="project:a")
    )

    trimmed = {**GITHUB, "children": [GITHUB["children"][0]]}
    second = await svc.apply_manifest(
        AGENT, manifest(trimmed, {"kind": "model", "name": "gpt-4.1"})
    )

    assert second.undeclared == 1
    assert writer.edge("github / search_code")["declared"] is False
    assert writer.edge("review")["declared"] is True  # another scope is untouched
    assert second.changed == 1  # the server's child set changed, so its hash did


async def test_usage_counts_against_the_component_and_its_ancestors():
    writer = FakeWriter()
    svc = service(writer)
    result = await svc.ingest_usage(
        AGENT,
        [
            {
                "component": [
                    {"kind": "connector", "name": "deepwiki"},
                    {"kind": "tool", "name": "ask"},
                ],
                "count": 2,
                "occurred_at": T0.isoformat(),
            },
            {
                "component": [
                    {"kind": "connector", "name": "deepwiki"},
                    {"kind": "tool", "name": "read"},
                ],
                "occurred_at": (T0 + timedelta(seconds=5)).isoformat(),
            },
        ],
    )
    assert result.accepted == 2
    assert writer.edge("deepwiki")["use_count"] == 3
    assert writer.edge("deepwiki")["last_used_at"] == T0 + timedelta(seconds=5)
    assert writer.edge("deepwiki / ask")["use_count"] == 2


async def test_governed_tool_calls_and_model_calls_feed_usage():
    writer = FakeWriter()
    svc = service(writer)
    path = await svc.record_tool_call(AGENT, "mcp__linear__create_issue", {"title": "x"}, T0)
    await svc.record_model_calls(
        AGENT,
        [
            ModelUse("gpt-4.1-mini", "openai", T0),
            ModelUse("gpt-4.1-mini", "openai", T0),
            ModelUse("m" * 300, None, T0),
        ],
    )
    assert path is not None and path.display == "linear / create_issue"
    assert writer.edge("linear")["use_count"] == 1
    assert writer.edge("gpt-4.1-mini")["use_count"] == 2


async def test_codex_exec_records_each_nested_component():
    writer = FakeWriter()
    svc = service(writer)
    script = "await tools.mcp__node_repl__js({code: '1'}); await tools.exec_command({cmd: 'ls'})"
    path = await svc.record_tool_call(AGENT, "exec", {"input": script, "_aegis": CODEX}, T0)
    assert path is not None and path.display == "node_repl / js"
    assert writer.edge("node_repl")["use_count"] == 1
    assert writer.edge("exec_command")["use_count"] == 1
    assert not any(p.display == "exec" for p in writer.paths.values())


async def test_a_plugin_server_call_is_a_use_of_its_plugin():
    writer = FakeWriter()
    svc = service(writer)
    server = {"kind": "mcp_server", "name": "plugin_docs_search", "attributes": {"plugin": "docs"}}
    await svc.apply_manifest(AGENT, manifest({"kind": "plugin", "name": "docs"}, server))
    await svc.record_tool_call(AGENT, "mcp__plugin_docs_search__query", {}, T0)
    assert writer.edge("plugin_docs_search")["use_count"] == 1
    assert writer.edge("docs")["use_count"] == 1
    assert writer.edge("docs")["last_used_at"] == T0


async def test_unknown_agent_surfaces_as_lookup_error():
    writer = FakeWriter(unknown_agents={AGENT})
    with pytest.raises(LookupError):
        await service(writer).apply_manifest(AGENT, manifest(GITHUB))


# ------------------------------------------------------------------------------- queries


def edge(**overrides):
    values = dict(
        declared=True,
        declared_scope="runtime",
        use_count=0,
        first_used_at=None,
        last_used_at=None,
        first_declared_at=T0,
        last_declared_at=T0,
        config_changed_at=None,
        details={},
    )
    return SimpleNamespace(**{**values, **overrides})


def component(name, kind="tool", parent=None, path=None):
    return SimpleNamespace(
        id=uuid4(),
        parent_id=parent.id if parent else None,
        kind=kind,
        name=name,
        path=path or name,
        description=None,
        provider=None,
    )


@pytest.mark.parametrize(
    ("declared", "uses", "status"),
    [(True, 3, "in_use"), (True, 0, "unused"), (False, 2, "undeclared"), (False, 0, "removed")],
)
def test_dependency_status(declared, uses, status):
    assert dependency_status(edge(declared=declared, use_count=uses)) == status


class FakeReader:
    def __init__(self, records):
        self.records = records

    async def agent_dependencies(self, agent_id, unit_ids):
        return self.records


async def test_agent_inventory_nests_children_and_hides_removed_by_default():
    server = component("github", "mcp_server")
    tool = component("create_issue", parent=server, path="github / create_issue")
    gone = component("old_tool")
    records = [
        DependencyRecord(server, edge(use_count=4, last_used_at=T0)),
        DependencyRecord(tool, edge(declared=False, use_count=4)),
        DependencyRecord(gone, edge(declared=False)),
    ]
    inventory = await InventoryQueryService(FakeReader(records)).agent_inventory(
        AGENT, frozenset({UNIT})
    )

    (root,) = inventory.dependencies
    assert root.name == "github" and root.status == "in_use"
    assert [(c.name, c.status) for c in root.children] == [("create_issue", "undeclared")]
    assert inventory.summary.by_status == {"in_use": 1, "undeclared": 1}
    assert inventory.summary.last_used_at == T0

    with_removed = await InventoryQueryService(FakeReader(records)).agent_inventory(
        AGENT, frozenset({UNIT}), include_removed=True
    )
    assert len(with_removed.dependencies) == 2


def test_catalog_cursor_round_trip_and_rejection():
    cursor = CatalogCursor("tool", "github / create_issue", uuid4())
    assert decode_cursor(encode_cursor(cursor)) == cursor
    with pytest.raises(InvalidCursorError):
        decode_cursor("not-a-cursor")


def test_sdk_payloads_satisfy_the_gateway_contract():
    """Run with the sibling SDK on PYTHONPATH to check both sides of the wire contract."""

    sdk = pytest.importorskip("aegis_sdk.inventory")
    manifest = sdk.Manifest(
        framework="openai-agents",
        components=[
            sdk.Component.model("gpt-4.1-mini", provider="openai"),
            sdk.Component.mcp_server(
                "warehouse",
                tools=["check_stock"],
                transport="stdio",
                locator="python3 server.py --token x",
            ),
            sdk.Component(kind="connector", name="deepwiki", transport="hosted"),
            sdk.Component(kind="skill", name="refund-policy", attributes={"dir": None}),
        ],
    )
    declared = flatten_manifest(ManifestRequest.model_validate(manifest.to_payload()))
    assert sorted(d.path.display for d in declared) == [
        "deepwiki",
        "gpt-4.1-mini",
        "refund-policy",
        "warehouse",
        "warehouse / check_stock",
    ]
    assert declared[-1].path.display == "warehouse / check_stock"  # parents first

    usage = sdk.UsageEvent.of([("connector", "deepwiki"), ("tool", "ask_question")], count=2)
    usages, rejected = parse_usages([usage.to_payload()])
    assert rejected == [] and usages[0].count == 2
