# Agent inventory (bill of materials)

Aegis records what each agent is built from and what it actually uses: models, tools,
MCP servers, connectors, skills, plugins, and subagents. Coding-assistant subscriptions
(Claude Code, Codex) are agents too, so IT sees each person's MCP servers, plugins, and
skills next to the organization's own agents.

## Model

- A **component** is org-wide and identified by its path, e.g. `mcp_server:github /
  tool:create_issue`. The same path from two agents is one component, which is what
  lets the catalog answer "which agents use the github MCP server".
- A **dependency edge** links an agent to a component and records two independent facts:
  whether the agent *declares* it (its latest manifest) and how often it *used* it.

| Status | Declared | Used | Meaning |
|---|---|---|---|
| `in_use` | yes | yes | Normal |
| `unused` | yes | no | Capability the agent may not need (least privilege) |
| `undeclared` | no | yes | Shadow dependency: used without being configured as expected |
| `removed` | no | no | No longer declared; hidden unless `include_removed=true` |

Kinds and nesting: servers and connectors contain tools; plugins contain skills, tools,
subagents, and MCP servers; subagents contain anything except plugins. `connector` is a
remote service the model provider calls on the agent's behalf (OpenAI hosted MCP and
connectors): its traffic never passes through the runtime, so Aegis guardrails cannot
gate it, which is why it is a separate kind. `remote_agent` is reserved for A2A.

## How data arrives

| Source | What it reports | Path |
|---|---|---|
| Agent manifest | Declared components | `PUT /v1/inventory/manifest` (agent key) |
| Governed tool calls | Used tools; `mcp__<server>__<tool>`, `Skill`, `Task` resolve to servers, skills, subagents | `/v1/evaluate`, automatic |
| Session telemetry | Used models | `/v1/telemetry/events`, automatic (an `LlmCallListener`) |
| SDK usage reports | Usage Aegis cannot see: MCP tools without guardrails, hosted connector calls, handoffs, skill reads | `POST /v1/inventory/usage` (agent key) |

A manifest replaces earlier declarations **with the same `scope`** only. SDK agents use
`runtime`; the coding-assistant plugin reports each project as `project:<hash>` so one
project's manifest never undeclares another's servers.

Each declaration carries a config hash that includes its children's hashes, so when an
MCP server's tool definitions change, the server is flagged (`config_changed_at`), which
is the signal for tool poisoning and "rug pull" changes.

Manifests never carry credentials: the contract has no env, header, or argument fields,
and locators are reduced to scheme, host, and path (or an executable name) on the client
and again on the server.

## Producers

- **OpenAI Agents SDK**: `AegisRunHooks(inventory=AegisInventory.from_client(client))`
  describes the whole agent graph (handoffs and agents-as-tools included) once per
  `describe_interval`, sends it only when it changed, and reports usage that guardrails
  do not see. See `aegis-sdk/examples/inventory_demo/`.
- **Claude Agent SDK**: `AegisClaudeGatewayProvider(..., inventory=...)` reports each
  session's `init` message (tools, MCP servers and status, model, skills, subagents,
  plugins) as the manifest; usage arrives through governed tool calls.
- **Claude Code and Codex** (plugin 0.3.0+): at session start the plugin scans the
  configuration the assistant reads (`~/.claude.json`, `.mcp.json`, settings and
  enabled plugins, skills and agents folders; `~/.codex/config.toml`, plugin cache,
  skills folders) and sends a manifest when it changed. Usage arrives through the
  plugin's existing tool-call hooks.

## API

- `GET /v1/agents/{id}/inventory[?include_removed=true]`: the agent's tree and summary.
- `GET /v1/inventory/components?kind=&q=&roots_only=&cursor=&limit=`: the catalog,
  keyset-paginated by `(kind, path, id)`, aggregated over edges the reader may see.
- `GET /v1/inventory/components/{id}`: a component, what it contains, and its agents.

Reads require `audit.read` and are scoped to the reader's units; RLS isolates tenants.

## Code

`aegis/inventory/` mirrors `aegis/telemetry/`: `components` (identity), `events` (wire
contract), `resolution` (tool-name conventions as strategies), `models`, `repository`
(ports plus set-based SQLAlchemy upserts), `service`, `queries`, `views`. Wiring lives in
`aegis/api/inventory.py`. Migration `0014_agent_inventory`.

## Not yet covered

- A2A remote agents: the kind exists, nothing produces it yet.
- Claude.ai-synced skills in Claude Code (`~/.claude/skills/synced/`) are not scanned;
  they still appear when used.
- Usage counts are per call; per-session dependency usage (which session used which
  server) would join edges to `telemetry_sessions` and is a natural next step.
- Edge upserts on very hot tools contend on one row per agent and component; if that
  shows up, buffer increments per request batch (the API is already commutative).
