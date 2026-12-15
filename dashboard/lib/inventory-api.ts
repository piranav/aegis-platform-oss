import { AegisApiError } from "@/lib/api-client";
import type {
  AgentInventory,
  AgentInventorySummary,
  CatalogEntry,
  CatalogPage,
  ComponentAgent,
  ComponentDetail,
  ComponentKind,
  DependencyNode,
  DependencyStatus
} from "@/types/domain";

interface DependencyNodeResponse {
  component_id: string;
  kind: ComponentKind;
  name: string;
  path: string;
  description: string | null;
  provider: string | null;
  status: DependencyStatus;
  declared: boolean;
  declared_scope: string | null;
  use_count: number;
  last_used_at: string | null;
  last_declared_at: string | null;
  config_changed_at: string | null;
  details: DependencyNode["details"];
  children: DependencyNodeResponse[];
}

interface AgentInventoryResponse {
  agent_id: string;
  summary: {
    components: number;
    by_kind: Partial<Record<ComponentKind, number>>;
    by_status: Partial<Record<DependencyStatus, number>>;
    last_declared_at: string | null;
    last_used_at: string | null;
  };
  dependencies: DependencyNodeResponse[];
}

interface CatalogEntryResponse {
  id: string;
  kind: ComponentKind;
  name: string;
  path: string;
  parent_id: string | null;
  depth: number;
  description: string | null;
  provider: string | null;
  agent_count: number;
  declaring_agents: number;
  use_count: number;
  first_seen_at: string;
  last_used_at: string | null;
  config_changed_at: string | null;
}

interface ComponentAgentResponse {
  agent_id: string;
  agent_name: string;
  agent_kind: string;
  status: DependencyStatus;
  declared: boolean;
  use_count: number;
  last_used_at: string | null;
  config_changed_at: string | null;
  details: DependencyNode["details"];
}

interface ComponentDetailResponse extends CatalogEntryResponse {
  children: CatalogEntryResponse[];
  agents: ComponentAgentResponse[];
  agents_truncated: boolean;
}

interface AgentSummaryResponse {
  agent_id: string;
  top_level_by_kind: Partial<Record<ComponentKind, number>>;
  by_status: Partial<Record<DependencyStatus, number>>;
  last_declared_at: string | null;
  last_used_at: string | null;
}

export interface CatalogQuery {
  kind?: ComponentKind;
  search?: string;
  rootsOnly?: boolean;
  cursor?: string | null;
  limit?: number;
}

export const inventoryApi = {
  agentInventory: (agentId: string, includeRemoved = false) =>
    inventoryRequest<AgentInventoryResponse>(
      `agents/${agentId}/inventory${includeRemoved ? "?include_removed=true" : ""}`
    ).then(mapAgentInventory),
  catalog: (query: CatalogQuery = {}) =>
    inventoryRequest<{ components: CatalogEntryResponse[]; next_cursor: string | null }>(
      `inventory/components?${queryString({
        kind: query.kind,
        q: query.search,
        roots_only: query.rootsOnly ? "true" : undefined,
        cursor: query.cursor ?? undefined,
        limit: query.limit
      })}`
    ).then((page): CatalogPage => ({ components: page.components.map(mapCatalogEntry), nextCursor: page.next_cursor })),
  component: (id: string) => inventoryRequest<ComponentDetailResponse>(`inventory/components/${id}`).then(mapComponentDetail),
  /** Inventory counts for many agents in one request, keyed by agent id. */
  agentSummaries: async (agentIds: string[]): Promise<Map<string, AgentInventorySummary>> => {
    if (!agentIds.length) return new Map();
    const query = agentIds.map((id) => `agent_id=${encodeURIComponent(id)}`).join("&");
    const body = await inventoryRequest<{ summaries: AgentSummaryResponse[] }>(`inventory/agent-summaries?${query}`);
    return new Map(
      body.summaries.map((s) => [
        s.agent_id,
        {
          agentId: s.agent_id,
          topLevelByKind: s.top_level_by_kind,
          byStatus: s.by_status,
          lastDeclaredAt: s.last_declared_at,
          lastUsedAt: s.last_used_at
        }
      ])
    );
  }
};

/** Where a component was configured, from the attributes scanners and SDKs attach. */
export function dependencySource(node: Pick<DependencyNode, "details">): string[] {
  const attributes = node.details.attributes ?? {};
  const sources: string[] = [];
  const scope = attributes.scope;
  if (scope === "user") sources.push("User config");
  else if (scope === "project") sources.push("Project config");
  else if (scope === "local") sources.push("Local config");
  if (typeof attributes.plugin === "string") sources.push(`From plugin ${attributes.plugin}`);
  if (attributes.enabled === false) sources.push("Disabled in config");
  if (attributes.builtin === true) sources.push("Built-in");
  return sources;
}

/** Every node in a dependency tree, depth first. */
export function flattenDependencies(nodes: DependencyNode[]): DependencyNode[] {
  return nodes.flatMap((node) => [node, ...flattenDependencies(node.children)]);
}

async function inventoryRequest<T>(path: string): Promise<T> {
  const response = await fetch(`/api/aegis/${path}`, { headers: { accept: "application/json" }, cache: "no-store" });
  if (!response.ok) {
    let detail = `Aegis API request failed with ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // Keep the status-derived message when the body is not JSON.
    }
    throw new AegisApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

function queryString(params: Record<string, string | number | undefined>) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  return search.toString();
}

function mapDependency(node: DependencyNodeResponse): DependencyNode {
  return {
    componentId: node.component_id,
    kind: node.kind,
    name: node.name,
    path: node.path,
    description: node.description,
    provider: node.provider,
    status: node.status,
    declared: node.declared,
    declaredScope: node.declared_scope,
    useCount: node.use_count,
    lastUsedAt: node.last_used_at,
    lastDeclaredAt: node.last_declared_at,
    configChangedAt: node.config_changed_at,
    details: node.details ?? {},
    children: node.children.map(mapDependency)
  };
}

function mapAgentInventory(inventory: AgentInventoryResponse): AgentInventory {
  return {
    agentId: inventory.agent_id,
    summary: {
      components: inventory.summary.components,
      byKind: inventory.summary.by_kind,
      byStatus: inventory.summary.by_status,
      lastDeclaredAt: inventory.summary.last_declared_at,
      lastUsedAt: inventory.summary.last_used_at
    },
    dependencies: inventory.dependencies.map(mapDependency)
  };
}

function mapCatalogEntry(entry: CatalogEntryResponse): CatalogEntry {
  return {
    id: entry.id,
    kind: entry.kind,
    name: entry.name,
    path: entry.path,
    parentId: entry.parent_id,
    depth: entry.depth,
    description: entry.description,
    provider: entry.provider,
    agentCount: entry.agent_count,
    declaringAgents: entry.declaring_agents,
    useCount: entry.use_count,
    firstSeenAt: entry.first_seen_at,
    lastUsedAt: entry.last_used_at,
    configChangedAt: entry.config_changed_at
  };
}

function mapComponentAgent(agent: ComponentAgentResponse): ComponentAgent {
  return {
    agentId: agent.agent_id,
    agentName: agent.agent_name,
    agentKind: agent.agent_kind,
    status: agent.status,
    declared: agent.declared,
    useCount: agent.use_count,
    lastUsedAt: agent.last_used_at,
    configChangedAt: agent.config_changed_at,
    details: agent.details ?? {}
  };
}

function mapComponentDetail(detail: ComponentDetailResponse): ComponentDetail {
  return {
    ...mapCatalogEntry(detail),
    children: detail.children.map(mapCatalogEntry),
    agents: detail.agents.map(mapComponentAgent),
    agentsTruncated: detail.agents_truncated
  };
}
