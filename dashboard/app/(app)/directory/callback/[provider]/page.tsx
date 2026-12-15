"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { governanceRequest, type DirectoryConnection } from "@/lib/governance-api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

const NAMES: Record<string, string> = { google: "Google Workspace", microsoft: "Microsoft 365" };

// Google and Microsoft redirect here after consent. Completing from the signed-in dashboard
// session lets the API check that the admin who started the connection is the one finishing it.
export default function DirectoryCallbackPage() {
  const { provider } = useParams<{ provider: string }>();
  const [error, setError] = useState(""); const started = useRef(false);
  useEffect(() => {
    if (started.current) return; started.current = true;
    const params = new URLSearchParams(window.location.search);
    const body = Object.fromEntries(["state", "code", "tenant", "error", "error_description"].flatMap(k => params.get(k) ? [[k, params.get(k)]] : []));
    if (!NAMES[provider]) { setError("Unknown directory provider"); return; }
    governanceRequest<DirectoryConnection>(`directory/${provider}/complete`, "POST", body)
      .then(() => window.location.replace("/settings/directory"))
      .catch(e => setError(e instanceof Error ? e.message : "Unable to finish connecting"));
  }, [provider]);
  return <main className="mx-auto max-w-lg p-8"><Card><CardHeader><CardTitle>Connecting {NAMES[provider] ?? "directory"}</CardTitle></CardHeader><CardContent className="space-y-4">
    {error ? <><p role="alert" className="text-destructive">{error}</p><Button asChild><Link href="/settings/directory">Back to directory settings</Link></Button></>
      : <p className="text-muted-foreground">Reading your directory and applying your role mapping…</p>}
  </CardContent></Card></main>;
}
