import { AegisApiError } from "@/lib/api-client";
import type {
  AgentSessionDetail,
  AgentSessionSummary,
  Decision,
  SessionPage,
  SessionStatus,
  SessionTimelineEntry,
  TokenUsage,
  UsageDimension,
  UsageReport,
  UsageRow
} from "@/types/domain";

interface TokenUsageResponse {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  reasoning_tokens: number;
}

interface SessionSummaryResponse {
  id: string;
  external_id: string;
  agent_id: string;
  agent_name: string;
  agent_kind: AgentKind;
  owner_id: string | null;
  tool: string | null;
  customer_id: string | null;
  end_user_id: string | null;
  framework: string | null;
  status: SessionStatus;
  input_preview: string | null;
  started_at: string;
  ended_at: string | null;
  last_event_at: string;
  duration_ms: number | null;
  llm_call_count: number;
  tool_call_count: number;
  usage: TokenUsageResponse;
  reported_cost_usd: string | null;
}

type TimelineEntryResponse =
  | {
      kind: "llm_call";
      id: string;
      call_id: string;
      occurred_at: string;
      agent_name: string | null;
      provider: string | null;
      model: string;
      usage: TokenUsageResponse;
      latency_ms: number | null;
      finish_reason: string | null;
      error_type: string | null;
    }
  | {
      kind: "tool_decision";
      id: string;
      occurred_at: string;
      tool_name: string;
      decision: Decision;
      phase: "input" | "output" | null;
      risk_level: string | null;
      action_types: string[];
      violations: string[];
    };

interface SessionDetailResponse extends SessionSummaryResponse {
  output_preview: string | null;
  attributes: Record<string, unknown>;
  models: string[];
  timeline: TimelineEntryResponse[];
  timeline_truncated: boolean;
}

interface UsageRowResponse {
  key: string | null;
  label: string | null;
  sessions: number;
  llm_calls: number;
  usage: TokenUsageResponse;
}

/** Custom agents the organization builds, or the coding-assistant subscriptions it manages. */
export type AgentKind = "custom" | "subscription";

export interface SessionQuery {
  agentId?: string;
  agentKind?: AgentKind;
  /** Coding assistant, e.g. "claude-code" or "codex". */
  tool?: string;
  /** The person whose subscriptions to show. */
  ownerId?: string;
  customerId?: string;
  status?: SessionStatus;
  /** Include sessions with no model or tool calls (off hides them). */
  includeEmpty?: boolean;
  cursor?: string | null;
  limit?: number;
}

export interface UsageQuery {
  groupBy: UsageDimension;
  agentId?: string;
  agentKind?: AgentKind;
  tool?: string;
  ownerId?: string;
  customerId?: string;
  since?: string;
  limit?: number;
}

export const telemetryApi = {
  listSessions: (query: SessionQuery = {}) =>
    telemetryRequest<{ sessions: SessionSummaryResponse[]; next_cursor: string | null }>(
      `sessions?${queryString({
        agent_id: query.agentId,
        agent_kind: query.agentKind,
        tool: query.tool,
        owner_id: query.ownerId,
        customer_id: query.customerId,
        status: query.status,
        include_empty: query.includeEmpty === false ? "false" : undefined,
        cursor: query.cursor ?? undefined,
        limit: query.limit
      })}`
    ).then(
      (page): SessionPage => ({ sessions: page.sessions.map(mapSessionSummary), nextCursor: page.next_cursor })
    ),
  getSession: (id: string) => telemetryRequest<SessionDetailResponse>(`sessions/${id}`).then(mapSessionDetail),
  usage: (query: UsageQuery) =>
    telemetryRequest<{ group_by: UsageDimension; since: string; before: string; totals: UsageRowResponse; rows: UsageRowResponse[] }>(
      `telemetry/usage?${queryString({
        group_by: query.groupBy,
        agent_id: query.agentId,
        agent_kind: query.agentKind,
        tool: query.tool,
        owner_id: query.ownerId,
        customer_id: query.customerId,
        since: query.since,
        limit: query.limit
      })}`
    ).then(
      (report): UsageReport => ({
        groupBy: report.group_by,
        since: report.since,
        before: report.before,
        totals: mapUsageRow(report.totals),
        rows: report.rows.map(mapUsageRow)
      })
    )
};

export function totalTokens(usage: TokenUsage) {
  return usage.inputTokens + usage.outputTokens;
}

async function telemetryRequest<T>(path: string): Promise<T> {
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

function mapUsage(usage: TokenUsageResponse): TokenUsage {
  return {
    inputTokens: usage.input_tokens,
    outputTokens: usage.output_tokens,
    cacheReadTokens: usage.cache_read_tokens,
    cacheWriteTokens: usage.cache_write_tokens,
    reasoningTokens: usage.reasoning_tokens
  };
}

function mapSessionSummary(session: SessionSummaryResponse): AgentSessionSummary {
  return {
    id: session.id,
    externalId: session.external_id,
    agentId: session.agent_id,
    agentName: session.agent_name,
    agentKind: session.agent_kind ?? "custom",
    ownerId: session.owner_id ?? null,
    tool: session.tool ?? null,
    customerId: session.customer_id,
    endUserId: session.end_user_id,
    framework: session.framework,
    status: session.status,
    inputPreview: session.input_preview,
    startedAt: session.started_at,
    endedAt: session.ended_at,
    lastEventAt: session.last_event_at,
    durationMs: session.duration_ms,
    llmCallCount: session.llm_call_count,
    toolCallCount: session.tool_call_count,
    usage: mapUsage(session.usage),
    reportedCostUsd: session.reported_cost_usd
  };
}

function mapTimelineEntry(entry: TimelineEntryResponse): SessionTimelineEntry {
  if (entry.kind === "llm_call") {
    return {
      kind: "llm_call",
      id: entry.id,
      callId: entry.call_id,
      occurredAt: entry.occurred_at,
      agentName: entry.agent_name,
      provider: entry.provider,
      model: entry.model,
      usage: mapUsage(entry.usage),
      latencyMs: entry.latency_ms,
      finishReason: entry.finish_reason,
      errorType: entry.error_type
    };
  }
  return {
    kind: "tool_decision",
    id: entry.id,
    occurredAt: entry.occurred_at,
    toolName: entry.tool_name,
    decision: entry.decision,
    phase: entry.phase,
    riskLevel: entry.risk_level,
    actionTypes: entry.action_types,
    violations: entry.violations
  };
}

function mapSessionDetail(session: SessionDetailResponse): AgentSessionDetail {
  return {
    ...mapSessionSummary(session),
    outputPreview: session.output_preview,
    attributes: session.attributes,
    models: session.models,
    timeline: session.timeline.map(mapTimelineEntry),
    timelineTruncated: session.timeline_truncated
  };
}

function mapUsageRow(row: UsageRowResponse): UsageRow {
  return { key: row.key, label: row.label, sessions: row.sessions, llmCalls: row.llm_calls, usage: mapUsage(row.usage) };
}
