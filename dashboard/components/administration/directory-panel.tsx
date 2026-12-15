"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
  directoryApi, governanceRequest,
  type DirectoryConnection, type DirectoryPerson, type DirectoryProvider, type DirectorySettings, type Invitation, type MappingRule, type Unit
} from "@/lib/governance-api";
import { AccessEditor, describeAccess } from "@/components/access/access-editor";
import { type GrantSpec, usePermissionCatalog } from "@/lib/permissions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

const PROVIDERS: { key: DirectoryProvider; name: string; blurb: string }[] = [
  { key: "google", name: "Google Workspace", blurb: "Sign in as a Workspace admin. People, groups, and org units sync automatically." },
  { key: "microsoft", name: "Microsoft 365", blurb: "A Global Administrator approves Aegis for your Entra ID tenant. People and groups sync automatically." },
  { key: "scim", name: "SCIM (Okta, JumpCloud, OneLogin…)", blurb: "Your identity provider pushes people and groups to Aegis as they change." },
  { key: "csv", name: "CSV upload", blurb: "For Zoho, Fastmail, Proton, or self-hosted mail: upload a list of people." },
];
const FIELD_LABELS: Record<MappingRule["field"], string> = { group: "Group", org_unit: "Org unit path", department: "Department", email_domain: "Email domain", title: "Job title" };
const STATE_LABELS: Record<DirectoryPerson["state"], string> = { member: "Member", suspended_member: "Suspended", invited: "Invited", not_invited: "Not invited" };
const INVITE_STATUS: Record<Invitation["status"], { text: string; variant: "success" | "warning" | "destructive" | "secondary" }> = {
  sent: { text: "Emailed", variant: "success" }, not_sent: { text: "Not emailed", variant: "warning" }, delivery_failed: { text: "Email failed", variant: "destructive" },
  accepted: { text: "Accepted", variant: "success" }, revoked: { text: "Revoked", variant: "secondary" }, expired: { text: "Expired", variant: "secondary" },
};

type Props = { units: Unit[]; canGrantAdmin: boolean; label: (unitId: string) => string };

export function DirectoryPanel({ units, canGrantAdmin, label }: Props) {
  const cache = useQueryClient();
  const { data: providers } = useQuery({ queryKey: ["directory", "providers"], queryFn: directoryApi.providers });
  const { data: connections = [] } = useQuery({ queryKey: ["directory", "connections"], queryFn: directoryApi.connections });
  const { data: people = [] } = useQuery({ queryKey: ["directory", "people"], queryFn: directoryApi.people });
  const { data: invitations = [] } = useQuery({ queryKey: ["directory", "invitations"], queryFn: directoryApi.invitations });
  const [busy, setBusy] = useState(false); const [error, setError] = useState(""); const [message, setMessage] = useState("");
  const [secret, setSecret] = useState<{ token: string; base: string } | null>(null);
  const [csv, setCsv] = useState(""); const [csvInvite, setCsvInvite] = useState(true); const [csvErrors, setCsvErrors] = useState<{ row: number; error: string }[]>([]);
  const [links, setLinks] = useState<Record<string, string>>({});
  const { data: catalog = [] } = usePermissionCatalog();

  async function run<T>(work: () => Promise<T>, success: (result: T) => string) {
    setBusy(true); setError(""); setMessage("");
    try { const result = await work(); setMessage(success(result)); await cache.invalidateQueries({ queryKey: ["directory"] }); await cache.invalidateQueries({ queryKey: ["governance"] }); }
    catch (e) { setError(e instanceof Error ? e.message : "Something went wrong"); }
    finally { setBusy(false); }
  }
  async function connect(provider: DirectoryProvider) {
    if (provider === "google" || provider === "microsoft") {
      setBusy(true); setError("");
      try { const { authorize_url } = await governanceRequest<{ authorize_url: string }>(`directory/${provider}/connect`, "POST"); window.location.assign(authorize_url); }
      catch (e) { setError(e instanceof Error ? e.message : "Unable to start connecting"); setBusy(false); }
    } else if (provider === "scim") {
      await run(async () => { const r = await governanceRequest<{ token: string; scim_base_url: string }>("directory/scim", "POST", { display_name: "SCIM" }); setSecret({ token: r.token, base: r.scim_base_url }); }, () => "SCIM connection created. Copy the token now; it won't be shown again.");
    }
  }
  const summaryText = (s: Record<string, number>) => Object.entries(s).filter(([, v]) => v).map(([k, v]) => `${v} ${k.replaceAll("_", " ")}`).join(" · ");

  return <div className="space-y-5">
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {message && <p role="status" className="rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm">{message}</p>}
    {providers && !providers.email.configured && <p className="rounded-lg border border-warn/40 bg-warn/10 p-4 text-sm">Email delivery isn&apos;t configured, so invitations can&apos;t be emailed. Set <code>RESEND_API_KEY</code> (or SMTP) on the API. You can still copy invitation links.</p>}
    {providers?.email.backend === "console" && <p className="rounded-lg border border-warn/40 bg-warn/10 p-4 text-sm">Development mode: invitation emails are written to the API log instead of being delivered.</p>}

    <Card><CardHeader><CardTitle>Connect a directory</CardTitle><CardDescription>Bring people in from where your organization already manages them, then choose what access they get.</CardDescription></CardHeader>
      <CardContent className="grid gap-4 md:grid-cols-2">{PROVIDERS.map(p => { const info = providers?.providers[p.key]; const live = connections.find(c => c.provider === p.key);
        if (p.key === "microsoft" && !live && !info?.configured) return null;
        return <div key={p.key} className="flex flex-col gap-3 rounded-lg border p-4"><div className="flex items-center justify-between gap-2"><p className="font-medium">{p.name}</p>{live && <Badge variant={live.status === "error" ? "destructive" : "success"}>{live.status === "error" ? "Needs attention" : "Connected"}</Badge>}</div>
          <p className="text-sm text-muted-foreground">{p.blurb}</p>
          {info && !info.configured && <p className="text-xs text-muted-foreground">Not set up on this server. Register an OAuth app with redirect URI <code className="break-all">{info.redirect_uri}</code> and set <code>AEGIS_{p.key.toUpperCase()}_CLIENT_ID</code>/<code>_CLIENT_SECRET</code>.</p>}
          {p.key !== "csv" && (<Button className="mt-auto self-start" variant={live ? "outline" : "default"} disabled={busy || !info?.configured} onClick={() => void connect(p.key)}>{live ? (p.key === "scim" ? "Add another SCIM connection" : "Reconnect") : "Connect"}</Button>)}
        </div>; })}</CardContent></Card>

    {secret && <Card><CardHeader><CardTitle>SCIM credentials</CardTitle><CardDescription>Paste these into your identity provider&apos;s SCIM provisioning settings. The token is shown once.</CardDescription></CardHeader><CardContent className="space-y-3">
      {[["SCIM base URL", secret.base], ["Bearer token", secret.token]].map(([name, value]) => <div key={name}><Label>{name}</Label><div className="mt-1 flex gap-2"><Input readOnly value={value} aria-label={name} /><Button variant="outline" onClick={() => void navigator.clipboard.writeText(value)}>Copy</Button></div></div>)}
      <Button variant="ghost" onClick={() => setSecret(null)}>I&apos;ve saved it</Button></CardContent></Card>}

    <Card><CardHeader><CardTitle>Upload a CSV</CardTitle><CardDescription>Columns: <code>email</code> (required), <code>name</code>, <code>department</code>, <code>title</code>, <code>groups</code> (separated by ;), and <code>admin</code> (yes/no). Everyone who isn&apos;t an admin gets access from the CSV directory&apos;s access rules, which can match department, title, or groups.</CardDescription></CardHeader><CardContent className="space-y-3">
      <Input type="file" accept=".csv,text/csv" aria-label="CSV file" onChange={async e => { const file = e.target.files?.[0]; if (file) setCsv(await file.text()); }} />
      <Textarea aria-label="CSV contents" placeholder={"email,name,department,admin\nana@company.com,Ana Ruiz,Engineering,no"} value={csv} onChange={e => setCsv(e.target.value)} className="font-mono text-xs" />
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={csvInvite} onChange={e => setCsvInvite(e.target.checked)} />Email invitations now</label>
      <Button disabled={busy || csv.trim().length < 5} onClick={() => void run(async () => { const r = await governanceRequest<{ summary: Record<string, number>; errors: { row: number; error: string }[] }>("directory/csv/import", "POST", { csv, invite: csvInvite }); setCsvErrors(r.errors); setCsv(""); return r; }, r => `Imported: ${summaryText(r.summary) || "no changes"}`)}>Import</Button>
      {csvErrors.length > 0 && <ul className="space-y-1 text-sm text-destructive">{csvErrors.map(e => <li key={e.row}>Row {e.row}: {e.error}</li>)}</ul>}
    </CardContent></Card>

    {connections.map(c => <ConnectionCard key={c.id} connection={c} units={units} canGrantAdmin={canGrantAdmin} label={label} busy={busy} summaryText={summaryText}
      onSync={() => run(() => governanceRequest<{ ok: boolean; error?: string; summary?: Record<string, number> }>(`directory/connections/${c.id}/sync`, "POST"), r => { if (!r.ok) throw new Error(r.error); return `Synced: ${summaryText(r.summary ?? {}) || "no changes"}`; })}
      onSave={settings => run(() => governanceRequest(`directory/connections/${c.id}`, "PATCH", settings), () => "Directory settings saved. Run a sync to apply them.")}
      onRotate={() => run(async () => { const r = await governanceRequest<{ token: string }>(`directory/connections/${c.id}/rotate-token`, "POST"); setSecret({ token: r.token, base: providers?.scim_base_url ?? "" }); }, () => "New SCIM token issued. The previous token no longer works.")}
      onDisconnect={() => { if (window.confirm("Disconnect this directory? Members keep their access; synced people and credentials are removed.")) void run(() => governanceRequest(`directory/connections/${c.id}`, "DELETE"), () => "Directory disconnected"); }} />)}

    {people.length > 0 && <PeopleCard people={people} units={units} canGrantAdmin={canGrantAdmin} label={label} busy={busy}
      onInvite={(ids, grants) => run(() => governanceRequest<{ summary: Record<string, number> }>("directory/users/invite", "POST", { ids, ...(grants ? { grants } : {}) }), r => `Invitations: ${summaryText(r.summary)}`)} />}

    <Card><CardHeader><CardTitle>Pending invitations</CardTitle><CardDescription>Resending issues a fresh link and stops the old one working.</CardDescription></CardHeader><CardContent className="divide-y">
      {!invitations.length && <p className="text-sm text-muted-foreground">No pending invitations.</p>}
      {invitations.map(i => { const status = INVITE_STATUS[i.status]; return <div key={i.id} className="space-y-2 py-3 text-sm"><div className="flex flex-wrap items-center justify-between gap-3"><div><p className="font-medium">{i.name ? `${i.name} · ` : ""}{i.email}</p><p className="text-muted-foreground">{describeAccess(i.grants, catalog, label)} · via {i.source} · expires {new Date(i.expires_at).toLocaleDateString()}</p>{i.delivery_error && <p className="text-destructive">{i.delivery_error}</p>}</div>
        <div className="flex items-center gap-2"><Badge variant={status.variant}>{status.text}</Badge><Button size="sm" variant="outline" disabled={busy} onClick={() => void run(async () => { const r = await governanceRequest<Invitation>(`invitations/${i.id}/resend`, "POST"); if (r.link) setLinks(l => ({ ...l, [r.email]: r.link! })); return r; }, r => r.status === "sent" ? `Invitation re-sent to ${r.email}` : `New link created for ${r.email}; email wasn't delivered`)}>Resend</Button><Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(() => governanceRequest(`invitations/${i.id}`, "DELETE"), () => "Invitation revoked")}>Revoke</Button></div></div>
        {links[i.email] && <div className="flex gap-2"><Input readOnly value={links[i.email]} aria-label={`Invitation link for ${i.email}`} /><Button size="sm" variant="outline" onClick={() => void navigator.clipboard.writeText(links[i.email])}>Copy link</Button></div>}</div>; })}
    </CardContent></Card>
  </div>;
}

function ConnectionCard({ connection: c, units, canGrantAdmin, label, busy, summaryText, onSync, onSave, onRotate, onDisconnect }: {
  connection: DirectoryConnection; units: Unit[]; canGrantAdmin: boolean; label: (id: string) => string; busy: boolean; summaryText: (s: Record<string, number>) => string;
  onSync: () => void; onSave: (s: DirectorySettings & { default_access_none?: boolean }) => void; onRotate: () => void; onDisconnect: () => void;
}) {
  const { data: catalog = [] } = usePermissionCatalog();
  const [draft, setDraft] = useState<DirectorySettings>(c.settings);
  const [open, setOpen] = useState<number | "default" | null>(null);
  const rules = draft.rules ?? [];
  const setRule = (index: number, patch: Partial<MappingRule>) => setDraft(d => ({ ...d, rules: rules.map((r, i) => i === index ? { ...r, ...patch } : r) }));
  const name = PROVIDERS.find(p => p.key === c.provider)?.name ?? c.provider;
  const editor = (grants: GrantSpec[], onChange: (g: GrantSpec[]) => void, id: string) => <AccessEditor idPrefix={id} value={grants} onChange={onChange} units={units} label={label} canGrantAdmin={canGrantAdmin} disabled={busy} />;
  return <Card><CardHeader><div className="flex flex-wrap items-start justify-between gap-3"><div><CardTitle>{name}{c.display_name && c.display_name !== name ? ` · ${c.display_name}` : ""}</CardTitle>
    <CardDescription>{c.people} people · {c.last_sync_at ? `last synced ${new Date(c.last_sync_at).toLocaleString()}` : "not synced yet"}{Object.keys(c.last_sync_summary).length ? ` · ${summaryText(c.last_sync_summary)}` : ""}</CardDescription>
    {c.last_error && <p role="alert" className="mt-2 text-sm text-destructive">{c.last_error}</p>}</div>
    <div className="flex flex-wrap gap-2"><Button size="sm" disabled={busy} onClick={onSync}>{c.provider === "google" || c.provider === "microsoft" ? "Sync now" : "Apply access rules"}</Button>{c.provider === "scim" && <Button size="sm" variant="outline" disabled={busy} onClick={onRotate}>New token</Button>}<Button size="sm" variant="ghost" disabled={busy} onClick={onDisconnect}>Disconnect</Button></div></div></CardHeader>
    <CardContent className="space-y-4">
      <div className="grid gap-3 md:grid-cols-2">
        <label className="flex gap-3 rounded-lg border p-3 text-sm"><input type="checkbox" checked={Boolean(draft.auto_invite)} onChange={e => setDraft({ ...draft, auto_invite: e.target.checked })} /><span><span className="font-medium">Invite people automatically</span><span className="block text-muted-foreground">Email new people from this directory an invitation when they appear.</span></span></label>
        <label className="flex gap-3 rounded-lg border p-3 text-sm"><input type="checkbox" checked={Boolean(draft.deprovision)} onChange={e => setDraft({ ...draft, deprovision: e.target.checked })} /><span><span className="font-medium">Suspend people who leave</span><span className="block text-muted-foreground">Suspend AEGIS access when someone is suspended or removed in the directory. Admins are never suspended automatically.</span></span></label>
      </div>
      <div><p className="text-sm font-medium">Access rules</p><p className="text-sm text-muted-foreground">The first matching rule decides what someone can do.</p>
        <div className="mt-3 space-y-2">{rules.map((r, i) => <div key={i} className="space-y-2 rounded-lg border p-3">
          <div className="grid gap-2 sm:grid-cols-[10rem_1fr_auto_auto] sm:items-center">
            <Select aria-label="Match on" value={r.field} onChange={e => setRule(i, { field: e.target.value as MappingRule["field"] })}>{Object.entries(FIELD_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
            <Input aria-label="Value" placeholder={r.field === "group" ? "engineering@company.com" : r.field === "org_unit" ? "/Engineering" : "Value"} value={r.value} onChange={e => setRule(i, { value: e.target.value })} />
            <Button variant="outline" size="sm" onClick={() => setOpen(open === i ? null : i)}>{open === i ? "Done" : "Edit access"}</Button>
            <Button variant="ghost" size="sm" onClick={() => setDraft(d => ({ ...d, rules: rules.filter((_, j) => j !== i) }))}>Remove</Button>
          </div>
          <p className="text-xs text-muted-foreground">Gets: {describeAccess(r.access.grants, catalog, label)}</p>
          {open === i && editor(r.access.grants, g => setRule(i, { access: { grants: g } }), `rule-${c.id}-${i}`)}
        </div>)}
          <Button variant="outline" size="sm" onClick={() => { setDraft(d => ({ ...d, rules: [...rules, { field: c.provider === "google" ? "group" : "department", value: "", access: { grants: [{ permission: "rules.view", scope: "company", unit_id: null }] } }] })); setOpen(rules.length); }}>Add access rule</Button></div></div>
      <div className="space-y-2 rounded-lg border p-3">
        <div className="flex flex-wrap items-center justify-between gap-3"><div><p className="text-sm font-medium">Everyone else</p><p className="text-xs text-muted-foreground">{draft.default_access ? `Gets: ${describeAccess(draft.default_access.grants, catalog, label)}` : "Not invited"}</p></div>
          <div className="flex gap-2"><label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!draft.default_access} onChange={e => setDraft({ ...draft, default_access: e.target.checked ? null : { grants: [{ permission: "rules.view", scope: "company", unit_id: null }] } })} />Don&apos;t invite</label>
            {draft.default_access && <Button variant="outline" size="sm" onClick={() => setOpen(open === "default" ? null : "default")}>{open === "default" ? "Done" : "Edit access"}</Button>}</div></div>
        {open === "default" && draft.default_access && editor(draft.default_access.grants, g => setDraft({ ...draft, default_access: { grants: g } }), `default-${c.id}`)}
      </div>
      <Button disabled={busy || rules.some(r => !r.value.trim() || !r.access.grants.length) || Boolean(draft.default_access && !draft.default_access.grants.length)} onClick={() => onSave({ auto_invite: draft.auto_invite, deprovision: draft.deprovision, rules: rules.map(r => ({ ...r, value: r.value.trim() })), ...(draft.default_access ? { default_access: draft.default_access } : { default_access_none: true }) })}>Save access rules</Button>
    </CardContent></Card>;
}

function PeopleCard({ people, units, canGrantAdmin, label, busy, onInvite }: {
  people: DirectoryPerson[]; units: Unit[]; canGrantAdmin: boolean; label: (id: string) => string; busy: boolean; onInvite: (ids: string[], grants: GrantSpec[] | null) => void;
}) {
  const [filter, setFilter] = useState<"all" | DirectoryPerson["state"]>("not_invited"); const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string[]>([]); const [custom, setCustom] = useState(false); const [grants, setGrants] = useState<GrantSpec[]>([{ permission: "rules.view", scope: "company", unit_id: null }]);
  const shown = useMemo(() => people.filter(p => (filter === "all" || p.state === filter) && (!query || `${p.email} ${p.name ?? ""} ${p.department ?? ""} ${p.groups.join(" ")}`.toLowerCase().includes(query.toLowerCase()))), [people, filter, query]);
  const invitable = shown.filter(p => p.state === "not_invited" && p.status === "active");
  return <Card><CardHeader><CardTitle>People in your directories</CardTitle><CardDescription>Choose people to invite now. They get the access their directory&apos;s rules give them, unless you choose access for this invitation.</CardDescription></CardHeader><CardContent className="space-y-4">
    <div className="flex flex-wrap gap-3"><Input className="max-w-xs" placeholder="Search name, email, group" aria-label="Search people" value={query} onChange={e => setQuery(e.target.value)} />
      <Select className="max-w-[12rem]" aria-label="Filter" value={filter} onChange={e => { setFilter(e.target.value as typeof filter); setSelected([]); }}><option value="not_invited">Not invited</option><option value="invited">Invited</option><option value="member">Members</option><option value="suspended_member">Suspended</option><option value="all">Everyone</option></Select></div>
    <div className="max-h-[28rem] overflow-auto rounded-lg border"><table className="w-full text-left text-sm"><thead className="sticky top-0 bg-card"><tr className="border-b"><th className="p-2"><input type="checkbox" aria-label="Select all" checked={invitable.length > 0 && invitable.every(p => selected.includes(p.id))} onChange={e => setSelected(e.target.checked ? invitable.map(p => p.id) : [])} /></th><th>Person</th><th>Directory details</th><th>Would get</th><th className="pr-2">Status</th></tr></thead>
      <tbody>{shown.map(p => <tr key={p.id} className="border-b last:border-0 align-top"><td className="p-2"><input type="checkbox" aria-label={`Select ${p.email}`} disabled={p.state !== "not_invited" || p.status !== "active"} checked={selected.includes(p.id)} onChange={e => setSelected(e.target.checked ? [...selected, p.id] : selected.filter(id => id !== p.id))} /></td>
        <td className="py-2"><p className="font-medium">{p.name ?? p.email}</p><p className="text-xs text-muted-foreground">{p.email} · {p.provider}</p></td>
        <td className="py-2 text-xs text-muted-foreground">{[p.department, p.title, p.org_unit_path].filter(Boolean).join(" · ")}{p.groups.length > 0 && <span className="block">{p.groups.join(", ")}</span>}</td>
        <td className="max-w-[16rem] py-2 text-xs">{p.proposed_access ?? <span className="text-muted-foreground">Not invited</span>}</td>
        <td className="py-2 pr-2"><Badge variant={p.state === "member" ? "success" : p.state === "invited" ? "default" : "secondary"}>{p.status !== "active" ? p.status : STATE_LABELS[p.state]}</Badge></td></tr>)}
        {!shown.length && <tr><td colSpan={5} className="p-4 text-muted-foreground">Nobody matches.</td></tr>}</tbody></table></div>
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={custom} onChange={e => setCustom(e.target.checked)} />Choose access for this invitation instead of using the access rules</label>
    {custom && <AccessEditor idPrefix="directory-invite" value={grants} onChange={setGrants} units={units} label={label} canGrantAdmin={canGrantAdmin} disabled={busy} />}
    <Button disabled={busy || !selected.length || (custom && !grants.length)} onClick={() => { onInvite(selected, custom ? grants : null); setSelected([]); }}>Invite {selected.length || ""} selected</Button>
  </CardContent></Card>;
}
