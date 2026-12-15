"use client";

import { ArrowRight, RotateCw } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import * as React from "react";

import { AuthPanel } from "@/components/auth/auth-panel";
import { PasswordChecklist } from "@/components/auth/password-checklist";
import { PasswordInput } from "@/components/auth/password-input";
import { RequiredLabel } from "@/components/auth/required-label";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { aegisApi } from "@/lib/api-client";
import { passwordIsValid } from "@/lib/password-policy";

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function SignupPage() {
  return (
    <React.Suspense fallback={<div className="min-h-screen bg-background" />}>
      <SignupForm />
    </React.Suspense>
  );
}

function SignupForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [inviteOnly, setInviteOnly] = React.useState(true);
  const [inviteCode, setInviteCode] = React.useState(searchParams.get("code") ?? "");
  React.useEffect(() => {
    aegisApi.signupConfig().then((c) => setInviteOnly(c.signup_mode === "invite")).catch(() => setInviteOnly(true));
  }, []);
  const [organizationName, setOrganizationName] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [confirm, setConfirm] = React.useState("");
  const [touched, setTouched] = React.useState<Record<string, boolean>>({});
  const [error, setError] = React.useState("");
  const [pending, setPending] = React.useState(false);

  const problems = {
    invite: inviteOnly && inviteCode.replace(/[^a-z0-9]/gi, "").length < 12 ? "Enter the invite code from your invitation" : "",
    organization: organizationName.trim().length < 2 ? "Enter your organization's name" : "",
    email: !EMAIL.test(email.trim()) ? "Enter a valid work email" : "",
    password: !passwordIsValid(password, email) ? "Password doesn't meet every requirement yet" : "",
    confirm: !confirm ? "Re-enter your password" : confirm !== password ? "Passwords don't match" : ""
  };
  const valid = Object.values(problems).every((p) => !p);
  const show = (field: keyof typeof problems) => (touched[field] ? problems[field] : "");
  const touch = (field: string) => () => setTouched((t) => ({ ...t, [field]: true }));

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched({ invite: true, organization: true, email: true, password: true, confirm: true });
    if (!valid) return;
    setError("");
    setPending(true);
    try {
      const address = email.trim();
      await aegisApi.signupStart({ organizationName: organizationName.trim(), email: address, password, inviteCode: inviteOnly ? inviteCode.trim() : undefined });
      window.localStorage.setItem("aegis.signup.email", address);
      router.push(`/verify?email=${encodeURIComponent(address)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to start signup");
    } finally {
      setPending(false);
    }
  }

  return (
    <AuthPanel
      title="Create your organization"
      detail="You'll be its owner, and can invite your team once you're in."
      footer={
        <>
          Already have an account?{" "}
          <Link href="/login" className="text-primary hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <form className="space-y-4" onSubmit={submit} noValidate>
        {error ? <p role="alert" className="rounded-sm border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</p> : null}
        {inviteOnly ? (
          <Field id="invite" label="Invite code" error={show("invite")}>
            <Input id="invite" placeholder="AEG-XXXX-XXXX-XXXX" value={inviteCode} autoComplete="off" spellCheck={false} className="font-mono uppercase"
              onChange={(e) => setInviteCode(e.target.value)} onBlur={touch("invite")} required aria-invalid={Boolean(show("invite"))} aria-describedby="invite-help invite-error" />
            <p id="invite-help" className="text-xs text-muted-foreground">Aegis is invite-only for now. Joining an existing team? Use the link in your invitation email.</p>
          </Field>
        ) : null}
        <Field id="organization" label="Organization name" error={show("organization")}>
          <Input id="organization" autoComplete="organization" placeholder="Example organization" value={organizationName} maxLength={120}
            onChange={(e) => setOrganizationName(e.target.value)} onBlur={touch("organization")} required aria-invalid={Boolean(show("organization"))} aria-describedby="organization-error" />
        </Field>
        <Field id="email" label="Work email" error={show("email")}>
          <Input id="email" type="email" autoComplete="email" placeholder="you@company.com" value={email}
            onChange={(e) => setEmail(e.target.value)} onBlur={touch("email")} required aria-invalid={Boolean(show("email"))} aria-describedby="email-error" />
        </Field>
        <Field id="password" label="Password" error={show("password")}>
          <PasswordInput id="password" autoComplete="new-password" value={password} maxLength={128}
            onChange={(e) => setPassword(e.target.value)} onBlur={touch("password")} required aria-invalid={Boolean(show("password"))} aria-describedby="password-rules password-error" />
          <PasswordChecklist id="password-rules" password={password} email={email} />
        </Field>
        <Field id="confirm" label="Re-enter password" error={show("confirm") || (confirm && confirm !== password ? problems.confirm : "")}>
          <PasswordInput id="confirm" autoComplete="new-password" value={confirm} maxLength={128}
            onChange={(e) => setConfirm(e.target.value)} onBlur={touch("confirm")} required aria-invalid={Boolean(show("confirm"))} aria-describedby="confirm-error" />
          {confirm && confirm === password ? <p className="text-xs text-success">Passwords match</p> : null}
        </Field>
        <Button type="submit" className="w-full" disabled={pending}>
          {pending ? <RotateCw className="animate-spin" /> : <ArrowRight />}
          Continue
        </Button>
      </form>
    </AuthPanel>
  );
}

function Field({ label, id, error, children }: { label: string; id: string; error?: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-2">
      <RequiredLabel htmlFor={id}>{label}</RequiredLabel>
      {children}
      {error ? <p id={`${id}-error`} className="text-xs text-destructive">{error}</p> : null}
    </div>
  );
}
