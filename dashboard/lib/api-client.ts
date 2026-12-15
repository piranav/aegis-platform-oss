import { failureCause, platformFailure } from "@/lib/platform-failures";
import type {
  Agent,
  AgentApiKey,
  AgentCreatedKey,
  AgentDecisions,
  AuditQueryFilters,
  AuditEvent,
  AgentFramework,
  AgentStatus,
  ChatAction,
  ChatConversation,
  ChatConversationDetail,
  ChatMessage,
  ChatModelOption,
  ChatProvider,
  DashboardUser,
  Decision,
  CatalogRule,
  LiveRule,
  RuleCatalog,
  RuleCatalogGroup,
  RuleExample,
  SparqlResult,
  ViolationBreakdownItem
} from "@/types/domain";

const RAW_API_URL = process.env.NEXT_PUBLIC_AEGIS_API_URL;
const API_URL = (RAW_API_URL ?? "").replace(/\/$/, "");
const DASHBOARD_API_URL = "/api/aegis";

interface AgentApiResponse {
  unit_id?: string;
  owner_id?: string;
  capabilities?: string[];
  id: string;
  organization_id: string;
  name: string;
  description: string | null;
  framework: string | null;
  authorized_by: string | null;
  status: string;
  metadata: Record<string, unknown>;
  created_at: string | null;
  last_seen: string | null;
  total_decisions: number;
  violation_rate: number;
  violation_breakdown: ViolationBreakdownItemApi[];
}

interface ViolationBreakdownItemApi {
  label: string;
  count: number;
}

interface ApiKeyResponse {
  id: string;
  agent_id: string | null;
  prefix: string;
  scopes: string[];
  created_at: string | null;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
}

interface CreatedKeyResponse extends ApiKeyResponse {
  api_key: string;
}

interface AgentCreateResponse {
  agent: AgentApiResponse;
  key: CreatedKeyResponse;
}

interface DashboardUserResponse {
  id: string;
  email: string;
  role: string;
  organization_id: string;
  organization_name: string;
  organization_slug: string;
  email_verified: boolean;
  onboarding_complete: boolean;
}

interface DashboardSessionResponse {
  token: string;
  user: DashboardUserResponse;
}

interface RuleApiResponse {
  id: string;
  name: string;
  dsl_source: string;
  shape_iri: string;
  enabled: boolean;
  version: number;
  updated_at: string | null;
  scope?: "company" | "team" | "own";
  unit_id?: string | null;
  created_by?: string | null;
  created_by_email?: string | null;
  updated_by?: string | null;
  updated_by_email?: string | null;
  can_edit?: boolean;
  can_delete?: boolean;
  can_assign?: boolean;
  from_aegis?: boolean;
  description?: string | null;
  category?: string;
  examples?: RuleExample[];
}

interface RuleCatalogApiResponse {
  groups: RuleCatalogGroup[];
  outcome_labels: Record<string, string>;
  rules: Array<Omit<CatalogRule, "sourceName"> & { source_name: string }>;
}

interface ChatModelOptionResponse {
  provider: ChatProvider;
  model: string;
  label: string;
  tier?: string | null;
  reasoning_efforts?: string[];
  default_reasoning_effort?: string | null;
}

interface ChatConversationResponse {
  id: string;
  title: string;
  provider: ChatProvider;
  model: string;
  reasoning_effort?: string | null;
  created_at: string | null;
  updated_at: string | null;
}

interface ChatMessageResponse {
  id: string;
  conversation_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  created_at: string | null;
}

interface ChatActionResponse {
  id: string;
  conversation_id: string;
  kind: "rule_draft" | "audit_insight" | "onboarding" | "agent_create";
  status: "pending" | "approved" | "rejected" | "completed" | "failed";
  public_summary: string;
  edits_rule?: boolean;
  result_payload: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
}

interface ChatConversationDetailResponse extends ChatConversationResponse {
  messages: ChatMessageResponse[];
  actions: ChatActionResponse[];
  model_options: ChatModelOptionResponse[];
}

interface AgentDecisionResponse {
  id: string;
  tool_name: string;
  action_types: string[];
  risk_level: string | null;
  decision: Decision;
  violations: string[];
  timestamp: string;
  full_payload: Record<string, unknown>;
}

interface AgentDecisionsResponse {
  agent_id: string;
  last_seen: string | null;
  total_decisions: number;
  violation_rate: number;
  violation_breakdown: ViolationBreakdownItemApi[];
  recent_decisions: AgentDecisionResponse[];
}

interface AuditEventResponse {
  id: string;
  organization_id: string;
  agent_id: string | null;
  audit_id: string | null;
  tool_name: string;
  action_types: string[];
  risk_level: string | null;
  decision: Decision;
  violations: string[];
  timestamp: string;
  evaluation_phase: string;
  full_payload: Record<string, unknown>;
}

interface AuditEventsResponse {
  events: AuditEventResponse[];
}

export class AegisApiError extends Error {
  constructor(
    message: string,
    public readonly status: number
  ) {
    super(message);
    this.name = "AegisApiError";
  }
}

export const aegisApi = {
  signupConfig: () => request<{ signup_mode: "invite" | "open" }>("/auth/signup/config"),
  signupStart: (input: { email: string; password: string; organizationName: string; inviteCode?: string }) =>
    request<{ email: string; organization_id: string; verification_required: boolean }>("/auth/signup/start", {
      method: "POST",
      body: { email: input.email, password: input.password, organization_name: input.organizationName, invite_code: input.inviteCode || undefined }
    }),
  signupVerify: (input: { email: string; code: string }) =>
    request<DashboardSessionResponse>("/auth/signup/verify", {
      method: "POST",
      body: input
    }).then((response) => ({ token: response.token, user: mapDashboardUser(response.user) })),
  signupResend: (input: { email: string }) =>
    request<{ email: string; retry_after_seconds: number }>("/auth/signup/resend", {
      method: "POST",
      body: input
    }),
  login: (input: { email: string; password: string }) =>
    request<DashboardSessionResponse>("/auth/login", {
      method: "POST",
      body: input
    }).then((response) => ({ token: response.token, user: mapDashboardUser(response.user) })),
  logout: () => request<{ ok: boolean }>("/auth/logout", { method: "POST" }),
  me: () => request<DashboardUserResponse>("/auth/me").then(mapDashboardUser),
  createAuditStreamToken: () => request<DashboardSessionResponse>("/auth/audit-stream-token", { method: "POST" }),
  completeOnboarding: (input: { agentName?: string; agentFramework?: AgentFramework }) =>
    request<{ user: DashboardUserResponse; agent: AgentApiResponse | null; key: CreatedKeyResponse | null }>(
      "/onboarding/complete",
      {
        method: "POST",
        body: input.agentName ? { agent_name: input.agentName, agent_framework: input.agentFramework ?? "custom" } : {}
      }
    ).then((response) => ({
      user: mapDashboardUser(response.user),
      agent: response.agent ? mapAgent(response.agent) : null,
      key: response.key ? mapCreatedKey(response.key) : null
    })),
  listChatModelOptions: () => request<ChatModelOptionResponse[]>("/chat/model-options").then((options) => options.map(mapChatModelOption)),
  listChatConversations: () =>
    request<ChatConversationResponse[]>("/chat/conversations").then((conversations) => conversations.map(mapChatConversation)),
  createChatConversation: (input: {
    title?: string;
    provider: ChatProvider;
    model?: string;
    reasoningEffort?: string;
    initialPrompt?: string;
  }) =>
    request<ChatConversationDetailResponse>("/chat/conversations", {
      method: "POST",
      body: {
        title: input.title,
        provider: input.provider,
        model: input.model,
        reasoning_effort: input.reasoningEffort,
        initial_prompt: input.initialPrompt
      }
    }).then(mapChatConversationDetail),
  getChatConversation: (id: string) => request<ChatConversationDetailResponse>(`/chat/conversations/${id}`).then(mapChatConversationDetail),
  deleteChatConversation: (id: string) =>
    request<void>(`/chat/conversations/${id}`, {
      method: "DELETE"
    }),
  approveChatAction: (id: string, approved = true, home?: { scope: "company" | "team" | "own"; unitId: string | null }) =>
    request<ChatActionResponse>(`/chat/actions/${id}/approve`, {
      method: "POST",
      body: home ? { approved, scope: home.scope, unit_id: home.unitId } : { approved }
    }).then(mapChatAction),
  listAgents: () => request<AgentApiResponse[]>("/v1/agents").then((agents) => agents.map(mapAgent)),
  getAgent: (id: string) => request<AgentApiResponse>(`/v1/agents/${id}`).then(mapAgent),
  updateAgentStatus: (id: string, status: Extract<AgentStatus, "active" | "disabled" | "archived">) =>
    request<AgentApiResponse>(`/v1/agents/${id}`, {
      method: "PATCH",
      body: { status }
    }).then(mapAgent),
  createAgent: (input: { name: string; description: string; framework: AgentFramework; unit_id?: string; owner_id?: string; rule_ids?: string[] }) =>
    request<AgentCreateResponse>("/v1/agents", {
      method: "POST",
      body: input
    }).then((response) => ({
      agent: mapAgent(response.agent),
      key: mapCreatedKey(response.key)
    })),
  listAgentKeys: (agentId: string) =>
    request<ApiKeyResponse[]>(`/v1/agents/${agentId}/keys`).then((keys) => keys.map(mapKey)),
  rotateAgentKey: (agentId: string) =>
    request<CreatedKeyResponse>(`/v1/agents/${agentId}/keys`, {
      method: "POST",
      body: { scopes: ["evaluate"] }
    }).then(mapCreatedKey),
  revokeKey: (keyId: string) =>
    request<{ id: string; revoked: boolean }>(`/v1/keys/${keyId}`, {
      method: "DELETE"
    }),
  listAgentDecisions: (agentId: string) =>
    request<AgentDecisionsResponse>(`/v1/agents/${agentId}/decisions`).then(mapAgentDecisions),
  listAuditEvents: (filters?: Partial<AuditQueryFilters>) =>
    request<AuditEventsResponse>(`/v1/audit/events?${auditQueryString(filters)}`).then((response) =>
      response.events.map(mapAuditEvent)
    ),
  runSparql: (query: string) =>
    request<SparqlResult>("/v1/audit/sparql", {
      method: "POST",
      body: { query }
    }),
  listRules: () => request<RuleApiResponse[]>("/rules").then((rules) => rules.map(mapLiveRule)),
  ruleCatalog: () =>
    request<RuleCatalogApiResponse>("/rules/catalog").then((catalog): RuleCatalog => ({
      groups: catalog.groups,
      outcomeLabels: catalog.outcome_labels,
      rules: catalog.rules.map(({ source_name, ...rule }) => ({ ...rule, sourceName: source_name }))
    })),
  createRule: (input: { name: string; dslSource: string; enabled?: boolean }) =>
    request<RuleApiResponse>("/rules", {
      method: "POST",
      body: {
        name: input.name,
        dsl_source: input.dslSource,
        enabled: input.enabled ?? true
      }
    }).then(mapLiveRule)
};

export async function streamChatMessage(
  conversationId: string,
  input: { content: string; provider?: ChatProvider; model?: string; reasoningEffort?: string },
  handlers: {
    onDelta?: (delta: string) => void;
    onStatus?: (message: string) => void;
    onThinking?: (delta: string) => void;
    onAction?: (action: Pick<ChatAction, "id" | "kind" | "status" | "publicSummary" | "editsRule">) => void;
    onDone?: (message?: ChatMessage) => void;
    onError?: (message: string) => void;
  }
) {
  try {
    const response = await fetch(`${DASHBOARD_API_URL}/chat/conversations/${conversationId}/messages/stream`, {
      method: "POST",
      headers: { accept: "text/event-stream", "content-type": "application/json" },
      body: JSON.stringify({
        content: input.content,
        provider: input.provider,
        model: input.model,
        reasoning_effort: input.reasoningEffort
      })
    });
    if (!response.ok || !response.body) {
      handlers.onError?.(await readErrorMessage(response, `Aegis chat request failed with ${response.status}`));
      return;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        handleSseFrame(frame, handlers);
      }
    }
    if (buffer.trim()) handleSseFrame(buffer, handlers);
  } catch (error) {
    handlers.onError?.(error instanceof Error ? error.message : "Chat stream failed");
  }
}

function handleSseFrame(
  frame: string,
  handlers: {
    onDelta?: (delta: string) => void;
    onStatus?: (message: string) => void;
    onThinking?: (delta: string) => void;
    onAction?: (action: Pick<ChatAction, "id" | "kind" | "status" | "publicSummary" | "editsRule">) => void;
    onDone?: (message?: ChatMessage) => void;
    onError?: (message: string) => void;
  }
) {
  const lines = frame.split("\n");
  const event = lines.find((line) => line.startsWith("event: "))?.slice(7).trim();
  const data = lines.find((line) => line.startsWith("data: "))?.slice(6);
  if (!event || !data) return;
  const payload = JSON.parse(data) as Record<string, unknown>;
  if (event === "message_delta") {
    const delta = payload.delta;
    if (typeof delta === "string") handlers.onDelta?.(delta);
  } else if (event === "status") {
    const message = payload.message;
    if (typeof message === "string") handlers.onStatus?.(message);
  } else if (event === "thinking_delta") {
    const delta = payload.delta;
    if (typeof delta === "string") handlers.onThinking?.(delta);
  } else if (event === "debug") {
    const message = payload.message;
    if (typeof message === "string") handlers.onThinking?.(`[debug] ${message}\n`);
  } else if (event === "action_pending") {
    handlers.onAction?.({
      id: String(payload.id),
      kind: payload.kind as ChatAction["kind"],
      status: payload.status as ChatAction["status"],
      publicSummary: String(payload.public_summary ?? ""),
      editsRule: Boolean(payload.edits_rule)
    });
  } else if (event === "done") {
    const message = readRecord(payload.message);
    handlers.onDone?.(
      message
        ? mapChatMessage({
            id: String(message.id),
            conversation_id: String(message.conversation_id),
            role: message.role as ChatMessageResponse["role"],
            content: String(message.content),
            created_at: null
          })
        : undefined
    );
  } else if (event === "error") {
    handlers.onError?.(String(payload.message ?? "Chat stream failed"));
  }
}

export function getAegisApiUrl() {
  return API_URL || "http://localhost:8080";
}

export function getAegisDashboardSetupError() {
  if (!API_URL) return "Missing NEXT_PUBLIC_AEGIS_API_URL for audit stream connections";
  return null;
}

export function getAegisAuditStreamUrl(token: string) {
  const setupError = getAegisDashboardSetupError();
  if (setupError) return "";
  const base = API_URL.replace(/^http/, "ws");
  return `${base}/v1/audit/stream?token=${encodeURIComponent(token)}`;
}

async function request<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = {
    accept: "application/json"
  };
  if (init.body !== undefined) {
    headers["content-type"] = "application/json";
  }
  const normalizedPath = path.startsWith("/v1/") ? path.slice(3) : path;

  const response = await fetch(`${DASHBOARD_API_URL}${normalizedPath}`, {
    method: init.method ?? "GET",
    headers,
    body: init.body === undefined ? undefined : JSON.stringify(init.body)
  });

  if (!response.ok) {
    const message = await readErrorMessage(response, `Aegis API request failed with ${response.status}`);
    throw new AegisApiError(message, response.status);
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

async function readErrorMessage(response: Response, fallback: string) {
  try {
    const contentType = response.headers.get("content-type") ?? "";
    if (contentType.includes("application/json")) {
      const body = (await response.json()) as { detail?: unknown; message?: unknown };
      if (typeof body.detail === "string") return body.detail;
      if (typeof body.message === "string") return body.message;
    }
    const text = (await response.text()).trim();
    if (text) return text;
  } catch {
    // Keep the status-derived fallback when the response body cannot be parsed.
  }
  return fallback;
}

function mapDashboardUser(user: DashboardUserResponse): DashboardUser {
  return {
    id: user.id,
    email: user.email,
    role: user.role,
    organizationId: user.organization_id,
    organizationName: user.organization_name,
    organizationSlug: user.organization_slug,
    emailVerified: user.email_verified,
    onboardingComplete: user.onboarding_complete
  };
}

function mapChatModelOption(option: ChatModelOptionResponse): ChatModelOption {
  return {
    provider: option.provider,
    model: option.model,
    label: option.label,
    tier: option.tier ?? null,
    reasoningEfforts: option.reasoning_efforts ?? [],
    defaultReasoningEffort: option.default_reasoning_effort ?? null
  };
}

function mapChatConversation(conversation: ChatConversationResponse): ChatConversation {
  return {
    id: conversation.id,
    title: conversation.title,
    provider: conversation.provider,
    model: conversation.model,
    reasoningEffort: conversation.reasoning_effort ?? null,
    createdAt: conversation.created_at,
    updatedAt: conversation.updated_at
  };
}

function mapChatMessage(message: ChatMessageResponse): ChatMessage {
  return {
    id: message.id,
    conversationId: message.conversation_id,
    role: message.role,
    content: message.content,
    createdAt: message.created_at
  };
}

function mapChatAction(action: ChatActionResponse): ChatAction {
  return {
    id: action.id,
    conversationId: action.conversation_id,
    kind: action.kind,
    status: action.status,
    publicSummary: action.public_summary,
    editsRule: Boolean(action.edits_rule),
    resultPayload: action.result_payload,
    createdAt: action.created_at,
    updatedAt: action.updated_at
  };
}

function mapChatConversationDetail(conversation: ChatConversationDetailResponse): ChatConversationDetail {
  return {
    ...mapChatConversation(conversation),
    messages: conversation.messages.map(mapChatMessage),
    actions: conversation.actions.map(mapChatAction),
    modelOptions: conversation.model_options.map(mapChatModelOption)
  };
}

function mapLiveRule(rule: RuleApiResponse): LiveRule {
  return {
    id: rule.id,
    name: rule.name,
    dslSource: rule.dsl_source,
    shapeIri: rule.shape_iri,
    enabled: rule.enabled,
    version: rule.version,
    updatedAt: rule.updated_at,
    scope: rule.scope ?? "company",
    unitId: rule.unit_id ?? null,
    createdByEmail: rule.created_by_email ?? null,
    updatedByEmail: rule.updated_by_email ?? null,
    canEdit: Boolean(rule.can_edit),
    canDelete: Boolean(rule.can_delete),
    canAssign: Boolean(rule.can_assign),
    fromAegis: Boolean(rule.from_aegis),
    description: rule.description ?? null,
    category: rule.category ?? "custom",
    examples: rule.examples ?? []
  };
}

function mapAgent(agent: AgentApiResponse): Agent {
  return {
    unitId: agent.unit_id,
    ownerId: agent.owner_id,
    capabilities: agent.capabilities ?? [],
    id: agent.id,
    name: agent.name,
    description: agent.description,
    framework: normalizeFramework(agent.framework),
    status: normalizeStatus(agent.status),
    lastSeen: agent.last_seen,
    totalDecisions: agent.total_decisions,
    violationRate: agent.violation_rate,
    violationBreakdown: agent.violation_breakdown.map(mapViolationBreakdownItem),
    createdAt: agent.created_at
  };
}

function mapKey(key: ApiKeyResponse): AgentApiKey {
  return {
    id: key.id,
    agentId: key.agent_id,
    prefix: key.prefix,
    scopes: key.scopes,
    createdAt: key.created_at,
    lastUsedAt: key.last_used_at,
    expiresAt: key.expires_at,
    revokedAt: key.revoked_at
  };
}

function mapCreatedKey(key: CreatedKeyResponse): AgentCreatedKey {
  return {
    ...mapKey(key),
    apiKey: key.api_key
  };
}

function mapAgentDecisions(response: AgentDecisionsResponse): AgentDecisions {
  return {
    agentId: response.agent_id,
    lastSeen: response.last_seen,
    totalDecisions: response.total_decisions,
    violationRate: response.violation_rate,
    violationBreakdown: response.violation_breakdown.map(mapViolationBreakdownItem),
    recentDecisions: response.recent_decisions.map((decision) => ({
      id: decision.id,
      toolName: decision.tool_name,
      actionTypes: decision.action_types,
      riskLevel: decision.risk_level,
      decision: decision.decision,
      violations: decision.violations,
      timestamp: decision.timestamp,
      fullPayload: decision.full_payload
    }))
  };
}

export function mapAuditEvent(event: AuditEventResponse): AuditEvent {
  const payloadAction = readRecord(event.full_payload.action);
  const payloadContext = readRecord(payloadAction?.context);
  const toolArgs = readRecord(payloadContext?.tool_args);
  const resultClassification = readRecord(event.full_payload.result_classification);
  const actionType = event.action_types[0] ?? "aegis:Action";
  const payloadDecision = readDecision(event.full_payload.decision) ?? event.decision;
  const resultDecision = readDecision(resultClassification?.decision) ?? readDecision(event.full_payload.result_decision);
  const resultViolations = readStringArray(event.full_payload.result_violations);
  const kernel = readRecord(event.full_payload.kernel);
  const policyRecords = Array.isArray(kernel?.policies) ? kernel.policies.map(readRecord) : [];
  function violationName(message: string) {
    const failure = platformFailure(message);
    if (failure) return failure.title;
    const policy = policyRecords.find(p => {
      const id = readString(p?.rule_id); const name = readString(p?.name);
      return Boolean(id && message.includes(id) || name && message.includes(name));
    });
    return readString(policy?.name) ?? message.split("\n")[0].slice(0, 120);
  }
  return {
    id: event.id,
    auditId: event.audit_id,
    timestamp: event.timestamp,
    agentId: event.agent_id,
    agentName: readString(payloadContext?.agent_name) ?? "Unattributed agent",
    action: event.tool_name,
    actionType,
    decision: event.decision,
    evaluationPhase: event.evaluation_phase,
    escalationTarget: readString(event.full_payload.escalation_target) ?? readString(event.full_payload.escalationTarget),
    latencyMs: readNumber(event.full_payload.total_ms) ?? 0,
    risk: riskFromIri(event.risk_level),
    classification: {
      ontologyIri: actionType,
      confidence: 1,
      reasoning: readString(payloadAction?.reasoning) ?? ""
    },
    violations: event.violations.map((violation, index) => ({
      ruleId: `${event.id}-${index}`,
      ruleName: violationName(violation),
      message: violation,
      platformIssue: platformFailure(violation)?.explanation ?? null
    })),
    failureCause: failureCause(readString(resultClassification?.reasoning), readString(payloadAction?.reasoning)),
    prompt: readString(readRecord(event.full_payload.request)?.prompt) ?? readString(payloadContext?.prompt),
    confirmation: readConfirmation(readRecord(event.full_payload.request)?.confirmation),
    toolArgs: toolArgs ?? {},
    fullPayload: event.full_payload,
    resultEval:
      event.evaluation_phase === "output" || resultClassification || resultDecision
        ? {
            decision: resultDecision ?? payloadDecision,
            summary:
              readString(resultClassification?.reasoning) ??
              readString(resultClassification?.risk_assessment) ??
              "Tool result was evaluated against output governance policies.",
            violations: resultViolations ?? event.violations
          }
        : undefined
  };
}

function readConfirmation(value: unknown): AuditEvent["confirmation"] {
  const record = readRecord(value);
  const question = readString(record?.question);
  if (!record || !question) return null;
  const source = readString(record.source);
  return {
    question,
    reply: readString(record.reply) ?? null,
    source: source === "assistant_prompt" || source === "conversation" ? source : null,
    judgement: readString(record.judgement) ?? null,
    confirmedBy: readString(record.confirmed_by) ?? null,
    confirmedAt: readString(record.confirmed_at) ?? null
  };
}

function auditQueryString(filters: Partial<AuditQueryFilters> = {}): string {
  const params = new URLSearchParams();
  params.set("limit", String(filters.limit ?? 10000));
  if (filters.decision && filters.decision !== "all") params.set("decision", filters.decision);
  if (filters.agentId && filters.agentId !== "all") params.set("agent_id", filters.agentId);
  if (filters.actionType && filters.actionType !== "all") params.set("action_type", filters.actionType);
  if (filters.violatedShape && filters.violatedShape !== "all") params.set("violated_shape", filters.violatedShape);
  if (filters.mine) params.set("mine", "true");
  if (filters.timeRange) {
    const hours = filters.timeRange === "1h" ? 1 : filters.timeRange === "24h" ? 24 : filters.timeRange === "7d" ? 168 : 720;
    params.set("since", new Date(Date.now() - hours * 60 * 60 * 1000).toISOString());
  }
  return params.toString();
}

function mapViolationBreakdownItem(item: ViolationBreakdownItemApi): ViolationBreakdownItem {
  return {
    label: item.label,
    count: item.count
  };
}

function readRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function readString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function readNumber(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

function readDecision(value: unknown): Decision | null {
  return value === "allow" || value === "deny" || value === "escalate" ? value : null;
}

function readStringArray(value: unknown): string[] | null {
  return Array.isArray(value) && value.every((item) => typeof item === "string") ? value : null;
}

function riskFromIri(value: string | null): "low" | "medium" | "high" | "critical" {
  const normalized = (value ?? "").toLowerCase();
  if (normalized.includes("critical")) return "critical";
  if (normalized.includes("high")) return "high";
  if (normalized.includes("medium")) return "medium";
  return "low";
}

function normalizeFramework(framework: string | null): AgentFramework {
  if (framework === "openai-agents" || framework === "claude" || framework === "openclaw" || framework === "custom") {
    return framework;
  }
  return "custom";
}

function normalizeStatus(status: string): AgentStatus {
  if (status === "active" || status === "disabled" || status === "archived") return status;
  return "idle";
}
