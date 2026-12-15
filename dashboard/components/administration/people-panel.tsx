"use client";
import { useState } from "react";
import { AccessEditor } from "@/components/access/access-editor";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { governanceRequest, type Member, type Unit } from "@/lib/governance-api";
import type { GrantSpec } from "@/lib/permissions";

const STARTER: GrantSpec[] = [{ permission: "rules.view", scope: "company", unit_id: null }];

type Props = {
  units: Unit[];
  label: (unitId: string) => string;
  members: Member[];
  meId?: string;
  canGrantAdmin: boolean;
  busy: boolean;
  save: (work: () => Promise<unknown>, success: string) => Promise<void>;
};

export function PeoplePanel({ units, label, members, meId, canGrantAdmin, busy, save }: Props) {
  const [email, setEmail] = useState(""); const [name, setName] = useState("");
  const [grants, setGrants] = useState<GrantSpec[]>(STARTER); const [link, setLink] = useState("");
  const [editing, setEditing] = useState<string | null>(null); const [draft, setDraft] = useState<GrantSpec[]>([]);
  const [query, setQuery] = useState("");
  const shown = members.filter(m => !query || m.email.toLowerCase().includes(query.toLowerCase()));

  return <div className="space-y-5">
    <Card>
      <CardHeader><CardTitle>Invite someone</CardTitle><CardDescription>Choose exactly what they can do. You can change it any time. Invitations are emailed and expire in 7 days.</CardDescription></CardHeader>
      <CardContent>
        <form className="space-y-5" onSubmit={e => { e.preventDefault(); void save(async () => {
          const result = await governanceRequest<{ token: string; emailed: boolean; delivery_error: string | null }>("invitations", "POST", { email, name: name || undefined, grants });
          setLink(`${window.location.origin}/invite#${result.token}`);
          if (!result.emailed) throw new Error(`Invitation created, but the email wasn't sent${result.delivery_error ? `: ${result.delivery_error}` : ""}. Share the link below instead.`);
          setEmail(""); setName(""); setGrants(STARTER);
        }, `Invitation emailed to ${email}.`); }}>
          <div className="grid gap-4 md:grid-cols-2">
            <div><Label htmlFor="invite-email">Work email <span className="text-destructive" aria-hidden>*</span></Label><Input id="invite-email" type="email" placeholder="name@company.com" value={email} onChange={e => setEmail(e.target.value)} required /></div>
            <div><Label htmlFor="invite-name">Name</Label><Input id="invite-name" placeholder="Optional" value={name} onChange={e => setName(e.target.value)} /></div>
          </div>
          <AccessEditor idPrefix="invite" value={grants} onChange={setGrants} units={units} label={label} canGrantAdmin={canGrantAdmin} disabled={busy} />
          <Button disabled={busy || !email || !grants.length}>Send invitation</Button>
        </form>
        {link && <div className="mt-4 flex gap-3"><Input aria-label="Invitation link" readOnly value={link} /><Button type="button" variant="outline" onClick={() => void navigator.clipboard.writeText(link)}>Copy link</Button></div>}
      </CardContent>
    </Card>

    <Card>
      <CardHeader><CardTitle>People</CardTitle><CardDescription>Everyone in the organization and what they can do.</CardDescription></CardHeader>
      <CardContent className="space-y-3">
        <Input className="max-w-xs" placeholder="Search by email" aria-label="Search people" value={query} onChange={e => setQuery(e.target.value)} />
        <div className="divide-y">
          {shown.map(m => <div key={m.id} className="space-y-3 py-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2 font-medium">{m.email}{m.admin && <Badge>Admin</Badge>}{!m.active && <Badge variant="warning">Suspended</Badge>}{m.user_id === meId && <Badge variant="outline">You</Badge>}</div>
                {!m.admin && <p className="mt-1 text-sm text-muted-foreground break-words">{m.summary}</p>}
              </div>
              <div className="flex shrink-0 gap-2">
                <Button size="sm" variant="outline" disabled={busy} onClick={() => { setEditing(editing === m.user_id ? null : m.user_id); setDraft(m.grants.map(({ permission, scope, unit_id }) => ({ permission, scope, unit_id }))); }}>{editing === m.user_id ? "Close" : "Edit access"}</Button>
                {m.user_id !== meId && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void save(() => governanceRequest(`memberships/${m.id}`, "PATCH", { active: !m.active }), m.active ? `${m.email} suspended` : `${m.email} reactivated`)}>{m.active ? "Suspend" : "Reactivate"}</Button>}
              </div>
            </div>
            {editing === m.user_id && <div className="space-y-4 rounded-lg border bg-secondary/20 p-4">
              <AccessEditor idPrefix={`member-${m.id}`} value={draft} onChange={setDraft} units={units} label={label} canGrantAdmin={canGrantAdmin} disabled={busy} />
              <div className="flex gap-2">
                <Button size="sm" disabled={busy} onClick={() => void save(async () => { await governanceRequest(`people/${m.user_id}/access`, "PUT", { grants: draft }); setEditing(null); }, `Access updated for ${m.email}`)}>Save access</Button>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => setEditing(null)}>Cancel</Button>
              </div>
            </div>}
          </div>)}
          {!shown.length && <p className="py-4 text-sm text-muted-foreground">Nobody matches.</p>}
        </div>
      </CardContent>
    </Card>
  </div>;
}
