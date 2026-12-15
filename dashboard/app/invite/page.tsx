"use client";
import { Lock } from "lucide-react";
import { useEffect, useState } from "react";
import { PasswordChecklist } from "@/components/auth/password-checklist";
import { PasswordInput } from "@/components/auth/password-input";
import { RequiredLabel } from "@/components/auth/required-label";
import { governanceRequest } from "@/lib/governance-api";
import { passwordIsValid } from "@/lib/password-policy";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from "@/components/ui/card";

type Preview = { organization: string; email: string; name: string | null; admin: boolean; access: string; expires_at: string; account_exists: boolean };

export default function InvitePage() {
  const [token, setToken] = useState(""); const [preview, setPreview] = useState<Preview | null>(null);
  const [password, setPassword] = useState(""); const [confirm, setConfirm] = useState(""); const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState(""); const [busy, setBusy] = useState(false); const [loading, setLoading] = useState(true);
  useEffect(() => {
    const value = window.location.hash.slice(1); setToken(value);
    if (!value) { setError("This invitation link is incomplete. Open the link from your email again."); setLoading(false); return; }
    governanceRequest<Preview>(`invitations/preview?token=${encodeURIComponent(value)}`)
      .then(setPreview)
      .catch(e => setError(e instanceof Error ? e.message : "This invitation can't be used"))
      .finally(() => setLoading(false));
  }, []);
  const existing = preview?.account_exists;
  // The invited address is fixed: it always comes from the invitation, never from user input.
  const email = preview?.email ?? "";
  const passwordProblem = existing ? (password ? "" : "Enter your password") : !passwordIsValid(password, email) ? "Password doesn't meet every requirement yet" : "";
  const confirmProblem = existing ? "" : !confirm ? "Re-enter your password" : confirm !== password ? "Passwords don't match" : "";
  return <main className="mx-auto max-w-lg p-8"><Card><CardHeader>
    <CardTitle>{preview ? `Join ${preview.organization}` : "Join your organization"}</CardTitle>
    {preview && <CardDescription>{preview.admin ? "You're invited as an admin." : <>Your access: {preview.access}.</>} This invitation expires {new Date(preview.expires_at).toLocaleDateString()}.</CardDescription>}
  </CardHeader><CardContent>
    {loading ? <p className="text-muted-foreground">Checking your invitation…</p> : !preview ? <p role="alert" className="text-destructive">{error} Ask your IT administrator to send a new invitation.</p> :
    <form className="space-y-4" noValidate onSubmit={async e => {
      e.preventDefault(); setSubmitted(true);
      if (passwordProblem || confirmProblem) return;
      setBusy(true); setError("");
      try { await governanceRequest("invitations/accept", "POST", { token, email, password }); window.location.replace("/agents"); }
      catch (err) { setError(err instanceof Error ? err.message : "Unable to accept invitation"); setBusy(false); }
    }}>
      <p className="text-sm text-muted-foreground">{existing ? "You already have an AEGIS account. Enter its password to join this organization." : "Choose a password to create your AEGIS account."}</p>
      <div className="grid gap-2">
        <Label htmlFor="invite-email">Work email</Label>
        <div id="invite-email" className="flex h-9 items-center gap-2 rounded-sm border border-input bg-muted/40 px-3 text-sm" aria-readonly>
          <Lock className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />{email}
        </div>
        <p className="text-xs text-muted-foreground">This invitation is for this address and can&apos;t be changed. Ask IT to invite a different address.</p>
      </div>
      <div className="grid gap-2">
        <RequiredLabel htmlFor="password">{existing ? "Password" : "New password"}</RequiredLabel>
        <PasswordInput id="password" autoComplete={existing ? "current-password" : "new-password"} maxLength={128} value={password} onChange={e => setPassword(e.target.value)} required aria-describedby="password-rules" />
        {!existing && <PasswordChecklist id="password-rules" password={password} email={email} />}
        {submitted && passwordProblem && <p className="text-xs text-destructive">{passwordProblem}</p>}
      </div>
      {!existing && <div className="grid gap-2">
        <RequiredLabel htmlFor="confirm">Re-enter password</RequiredLabel>
        <PasswordInput id="confirm" autoComplete="new-password" maxLength={128} value={confirm} onChange={e => setConfirm(e.target.value)} required />
        {confirm && confirm === password ? <p className="text-xs text-success">Passwords match</p> : (submitted || confirm) && confirmProblem ? <p className="text-xs text-destructive">{confirmProblem}</p> : null}
      </div>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      <Button disabled={busy}>{busy ? "Joining…" : "Accept invitation"}</Button>
    </form>}
  </CardContent></Card></main>;
}
