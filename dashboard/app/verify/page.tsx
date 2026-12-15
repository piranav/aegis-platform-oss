"use client";

import { Check, Mail, RotateCw } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import * as React from "react";

import { AuthPanel } from "@/components/auth/auth-panel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { aegisApi } from "@/lib/api-client";

const RESEND_SECONDS = 60;

export default function VerifyPage() {
  return (
    <React.Suspense fallback={<div className="min-h-screen bg-background" />}>
      <VerifyForm />
    </React.Suspense>
  );
}

function VerifyForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [email, setEmail] = React.useState(searchParams.get("email") ?? "");
  const [code, setCode] = React.useState("");
  const [error, setError] = React.useState("");
  const [pending, setPending] = React.useState(false);
  const [notice, setNotice] = React.useState("");
  const [resending, setResending] = React.useState(false);
  // A code was just sent by signup, so the first resend unlocks after the cooldown.
  const [waitUntil, setWaitUntil] = React.useState(() => Date.now() + RESEND_SECONDS * 1000);
  const [now, setNow] = React.useState(() => Date.now());
  const secondsLeft = Math.max(0, Math.ceil((waitUntil - now) / 1000));

  React.useEffect(() => {
    if (secondsLeft === 0) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [secondsLeft]);

  async function resend() {
    setError("");
    setNotice("");
    setResending(true);
    try {
      const result = await aegisApi.signupResend({ email });
      setNotice(`A new code is on its way to ${result.email}. Check your spam folder if it doesn't arrive.`);
      setCode("");
      setWaitUntil(Date.now() + result.retry_after_seconds * 1000);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unable to resend the code";
      setError(message);
      const wait = Number(/Wait (\d+) seconds/.exec(message)?.[1]);
      if (wait) setWaitUntil(Date.now() + wait * 1000);
    } finally {
      setNow(Date.now());
      setResending(false);
    }
  }

  React.useEffect(() => {
    if (!email) setEmail(window.localStorage.getItem("aegis.signup.email") ?? "");
  }, [email]);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      await aegisApi.signupVerify({ email, code });
      router.push("/onboarding");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to verify code");
    } finally {
      setPending(false);
    }
  }

  return (
    <AuthPanel title="Check your email" detail="Enter the 6-digit code we sent you.">
      <form className="space-y-4" onSubmit={submit}>
        {error ? <p className="rounded-sm border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</p> : null}
        {notice ? <p role="status" className="rounded-sm border border-primary/30 bg-primary/10 p-3 text-sm">{notice}</p> : null}
        <div className="grid gap-2">
          <Label htmlFor="email">Email</Label>
          <Input id="email" type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        </div>
        <div className="grid gap-2">
          <Label htmlFor="code">Code</Label>
          <Input id="code" value={code} onChange={(event) => setCode(event.target.value)} inputMode="numeric" maxLength={6} required />
        </div>
        <Button type="submit" className="w-full" disabled={pending}>
          {pending ? <RotateCw className="animate-spin" /> : <Check />}
          Verify
        </Button>
        <div className="flex items-center justify-between gap-3 text-sm text-muted-foreground">
          <span>Didn&apos;t get the email?</span>
          <Button type="button" variant="ghost" size="sm" onClick={resend} disabled={resending || secondsLeft > 0 || !email}>
            {resending ? <RotateCw className="animate-spin" /> : <Mail />}
            {secondsLeft > 0 ? `Resend code in ${secondsLeft}s` : "Resend code"}
          </Button>
        </div>
      </form>
    </AuthPanel>
  );
}
