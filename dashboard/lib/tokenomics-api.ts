import { AegisApiError } from "@/lib/api-client";
import type { AgentKind } from "@/lib/telemetry-api";
import type { ComponentKind } from "@/types/domain";

export type DriverHint = "result_heavy" | "long_lived_results" | "delegated" | "unpriced";

export interface TokenSplit {
  inputTokens: number;
  cachedInputTokens: number;
  cacheWriteTokens: number;
  outputTokens: number;
}

export interface DriverRow {
  driver: "tool_results" | "delegated";
  estimated: boolean;
  componentId: string | null;
  componentKind: ComponentKind;
  componentPath: string;
  model: string;
  toolCalls: number;
  modelCalls: number;
  sessions: number;
  resultTokens: number;
  avgResultTokens: number;
  tokens: TokenSplit;
  costUsd: number | null;
  share: number;
  cheaperModel: string | null;
  cheaperCostUsd: number | null;
  hints: DriverHint[];
}

export interface RemainderRow {
  model: string;
  tokens: TokenSplit;
  costUsd: number | null;
  share: number;
}

export interface TokenDriversReport {
  totalTokens: TokenSplit;
  totalCostUsd: number | null;
  attributedShare: number;
  drivers: DriverRow[];
  unattributed: RemainderRow[];
  unpricedModels: string[];
  method: string;
}

interface SplitResponse {
  input_tokens: number;
  cached_input_tokens: number;
  cache_write_tokens: number;
  output_tokens: number;
}

interface ReportResponse {
  total_tokens: SplitResponse;
  total_cost_usd: string | null;
  attributed_share: number;
  drivers: Array<{
    driver: DriverRow["driver"];
    estimated: boolean;
    component_id: string | null;
    component_kind: ComponentKind;
    component_path: string;
    model: string;
    tool_calls: number;
    model_calls: number;
    sessions: number;
    result_tokens: number;
    avg_result_tokens: number;
    tokens: SplitResponse;
    cost_usd: string | null;
    share: number;
    cheaper_model: string | null;
    cheaper_cost_usd: string | null;
    hints: DriverHint[];
  }>;
  unattributed: Array<{ model: string; tokens: SplitResponse; cost_usd: string | null; share: number }>;
  unpriced_models: string[];
  method: string;
}

export interface DriverQuery {
  agentId?: string;
  agentKind?: AgentKind;
  limit?: number;
}

export const tokenomicsApi = {
  session: (sessionId: string) => request<ReportResponse>(`sessions/${sessionId}/token-drivers`).then(mapReport),
  drivers: (query: DriverQuery) => {
    const search = new URLSearchParams();
    if (query.agentId) search.set("agent_id", query.agentId);
    if (query.agentKind) search.set("agent_kind", query.agentKind);
    if (query.limit) search.set("limit", String(query.limit));
    return request<ReportResponse>(`telemetry/token-drivers?${search}`).then(mapReport);
  }
};

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/aegis/${path}`, {
    ...init,
    headers: { accept: "application/json", "content-type": "application/json" },
    cache: "no-store"
  });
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

const money = (value: string | null) => (value === null ? null : Number(value));

function split(tokens: SplitResponse): TokenSplit {
  return {
    inputTokens: tokens.input_tokens,
    cachedInputTokens: tokens.cached_input_tokens,
    cacheWriteTokens: tokens.cache_write_tokens,
    outputTokens: tokens.output_tokens
  };
}

function mapReport(report: ReportResponse): TokenDriversReport {
  return {
    totalTokens: split(report.total_tokens),
    totalCostUsd: money(report.total_cost_usd),
    attributedShare: report.attributed_share,
    drivers: report.drivers.map((d) => ({
      driver: d.driver,
      estimated: d.estimated,
      componentId: d.component_id,
      componentKind: d.component_kind,
      componentPath: d.component_path,
      model: d.model,
      toolCalls: d.tool_calls,
      modelCalls: d.model_calls,
      sessions: d.sessions,
      resultTokens: d.result_tokens,
      avgResultTokens: d.avg_result_tokens,
      tokens: split(d.tokens),
      costUsd: money(d.cost_usd),
      share: d.share,
      cheaperModel: d.cheaper_model,
      cheaperCostUsd: money(d.cheaper_cost_usd),
      hints: d.hints
    })),
    unattributed: report.unattributed.map((r) => ({ model: r.model, tokens: split(r.tokens), costUsd: money(r.cost_usd), share: r.share })),
    unpricedModels: report.unpriced_models,
    method: report.method
  };
}
