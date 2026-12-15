"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { governanceRequest } from "@/lib/governance-api";

type SignupCode = {
  id: string; hint: string; label: string | null; email: string | null; max_uses: number; uses: number; redeemed_by: string[];
  status: "active" | "used" | "expired" | "revoked"; expires_at: string | null; created_by: string | null; created_at: string | null;
};
type Issued = SignupCode & { code: string; link: string; emailed: boolean; delivery_error: string | null };
const STATUS: Record<SignupCode["status"], "success" | "secondary" | "warning" | "destructive"> = { active: "success", used: "secondary", expired: "warning", revoked: "destructive" };

/** Signup codes for new organizations. Only AEGIS platform staff can issue them. */
export function InviteCodes() {
  const cache = useQueryClient();
  const { data: me, isLoading } = useQuery({ queryKey: ["platform-me"], queryFn: () => governanceRequest<{ is_platform_admin: boolean; signup_mode: string }>("platform/me") });
  const { data: codes = [] } = useQuery({ queryKey: ["platform", "codes"], queryFn: () => governanceRequest<SignupCode[]>("platform/signup-codes"), enabled: Boolean(me?.is_platform_admin) });
  const [email, setEmail] = useState(""); const [label, setLabel] = useState(""); const [uses, setUses] = useState(1); const [days, setDays] = useState(14);
  const [issued, setIssued] = useState<Issued | null>(null); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);

  async function act(work: () => Promise<void>) {
    setBusy(true); setError("");
    try { await work(); await cache.invalidateQueries({ queryKey: ["platform", "codes"] }); }
    catch (e) { setError(e instanceof Error ? e.message : "Something went wrong"); }
    finally { setBusy(false); }
  }

  if (isLoading || !me?.is_platform_admin) return null;

  return <div className="space-y-6">
    <div><p className="text-sm text-muted-foreground">New organizations can only sign up with a code. {me.signup_mode === "open" ? "Signup is currently open to anyone (AEGIS_SIGNUP_MODE=open), so codes are optional." : "People joining an existing organization use its emailed invitation and don't need a code."}</p></div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    <Card><CardHeader><CardTitle>Issue a code</CardTitle><CardDescription>Lock it to one email and we&apos;ll send it to them, or leave the email blank for a shareable code with a use limit.</CardDescription></CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={e => { e.preventDefault(); void act(async () => { const result = await governanceRequest<Issued>("platform/signup-codes", "POST", { email: email || null, label: label || null, max_uses: email ? 1 : uses, expires_in_days: days || null, send_email: Boolean(email) }); setIssued(result); setEmail(""); setLabel(""); }); }}>
          <div className="grid gap-4 md:grid-cols-2">
            <div><Label htmlFor="code-email">Email</Label><Input id="code-email" type="email" placeholder="founder@company.com (optional)" value={email} onChange={e => setEmail(e.target.value)} /></div>
            <div><Label htmlFor="code-label">Note</Label><Input id="code-label" placeholder="e.g. Launch forum, Acme pilot" value={label} onChange={e => setLabel(e.target.value)} maxLength={120} /></div>
            {!email && <div><Label htmlFor="code-uses">How many signups</Label><Input id="code-uses" type="number" min={1} max={1000} value={uses} onChange={e => setUses(Number(e.target.value))} /></div>}
            <div><Label htmlFor="code-days">Expires after (days)</Label><Input id="code-days" type="number" min={0} max={365} value={days} onChange={e => setDays(Number(e.target.value))} /><p className="mt-1 text-xs text-muted-foreground">0 means it never expires.</p></div>
          </div>
          <Button disabled={busy}>{email ? "Create and email code" : "Create code"}</Button>
        </form>
        {issued && <div className="mt-5 space-y-3 rounded-lg border border-primary/40 bg-primary/5 p-4">
          <p className="text-sm font-medium">{issued.emailed ? `Code emailed to ${issued.email}.` : issued.email ? `Code created, but the email wasn't sent${issued.delivery_error ? `: ${issued.delivery_error}` : ""}. Share it yourself.` : "Code created. Copy it now: it won't be shown again."}</p>
          {[["Code", issued.code], ["Signup link", issued.link]].map(([name, value]) => <div key={name}><Label>{name}</Label><div className="mt-1 flex gap-2"><Input readOnly value={value} aria-label={name} className="font-mono" /><Button type="button" variant="outline" onClick={() => void navigator.clipboard.writeText(value)}>Copy</Button></div></div>)}
        </div>}
      </CardContent>
    </Card>
    <Card><CardHeader><CardTitle>Issued codes</CardTitle><CardDescription>Codes are stored as hashes; only their first characters are shown here.</CardDescription></CardHeader>
      <CardContent className="divide-y">
        {!codes.length && <p className="text-sm text-muted-foreground">No codes yet.</p>}
        {codes.map(c => <div key={c.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
          <div className="min-w-0"><p className="flex flex-wrap items-center gap-2 font-medium"><span className="font-mono">{c.hint}</span><Badge variant={STATUS[c.status]}>{c.status}</Badge>{c.label && <span className="text-muted-foreground">{c.label}</span>}</p>
            <p className="mt-1 text-muted-foreground">{c.email ? `For ${c.email}` : "Any email"} · {c.uses}/{c.max_uses} used · {c.expires_at ? `expires ${new Date(c.expires_at).toLocaleDateString()}` : "no expiry"}{c.redeemed_by.length > 0 && ` · used by ${c.redeemed_by.join(", ")}`}</p></div>
          {c.status === "active" && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void act(async () => { await governanceRequest(`platform/signup-codes/${c.id}`, "DELETE"); })}>Revoke</Button>}
        </div>)}
      </CardContent>
    </Card>
  </div>;
}
