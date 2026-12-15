"use client";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Copy, Mail, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { aegisApi } from "@/lib/api-client";
import {
  governanceApi,
  governanceRequest,
  type AppliesTo,
  type Subscription,
  type SubscriptionInvite,
  type SubscriptionTool,
  type Unit
} from "@/lib/governance-api";
import { inventoryApi } from "@/lib/inventory-api";
import { usePermissions } from "@/lib/permissions";
import { SUBSCRIPTION_STATUS as statusStyle, displayStatus, statusHint, type SubscriptionDisplayStatus } from "@/lib/subscription-status";
import { relativeTime } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { COMPONENT_KINDS } from "@/components/inventory/component-kind";
import type { AgentInventorySummary, ComponentKind } from "@/types/domain";

const tabs = ["People", "Invite", "Rules"] as const;

function seen(sub: Subscription) {
  if (sub.status === "invited") return sub.invite_expires_at ? `Code expires ${new Date(sub.invite_expires_at).toLocaleString()}` : "Invite code expired; send a reminder";
  if (sub.status === "disconnected") {
    const why = sub.disconnect_reason === "disconnected_by_user" ? "Disconnected by the person" : "No plugin activity";
    const reminders = sub.reminder_count ? ` · ${sub.reminder_count} reminder${sub.reminder_count > 1 ? "s" : ""} sent` : "";
    return `${why}${sub.last_seen_at ? `, last seen ${relativeTime(sub.last_seen_at)}` : ""}${reminders}`;
  }
  if (sub.status === "active" && sub.last_event === "connect") return `Code redeemed${sub.connected_at ? ` ${relativeTime(sub.connected_at)}` : ""}; no session yet`;
  return sub.last_seen_at ? `Last seen ${relativeTime(sub.last_seen_at)}` : "Never seen";
}

function StatusBadge({ sub }: { sub: Subscription }) {
  const status = displayStatus(sub);
  return <Badge variant={statusStyle[status].variant} title={statusHint(status)}>{statusStyle[status].label}</Badge>;
}

export default function SubscriptionsPage() {
  const cache = useQueryClient();
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const { data: access, isLoading } = usePermissions();
  const admin = Boolean(access?.can_view_subscriptions);
  const { data: subscriptions = [], error: listError, isFetching } = useQuery({ queryKey: ["subscriptions"], queryFn: governanceApi.subscriptions, enabled: admin, refetchInterval: 30000 });
  const { data: units = [] } = useQuery({ queryKey: ["governance", "units"], queryFn: () => governanceApi.units(), enabled: admin });
  const { data: members = [] } = useQuery({ queryKey: ["governance", "members"], queryFn: governanceApi.members, enabled: Boolean(access?.can_manage_subscriptions) });
  const { data: rules = [] } = useQuery({ queryKey: ["governance", "rules"], queryFn: governanceApi.rules, enabled: admin });
  const { data: assignments = [] } = useQuery({ queryKey: ["governance", "assignments"], queryFn: governanceApi.assignments, enabled: admin });
  const { data: tools = [] } = useQuery({ queryKey: ["subscriptions", "tools"], queryFn: governanceApi.subscriptionTools, enabled: admin });

  const [tab, setTab] = useState<typeof tabs[number]>("People");
  const router = useRouter();
  // Deep links such as /subscriptions?tab=Rules open a tab directly. Usage moved to
  // Sessions, next to agent sessions, so its old links land there.
  useEffect(() => {
    const requested = new URLSearchParams(window.location.search).get("tab");
    if (requested === "Usage") return router.replace("/sessions?view=assistants");
    if (requested === "Settings") return router.replace("/settings/coding-assistants");
    const match = tabs.find(t => t === requested);
    if (match) setTab(match);
  }, [router]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<string>("");
  const [filter, setFilter] = useState<SubscriptionDisplayStatus | "">("");
  const [tool, setTool] = useState<SubscriptionTool>("claude-code");
  const [people, setPeople] = useState<string[]>([]);
  const [inviteUnit, setInviteUnit] = useState("");
  const [sendEmail, setSendEmail] = useState(true);
  const [invites, setInvites] = useState<SubscriptionInvite[]>([]);
  const [ruleUnit, setRuleUnit] = useState("");
  const [ruleIds, setRuleIds] = useState<string[]>([]);
  const [detailRule, setDetailRule] = useState("");
  const [detailTarget, setDetailTarget] = useState<"person" | "subscription">("person");

  const agentIds = useMemo(() => subscriptions.map(s => s.agent_id).sort(), [subscriptions]);
  const { data: inventory } = useQuery({ queryKey: ["inventory", "agent-summaries", agentIds], queryFn: () => inventoryApi.agentSummaries(agentIds), enabled: admin && agentIds.length > 0 });

  const { data: detail } = useQuery({ queryKey: ["subscriptions", selected], queryFn: () => governanceApi.subscription(selected), enabled: admin && Boolean(selected) });

  function label(id: string) {
    const chain: string[] = []; const visited = new Set<string>(); let current: Unit | undefined = units.find(u => u.id === id);
    while (current && !visited.has(current.id)) { visited.add(current.id); chain.unshift(current.name); current = units.find(u => u.id === current?.parent_id); }
    return chain.join(" / ");
  }
  async function save(work: () => Promise<unknown>, success: string) {
    setBusy(true); setError(""); setMessage("");
    try { await work(); setMessage(success); await cache.invalidateQueries(); }
    catch (e) { setError(e instanceof Error ? e.message : "Unable to save changes"); }
    finally { setBusy(false); }
  }

  const counts = useMemo(() => {
    const result: Record<SubscriptionDisplayStatus, number> = { active: 0, waiting: 0, idle: 0, invited: 0, disconnected: 0, suspended: 0, revoked: 0 };
    subscriptions.forEach(s => { result[displayStatus(s)] += 1; });
    return result;
  }, [subscriptions]);
  const byTeam = useMemo(() => {
    const groups = new Map<string, Subscription[]>();
    subscriptions.filter(s => !filter || displayStatus(s) === filter).forEach(s => groups.set(s.unit_id, [...(groups.get(s.unit_id) ?? []), s]));
    return [...groups.entries()].sort(([a], [b]) => label(a).localeCompare(label(b)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [subscriptions, filter, units]);
  const subscriptionRules = assignments.filter(a => a.applies_to === "subscriptions" || a.user_id);

  if (isLoading) return <p>Loading subscriptions…</p>;
  if (!admin) return <div className="rounded-lg border p-6"><h1 className="text-xl font-semibold">Subscriptions are managed by IT</h1><p className="mt-2 text-muted-foreground">Your IT team connects company coding assistants and sends you a connection code.</p></div>;

  const selectedSub = subscriptions.find(s => s.id === selected);
  return <div className="space-y-6">
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <p className="text-sm text-primary">{me?.organizationName}</p>
        <h1 className="mt-1 text-2xl font-semibold">Subscriptions</h1>
        <p className="mt-1 max-w-2xl text-sm text-muted-foreground">Company-managed coding assistants. Invite people, see whether their Aegis plugin is connected, and choose the rules that apply to them. Separate from the agents your developers build.</p>
      </div>
      <Button variant="outline" size="sm" disabled={isFetching} onClick={() => void cache.invalidateQueries({ queryKey: ["subscriptions"] })}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>
    </div>
    <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
      {(["active", "waiting", "idle", "invited", "disconnected", "suspended"] as const).map(s => <button key={s} type="button" onClick={() => { setTab("People"); setFilter(filter === s ? "" : s); }} className={`rounded-lg border bg-card p-4 text-left transition-colors hover:bg-secondary/40 ${filter === s ? "border-primary" : ""}`}><p className="text-sm text-muted-foreground">{statusStyle[s].label}</p><p className="mt-1 text-2xl font-semibold">{counts[s]}</p></button>)}
    </div>
    <div className="flex flex-wrap items-center justify-between gap-3 border-b pb-3">
      <nav aria-label="Subscription sections" className="flex flex-wrap gap-2">{tabs.map(t => <Button key={t} variant={tab === t ? "default" : "ghost"} aria-current={tab === t ? "page" : undefined} onClick={() => { setTab(t); setMessage(""); setError(""); }}>{t}</Button>)}</nav>
      <Link href="/sessions?view=assistants" className="text-sm text-primary hover:underline">Assistant usage and sessions →</Link>
    </div>
    {(error || listError) && <p role="alert" className="text-destructive">{error || String(listError)}</p>}
    {message && <p role="status" className="rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm">{message}</p>}

    {tab === "People" && <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
      <Card>
        <CardHeader><CardTitle>By team</CardTitle><CardDescription>{filter ? `Showing ${statusStyle[filter].label.toLowerCase()} only. ` : ""}Connected means the plugin was heard from in the last hour; it reports when the assistant starts a session or makes a tool call. Redeeming a connect code alone shows as waiting for first session. Disabling or uninstalling the plugin can&apos;t be reported, so a quiet plugin shows as idle, and after 72 hours of silence as disconnected, when the person is emailed a new code. Sending aegis disconnect in the assistant disconnects it right away.</CardDescription></CardHeader>
        <CardContent className="space-y-6">
          {!subscriptions.length && <div className="rounded-lg border border-dashed p-6 text-sm"><p className="font-medium">No subscriptions yet</p><p className="mt-1 text-muted-foreground">Invite people to connect their Claude Code.</p><Button className="mt-4" onClick={() => setTab("Invite")}>Invite people</Button></div>}
          {byTeam.map(([unitId, subs]) => <section key={unitId} aria-label={label(unitId)}>
            <h2 className="hud-label mb-2">{label(unitId) || subs[0].unit_name}</h2>
            <ul className="divide-y rounded-lg border">
              {byPerson(subs).map(([userId, assistants]) => <li key={userId}>
                <div className="flex items-center justify-between gap-3 px-3 pt-3">
                  <span className="truncate font-medium">{assistants[0].email}</span>
                  <Link href={`/subscriptions/people/${userId}`} className="inline-flex shrink-0 items-center gap-1 text-xs text-primary hover:underline">Inventory<ChevronRight className="h-3.5 w-3.5" /></Link>
                </div>
                <ul className="px-1.5 pb-1.5 pt-1">
                  {assistants.map(s => <li key={s.id}>
                    <button type="button" onClick={() => setSelected(s.id)} aria-pressed={selected === s.id} className={`flex w-full flex-wrap items-center justify-between gap-3 rounded-md px-1.5 py-2 text-left hover:bg-secondary/40 ${selected === s.id ? "bg-secondary/60" : ""}`}>
                      <span className="min-w-0">
                        <span className="block text-sm">{s.tool_label}</span>
                        <span className="block text-xs text-muted-foreground">{s.client.hostname ? `${s.client.hostname} · ` : ""}{seen(s)}</span>
                        <InventoryCounts summary={inventory?.get(s.agent_id)} />
                      </span>
                      <StatusBadge sub={s} />
                    </button>
                  </li>)}
                </ul>
              </li>)}
            </ul>
          </section>)}
        </CardContent>
      </Card>
      <Card className="h-fit lg:sticky lg:top-20">
        {!selectedSub ? <CardContent className="p-6 text-sm text-muted-foreground">Select a person to see their connection, the rules that apply, and actions.</CardContent> : <>
          <CardHeader><CardTitle className="break-all">{selectedSub.email}</CardTitle><CardDescription>{selectedSub.tool_label} · {label(selectedSub.unit_id)}</CardDescription><Link href={`/subscriptions/people/${selectedSub.user_id}`} className="inline-flex items-center gap-1 pt-1 text-xs text-primary hover:underline">MCP servers, plugins, and skills<ChevronRight className="h-3.5 w-3.5" /></Link></CardHeader>
          <CardContent className="space-y-5 text-sm">
            <div className="flex items-center gap-2"><StatusBadge sub={selectedSub} /><span className="text-muted-foreground">{seen(selectedSub)}</span></div>
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
              {selectedSub.connected_at && <><dt className="text-muted-foreground">Connected</dt><dd>{new Date(selectedSub.connected_at).toLocaleString()}</dd></>}
              {selectedSub.client.hostname && <><dt className="text-muted-foreground">Machine</dt><dd className="break-all">{selectedSub.client.hostname}{selectedSub.client.os ? ` (${selectedSub.client.os})` : ""}</dd></>}
              {selectedSub.client.account_email && <><dt className="text-muted-foreground">Claude account</dt><dd className="break-all">{selectedSub.client.account_email}{selectedSub.client.account_organization ? ` · ${selectedSub.client.account_organization}` : ""}</dd></>}
              {selectedSub.client.plugin_version && <><dt className="text-muted-foreground">Plugin</dt><dd>{selectedSub.client.plugin_version}</dd></>}
            </dl>
            {selectedSub.client.account_email && selectedSub.client.account_email.toLowerCase() !== selectedSub.email.toLowerCase() && <p className="rounded-lg border border-warn/40 bg-warn/10 p-3 text-xs">The Claude account on this machine ({selectedSub.client.account_email}) differs from the invited person. They may be using a personal account. The machine reports this itself, so treat it as a hint rather than proof.</p>}
            <div>
              <p className="mb-2 font-medium">Rules that apply</p>
              {!detail?.policies?.length ? <p className="text-muted-foreground">No rules apply yet.</p> : <ul className="space-y-2">{detail.policies.map(p => {
                const source = p.agent_id ? "This subscription" : p.user_id ? "Assigned to this person" : `${p.unit_id ? label(p.unit_id) : "Team"}${p.applies_to === "subscriptions" ? " (subscriptions)" : ""}`;
                const removable = p.agent_id || p.user_id;
                return <li key={p.assignment_id} className="flex items-start justify-between gap-2 rounded-lg bg-secondary/30 p-2"><span><span className="block font-medium">{p.name}</span><span className="text-xs text-muted-foreground">{source}</span></span>{removable && <Button variant="ghost" size="sm" disabled={busy} onClick={() => void save(() => governanceRequest(`rule-assignments/${p.assignment_id}`, "DELETE"), "Rule removed")}>Remove</Button>}</li>;
              })}</ul>}
              <form className="mt-3 space-y-2" onSubmit={e => { e.preventDefault(); void save(async () => { await governanceRequest("rule-assignments", "POST", detailTarget === "person" ? { rule_id: detailRule, user_id: selectedSub.user_id } : { rule_id: detailRule, agent_id: selectedSub.agent_id }); setDetailRule(""); }, "Rule applied"); }}>
                <Label htmlFor="detail-rule">Add a rule</Label>
                <Select id="detail-rule" value={detailRule} onChange={e => setDetailRule(e.target.value)}><option value="">Choose a rule</option>{rules.filter(r => r.enabled).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</Select>
                <Select aria-label="Apply to" value={detailTarget} onChange={e => setDetailTarget(e.target.value as "person" | "subscription")}><option value="person">For all of this person&apos;s assistants</option><option value="subscription">For this {selectedSub.tool_label} only</option></Select>
                <Button size="sm" disabled={busy || !detailRule}>Apply rule</Button>
              </form>
            </div>
            <div className="flex flex-wrap gap-2 border-t pt-4">
              {["invited", "disconnected"].includes(selectedSub.status) && <Button size="sm" disabled={busy} onClick={() => void save(() => governanceRequest(`subscriptions/${selectedSub.id}/remind`, "POST"), `Email sent to ${selectedSub.email} with a new connection code`)}><Mail className="mr-2 h-4 w-4" />Email a new code</Button>}
              {["invited", "disconnected"].includes(selectedSub.status) && <Button size="sm" variant="outline" disabled={busy} onClick={() => void save(async () => { const r = await governanceRequest<{ invites: SubscriptionInvite[] }>("subscriptions/invites", "POST", { user_ids: [selectedSub.user_id], tool: selectedSub.tool, send_email: false }); setInvites(r.invites); setTab("Invite"); }, "New connection code created")}>Copy a new code</Button>}
              {["suspended", "revoked"].includes(selectedSub.status) ? <Button size="sm" variant="outline" disabled={busy} onClick={() => void save(() => governanceRequest(`subscriptions/${selectedSub.id}`, "PATCH", { status: "active" }), selectedSub.status === "revoked" ? "Reinstated. Send a new code so they can reconnect." : "Subscription resumed")}>{selectedSub.status === "revoked" ? "Reinstate" : "Resume"}</Button> : selectedSub.status !== "revoked" && <Button size="sm" variant="outline" disabled={busy} onClick={() => void save(() => governanceRequest(`subscriptions/${selectedSub.id}`, "PATCH", { status: "suspended" }), "Subscription suspended; tool calls are blocked until resumed")}>Suspend</Button>}
              {selectedSub.status !== "revoked" && <Button size="sm" variant="ghost" className="text-destructive" disabled={busy} onClick={() => { if (window.confirm(`Revoke ${selectedSub.email}'s ${selectedSub.tool_label}? Their key stops working immediately. To let them back in, reinstate the subscription and send a new code.`)) void save(() => governanceRequest(`subscriptions/${selectedSub.id}`, "PATCH", { status: "revoked" }), "Subscription revoked"); }}>Revoke</Button>}
            </div>
            <div><Label htmlFor="move-team">Team</Label><Select id="move-team" value={selectedSub.unit_id} disabled={busy} onChange={e => void save(() => governanceRequest(`subscriptions/${selectedSub.id}`, "PATCH", { unit_id: e.target.value }), "Team updated; team rules now follow the new team")}>{units.map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}</Select></div>
          </CardContent>
        </>}
      </Card>
    </div>}


    {tab === "Invite" && <div className="grid gap-5 lg:grid-cols-2">
      <Card>
        <CardHeader><CardTitle>Invite people</CardTitle><CardDescription>Each person gets a single-use code that expires in 48 hours. When they run it in their assistant, they appear here as connected.</CardDescription></CardHeader>
        <CardContent>
          <form className="space-y-4" onSubmit={e => { e.preventDefault(); void save(async () => { const r = await governanceRequest<{ invites: SubscriptionInvite[]; email_configured: boolean }>("subscriptions/invites", "POST", { user_ids: people, tool, unit_id: inviteUnit || undefined, send_email: sendEmail }); setInvites(r.invites); setPeople([]); }, sendEmail ? "Invitations created and emailed" : "Invitations created. Share each code with its person."); }}>
            <fieldset><legend className="mb-2 text-sm font-medium">Assistant</legend><div className="flex flex-wrap gap-2">{tools.filter(t => t.available).map(t => <label key={t.key} className="flex items-center gap-2 rounded-lg border p-3 text-sm"><input type="radio" name="tool" value={t.key} checked={tool === t.key} onChange={() => setTool(t.key)} />{t.label}</label>)}</div></fieldset>
            <fieldset><legend className="mb-2 text-sm font-medium">People</legend>
              <div className="max-h-72 space-y-1 overflow-auto rounded-lg border p-2">{members.filter(m => m.active).map(m => {
                const existing = subscriptions.find(s => s.user_id === m.user_id && s.tool === tool);
                return <label key={m.id} className="flex items-center justify-between gap-3 rounded p-2 text-sm hover:bg-secondary/40"><span className="flex items-center gap-2"><input type="checkbox" checked={people.includes(m.user_id)} disabled={existing?.status === "suspended" || existing?.status === "revoked"} onChange={e => setPeople(e.target.checked ? [...people, m.user_id] : people.filter(p => p !== m.user_id))} />{m.email}</span>{existing && <Badge variant={statusStyle[existing.status].variant}>{statusStyle[existing.status].label}</Badge>}</label>;
              })}</div>
              <p className="mt-2 text-xs text-muted-foreground">Inviting someone who is already connected issues a new code, for example for a new laptop. Their previous key stops working when the new code is used.</p>
            </fieldset>
            <div><Label htmlFor="invite-team">Team</Label><Select id="invite-team" value={inviteUnit} onChange={e => setInviteUnit(e.target.value)}><option value="">Their current team (from their role)</option>{units.map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}</Select></div>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={sendEmail} onChange={e => setSendEmail(e.target.checked)} />Email each person their code and install steps</label>
            <Button disabled={busy || !people.length}>Create {people.length || ""} invitation{people.length === 1 ? "" : "s"}</Button>
          </form>
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle>Install steps</CardTitle><CardDescription>What each person runs to connect. Codes are shown once.</CardDescription></CardHeader>
        <CardContent className="space-y-4">
          {!invites.length && <p className="text-sm text-muted-foreground">Create invitations to see each person&apos;s steps here.</p>}
          {invites.map(i => {
            const label = tools.find(t => t.key === i.tool)?.label ?? i.tool;
            // Each command on its own line, exactly as the email has it, so a copied line runs as-is.
            const heading = (step: { where: string; note: string }) => `${step.where === "terminal" ? "In your terminal, run" : `In ${label}, send`}${step.note ? ` (${step.note})` : ""}:`;
            const text = i.instructions.map((step, n) => `${n + 1}. ${heading(step)}\n${step.text}`).join("\n\n");
            return <div key={i.subscription_id} className="space-y-2 rounded-lg border p-3"><div className="flex items-center justify-between gap-2"><p className="font-medium break-all">{i.email} · {label}</p>{i.emailed ? <Badge variant="success">Emailed</Badge> : <Badge variant="secondary">Not emailed</Badge>}</div><ol className="space-y-2 text-xs">{i.instructions.map((step, n) => <li key={n}><p className="text-muted-foreground">{n + 1}. {heading(step)}</p><code className="mt-1 block overflow-auto rounded bg-secondary/40 p-2">{step.text}</code></li>)}</ol><div className="flex items-center justify-between gap-2 text-xs text-muted-foreground"><span>Expires {new Date(i.expires_at).toLocaleString()}</span><Button size="sm" variant="outline" onClick={() => { void navigator.clipboard.writeText(text); setMessage(`Copied steps for ${i.email}`); }}><Copy className="mr-2 h-4 w-4" />Copy</Button></div></div>;
          })}
        </CardContent>
      </Card>
    </div>}

    {tab === "Rules" && <div className="space-y-5">
      <Card>
        <CardHeader><CardTitle>Apply rules to a team&apos;s subscriptions</CardTitle><CardDescription>Applies to everyone&apos;s coding assistants in the team and its child teams, now and in future. The team&apos;s custom agents aren&apos;t affected. Rules for a single person are set from the People tab.</CardDescription></CardHeader>
        <CardContent className="space-y-4">
          <div><Label htmlFor="rule-team">Team</Label><Select id="rule-team" value={ruleUnit} onChange={e => setRuleUnit(e.target.value)}><option value="">Choose a team</option>{units.map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}</Select></div>
          <fieldset className="space-y-2"><legend className="mb-2 text-sm font-medium">Rules</legend>{!rules.some(r => r.enabled) && <p className="text-sm text-muted-foreground">No published rules yet.</p>}{rules.filter(r => r.enabled).map(r => <label key={r.id} className="flex gap-3 rounded-lg border p-3 text-sm"><input type="checkbox" checked={ruleIds.includes(r.id)} onChange={e => setRuleIds(e.target.checked ? [...ruleIds, r.id] : ruleIds.filter(id => id !== r.id))} />{r.name}</label>)}</fieldset>
          <div className="flex flex-wrap gap-3"><Button disabled={busy || !ruleUnit || !ruleIds.length} onClick={() => void save(async () => { for (const rule_id of ruleIds) await governanceRequest("rule-assignments", "POST", { rule_id, unit_id: ruleUnit, applies_to: "subscriptions" as AppliesTo }); setRuleIds([]); }, "Rules applied to the team's subscriptions")}>Apply to subscriptions</Button><Button asChild variant="outline"><Link href="/rules">Create or edit rules</Link></Button></div>
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle>Subscription rule assignments</CardTitle><CardDescription>Team rules that apply to both agents and subscriptions are listed under Organization → Rules.</CardDescription></CardHeader>
        <CardContent className="divide-y">
          {!subscriptionRules.length && <p className="text-sm text-muted-foreground">No subscription-specific assignments yet.</p>}
          {subscriptionRules.map(a => <div key={a.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm"><div><p className="font-medium">{rules.find(r => r.id === a.rule_id)?.name ?? "Rule"}</p><p className="text-muted-foreground">{a.user_id ? members.find(m => m.user_id === a.user_id)?.email ?? "Person" : a.unit_id ? `${label(a.unit_id)} · subscriptions` : ""}</p></div><Button variant="outline" size="sm" disabled={busy} onClick={() => void save(() => governanceRequest(`rule-assignments/${a.id}`, "DELETE"), "Rule assignment removed")}>Remove</Button></div>)}
        </CardContent>
      </Card>
    </div>}

  </div>;
}

function byPerson(subs: Subscription[]): [string, Subscription[]][] {
  const people = new Map<string, Subscription[]>();
  subs.forEach(s => people.set(s.user_id, [...(people.get(s.user_id) ?? []), s]));
  return [...people.entries()].sort(([, a], [, b]) => a[0].email.localeCompare(b[0].email));
}

const COUNTED_KINDS: ComponentKind[] = ["mcp_server", "connector", "plugin", "skill"];

/** "6 MCP servers · 12 plugins · 2 undeclared": what an assistant reaches, at a glance. */
function InventoryCounts({ summary }: { summary?: AgentInventorySummary }) {
  if (!summary) return null;
  const parts = COUNTED_KINDS.filter(k => summary.topLevelByKind[k]).map(k => `${summary.topLevelByKind[k]} ${COMPONENT_KINDS[k].plural.toLowerCase()}`);
  const undeclared = summary.byStatus.undeclared ?? 0;
  if (!parts.length && !undeclared) return null;
  return <span className="mt-1 block text-xs">
    <span className="text-muted-foreground">{parts.join(" · ")}</span>
    {undeclared ? <span className="text-warn">{parts.length ? " · " : ""}{undeclared} undeclared in use</span> : null}
  </span>;
}
