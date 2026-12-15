export type Decision = "allow" | "deny" | "escalate";
export type AgentStatus = "active" | "idle" | "disabled" | "archived";
export type AgentFramework = "openai-agents" | "claude" | "openclaw" | "custom";
export type RuleSource = "default" | "custom";
export type RuleSeverity = "low" | "medium" | "high" | "critical";
export type ChatProvider = "openai" | "anthropic";
export type ChatRole = "user" | "assistant" | "system";
export type ChatActionKind = "rule_draft" | "audit_insight" | "onboarding" | "agent_create";
export type ChatActionStatus = "pending" | "approved" | "rejected" | "completed" | "failed";

export interface Agent {
  unitId?: string;
  ownerId?: string;
  capabilities?: string[];
  id: string;
  name: string;
  description: string | null;
  framework: AgentFramework;
  status: AgentStatus;
  lastSeen: string | null;
  totalDecisions: number;
  violationRate: number;
  violationBreakdown: ViolationBreakdownItem[];
  createdAt: string | null;
}

export interface AgentApiKey {
  id: string;
  agentId: string | null;
  prefix: string;
  scopes: string[];
  createdAt: string | null;
  lastUsedAt: string | null;
  expiresAt: string | null;
  revokedAt: string | null;
}

export interface AgentCreatedKey extends AgentApiKey {
  apiKey: string;
}

export interface DashboardUser {
  id: string;
  email: string;
  role: string;
  organizationId: string;
  organizationName: string;
  organizationSlug: string;
  emailVerified: boolean;
  onboardingComplete: boolean;
}

export interface ViolationBreakdownItem {
  label: string;
  count: number;
}

export interface AgentDecision {
  id: string;
  toolName: string;
  actionTypes: string[];
  riskLevel: string | null;
  decision: Decision;
  violations: string[];
  timestamp: string;
  fullPayload: Record<string, unknown>;
}

export interface AgentDecisions {
  agentId: string;
  lastSeen: string | null;
  totalDecisions: number;
  violationRate: number;
  violationBreakdown: ViolationBreakdownItem[];
  recentDecisions: AgentDecision[];
}

export interface Rule {
  id: string;
  name: string;
  description: string;
  source: RuleSource;
  severity: RuleSeverity;
  status: "active" | "draft";
  dsl: string;
  shacl: string;
  violationsToday: number;
  updatedAt: string;
}

export interface LiveRule {
  id: string;
  name: string;
  dslSource: string;
  shapeIri: string;
  enabled: boolean;
  version: number;
  updatedAt: string | null;
  scope: "company" | "team" | "own";
  unitId: string | null;
  createdByEmail: string | null;
  updatedByEmail: string | null;
  canEdit: boolean;
  canDelete: boolean;
  canAssign: boolean;
  /** Provided by AEGIS: read-only; admins can turn it on or off. */
  fromAegis: boolean;
  description: string | null;
  category: string;
  examples: RuleExample[];
}

export type RuleExampleOutcome = "blocked" | "needs_review" | "allowed";

export interface RuleExample {
  scenario: string;
  outcome: RuleExampleOutcome;
}

export type CatalogOutcome = "block" | "review" | "block_or_review" | "record";

export interface RuleCatalogGroup {
  key: string;
  title: string;
  description: string;
}

export interface CatalogRule {
  key: string;
  sourceName: string;
  group: string;
  title: string;
  outcome: CatalogOutcome;
  summary: string;
  details: string;
  why: string;
  examples: RuleExample[];
}

export interface RuleCatalog {
  groups: RuleCatalogGroup[];
  outcomeLabels: Record<string, string>;
  rules: CatalogRule[];
}

export interface AuditEvent {
  id: string;
  auditId?: string | null;
  timestamp: string;
  agentId: string | null;
  agentName: string;
  action: string;
  actionType: string;
  decision: Decision;
  latencyMs: number;
  risk: RuleSeverity;
  evaluationPhase?: string;
  escalationTarget?: string | null;
  classification: {
    ontologyIri: string;
    confidence: number;
    reasoning: string;
  };
  violations: Array<{
    ruleId: string;
    ruleName: string;
    message: string;
    /** Set when Aegis couldn't run a check (not a rule): what that means. */
    platformIssue?: string | null;
  }>;
  /** Why a check Aegis couldn't run failed, as recorded with the event. */
  failureCause?: string | null;
  prompt?: string | null;
  /** Set when a rule held this call and the person using the agent confirmed it in the chat. */
  confirmation?: { question: string; reply: string | null; source: "conversation" | "assistant_prompt" | null; judgement: string | null; confirmedBy: string | null; confirmedAt: string | null } | null;
  toolArgs: Record<string, unknown>;
  fullPayload: Record<string, unknown>;
  resultEval?: {
    decision: Decision;
    summary: string;
    violations: string[];
  };
}

export interface OrgSettings {
  orgName: string;
  slug: string;
  classifierProvider: "openai" | "anthropic" | "gemini" | "pattern";
  defaultEnvironment: "test" | "live";
  auditRetentionDays: number;
  apiKeys: Array<{
    id: string;
    label: string;
    prefix: string;
    createdAt: string;
    lastUsedAt: string;
    scopes: string[];
  }>;
}

export interface SparqlResult {
  columns: string[];
  rows: Array<Record<string, string>>;
}

export interface AuditQueryFilters {
  decision: Decision | "all";
  agentId: string;
  actionType: string;
  violatedShape: string;
  timeRange: "1h" | "24h" | "7d" | "30d";
  limit?: number;
  /** Only your agents' actions (coding assistants included) and those your rules decided. */
  mine?: boolean;
}

export interface SparqlHistoryEntry {
  id: string;
  label: string;
  query: string;
  ranAt: string;
  rowCount: number;
}

export interface ChatModelOption {
  provider: ChatProvider;
  model: string;
  label: string;
  tier: string | null;
  reasoningEfforts: string[];
  defaultReasoningEffort: string | null;
}

export interface ChatConversation {
  id: string;
  title: string;
  provider: ChatProvider;
  model: string;
  reasoningEffort: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface ChatMessage {
  id: string;
  conversationId: string;
  role: ChatRole;
  content: string;
  createdAt: string | null;
}

export interface ChatAction {
  id: string;
  conversationId: string;
  kind: ChatActionKind;
  status: ChatActionStatus;
  publicSummary: string;
  /** Approving rewrites an existing rule (which keeps its home) rather than adding one. */
  editsRule: boolean;
  resultPayload: Record<string, unknown>;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface ChatConversationDetail extends ChatConversation {
  messages: ChatMessage[];
  actions: ChatAction[];
  modelOptions: ChatModelOption[];
}

export type SessionStatus = "active" | "idle" | "completed" | "failed" | "interrupted";
export type UsageDimension = "model" | "provider" | "agent" | "customer" | "day";

export interface TokenUsage {
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  reasoningTokens: number;
}

export interface AgentSessionSummary {
  id: string;
  externalId: string;
  agentId: string;
  agentName: string;
  /** "subscription" for a person's coding assistant (Claude Code, Codex). */
  agentKind: "custom" | "subscription";
  ownerId: string | null;
  tool: string | null;
  customerId: string | null;
  endUserId: string | null;
  framework: string | null;
  status: SessionStatus;
  inputPreview: string | null;
  startedAt: string;
  endedAt: string | null;
  lastEventAt: string;
  durationMs: number | null;
  llmCallCount: number;
  toolCallCount: number;
  usage: TokenUsage;
  reportedCostUsd: string | null;
}

export interface LlmCallEntry {
  kind: "llm_call";
  id: string;
  callId: string;
  occurredAt: string;
  agentName: string | null;
  provider: string | null;
  model: string;
  usage: TokenUsage;
  latencyMs: number | null;
  finishReason: string | null;
  errorType: string | null;
}

export interface ToolDecisionEntry {
  kind: "tool_decision";
  id: string;
  occurredAt: string;
  toolName: string;
  decision: Decision;
  phase: "input" | "output" | null;
  riskLevel: string | null;
  actionTypes: string[];
  violations: string[];
}

export type SessionTimelineEntry = LlmCallEntry | ToolDecisionEntry;

export interface AgentSessionDetail extends AgentSessionSummary {
  outputPreview: string | null;
  attributes: Record<string, unknown>;
  models: string[];
  timeline: SessionTimelineEntry[];
  timelineTruncated: boolean;
}

export interface SessionPage {
  sessions: AgentSessionSummary[];
  nextCursor: string | null;
}

export interface UsageRow {
  key: string | null;
  label: string | null;
  sessions: number;
  llmCalls: number;
  usage: TokenUsage;
}

export interface UsageReport {
  groupBy: UsageDimension;
  since: string;
  before: string;
  totals: UsageRow;
  rows: UsageRow[];
}

export type ComponentKind = "model" | "tool" | "mcp_server" | "connector" | "skill" | "plugin" | "subagent" | "remote_agent";
export type DependencyStatus = "in_use" | "unused" | "undeclared" | "removed";

export interface DependencyNode {
  componentId: string;
  kind: ComponentKind;
  name: string;
  path: string;
  description: string | null;
  provider: string | null;
  status: DependencyStatus;
  declared: boolean;
  declaredScope: string | null;
  useCount: number;
  lastUsedAt: string | null;
  lastDeclaredAt: string | null;
  configChangedAt: string | null;
  details: { version?: string; transport?: string; locator?: string; attributes?: Record<string, unknown> };
  children: DependencyNode[];
}

export interface AgentInventory {
  agentId: string;
  summary: {
    components: number;
    byKind: Partial<Record<ComponentKind, number>>;
    byStatus: Partial<Record<DependencyStatus, number>>;
    lastDeclaredAt: string | null;
    lastUsedAt: string | null;
  };
  dependencies: DependencyNode[];
}

export interface CatalogEntry {
  id: string;
  kind: ComponentKind;
  name: string;
  path: string;
  parentId: string | null;
  depth: number;
  description: string | null;
  provider: string | null;
  agentCount: number;
  declaringAgents: number;
  useCount: number;
  firstSeenAt: string;
  lastUsedAt: string | null;
  configChangedAt: string | null;
}

export interface CatalogPage {
  components: CatalogEntry[];
  nextCursor: string | null;
}

export interface ComponentAgent {
  agentId: string;
  agentName: string;
  agentKind: string;
  status: DependencyStatus;
  declared: boolean;
  useCount: number;
  lastUsedAt: string | null;
  configChangedAt: string | null;
  details: DependencyNode["details"];
}

export interface ComponentDetail extends CatalogEntry {
  children: CatalogEntry[];
  agents: ComponentAgent[];
  agentsTruncated: boolean;
}

export interface AgentInventorySummary {
  agentId: string;
  topLevelByKind: Partial<Record<ComponentKind, number>>;
  byStatus: Partial<Record<DependencyStatus, number>>;
  lastDeclaredAt: string | null;
  lastUsedAt: string | null;
}
