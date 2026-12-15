export type Unit = { id: string; name: string; parent_id: string | null };
export type RoleGrant = { id: string; role: string; unit_id: string; descendants: boolean };
export type MemberGrant = { id: string; permission: string; scope: "company" | "team" | "own"; unit_id: string | null };
export type Member = { id: string; user_id: string; email: string; active: boolean; admin: boolean; grants: MemberGrant[]; summary: string };
export type Policy = { assignment_id: string; rule_id: string; name: string; version: number; unit_id: string | null; agent_id: string | null; user_id?: string | null; applies_to?: AppliesTo; mandatory: boolean; inherited: boolean };
export type AppliesTo = "all" | "agents" | "subscriptions";
export type Rule = { id: string; name: string; dsl_source: string; enabled: boolean; version: number; scope?: "company" | "team" | "own"; unit_id?: string | null; created_by?: string | null; can_edit?: boolean; can_delete?: boolean; can_assign?: boolean; from_aegis?: boolean };
export type RuleVersion = { version: number; dsl_source: string; created_at: string | null; created_by: string | null; created_by_email: string | null };
export type RuleChanges = { name?: string; dsl_source?: string; description?: string | null; category?: string };
export type Assignment = { id: string; rule_id: string; unit_id: string | null; agent_id: string | null; user_id: string | null; applies_to: AppliesTo; mandatory: boolean };
export type SubscriptionTool = "claude-code" | "codex";
export type SubscriptionStatus = "invited" | "active" | "disconnected" | "suspended" | "revoked";
export type Subscription = {
  id: string; tool: SubscriptionTool; tool_label: string; status: SubscriptionStatus; user_id: string; email: string;
  agent_id: string; unit_id: string; unit_name: string | null; created_at: string | null; connected_at: string | null;
  last_seen_at: string | null; last_event: string | null; disconnected_at: string | null; disconnect_reason: string | null;
  client: { hostname?: string; os?: string; os_user?: string; tool_version?: string; plugin_version?: string; account_email?: string; account_organization?: string };
  reminder_count: number; reminder_sent_at: string | null; invite_expires_at: string | null; policies?: Policy[];
};
export type SubscriptionPerson = { user_id: string; email: string; assistants: Subscription[] };
export type InstallStep = { where: "terminal" | "assistant"; text: string; note: string };
export type SubscriptionInvite = { subscription_id: string; user_id: string; email: string; tool: SubscriptionTool; code: string; steps: string[]; instructions: InstallStep[]; expires_at: string; emailed: boolean };
export type AssistantTool = { key: SubscriptionTool; label: string; available: boolean };
export type AdminEvent = { id: string; action: string; created_at: string; details: Record<string, unknown> };
export type ConstraintDiagnostic = { code: string; message: string; proposed?: { id: string; name: string }; existing?: { id: string; name: string }; witness?: Record<string, unknown> };
export class GovernanceError extends Error {
  constructor(message: string, public diagnostics: ConstraintDiagnostic[] = []) { super(message); }
}

export async function governanceRequest<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api/aegis/${path}`, {
    method, headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store"
  });
  const result = await response.json();
  if (!response.ok) throw new GovernanceError(typeof result.detail === "string" ? result.detail : "Unable to save changes", result.diagnostics ?? []);
  return result as T;
}

export const governanceApi = {
  units: (action = "unit.read") => governanceRequest<Unit[]>(`org-units?action=${action}`),
  members: () => governanceRequest<Member[]>("memberships"),
  rules: () => governanceRequest<Rule[]>("constraints"),
  ruleVersions: (id: string) => governanceRequest<RuleVersion[]>(`rules/${id}/versions`),
  updateRule: (id: string, changes: RuleChanges) => governanceRequest<Rule>(`rules/${id}`, "PATCH", changes),
  assignments: () => governanceRequest<Assignment[]>("rule-assignments"),
  audit: () => governanceRequest<AdminEvent[]>("administration/audit"),
  unitPolicies: (id: string) => governanceRequest<{ policies: Policy[] }>(`org-units/${id}/policies`),
  agentPolicies: (id: string) => governanceRequest<{ unit_id: string; owner_id: string; policies: Policy[] }>(`agents/${id}/policies`),
  access: (id: string) => governanceRequest<{ capabilities: string[] }>(`agents/${id}/effective-access`),
  subscriptions: () => governanceRequest<Subscription[]>("subscriptions"),
  subscription: (id: string) => governanceRequest<Subscription>(`subscriptions/${id}`),
  person: (userId: string) => governanceRequest<SubscriptionPerson>(`subscriptions/people/${userId}`),
  subscriptionTools: () => governanceRequest<AssistantTool[]>("subscriptions/tools"),
  subscriptionSettings: () => governanceRequest<{ failure_mode: "open" | "closed" }>("subscriptions/settings")
};

export type DirectoryProvider = "google" | "microsoft" | "scim" | "csv";
export type AccessSet = { grants: { permission: string; scope: "company" | "team" | "own"; unit_id: string | null }[] };
export type MappingRule = { field: "group" | "org_unit" | "department" | "email_domain" | "title"; value: string; access: AccessSet };
export type DirectorySettings = { auto_invite?: boolean; deprovision?: boolean; default_access?: AccessSet | null; rules?: MappingRule[] };
export type DirectoryConnection = {
  id: string; provider: DirectoryProvider; status: "active" | "error" | "disconnected"; external_tenant: string | null; display_name: string | null;
  settings: DirectorySettings; created_at: string | null; last_sync_at: string | null; last_sync_summary: Record<string, number>; last_error: string | null; people: number;
};
export type DirectoryProviders = {
  email: { configured: boolean; backend: "resend" | "smtp" | "console" | null };
  providers: Record<DirectoryProvider, { configured: boolean; redirect_uri: string | null }>;
  scim_base_url: string;
};
export type DirectoryPerson = {
  id: string; connection_id: string; provider: DirectoryProvider; email: string; name: string | null; status: "active" | "suspended" | "removed";
  department: string | null; title: string | null; org_unit_path: string | null; groups: string[];
  state: "member" | "suspended_member" | "invited" | "not_invited"; proposed_access: string | null; proposed_admin: boolean; invitation_id: string | null;
};
export type InvitationStatus = "sent" | "not_sent" | "delivery_failed" | "accepted" | "revoked" | "expired";
export type Invitation = {
  id: string; email: string; name: string | null; grants: AccessSet["grants"]; admin: boolean; source: string; status: InvitationStatus;
  expires_at: string; created_at: string | null; last_sent_at: string | null; send_count: number; delivery_error: string | null; link?: string;
};

export const directoryApi = {
  providers: () => governanceRequest<DirectoryProviders>("directory/providers"),
  connections: () => governanceRequest<DirectoryConnection[]>("directory/connections"),
  people: () => governanceRequest<DirectoryPerson[]>("directory/users"),
  invitations: () => governanceRequest<Invitation[]>("invitations"),
};
