"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { SettingsPage } from "@/components/settings/settings-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { aegisApi } from "@/lib/api-client";
import { governanceRequest } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";

export default function GeneralSettings() {
  const { data: user } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const { data: access } = usePermissions();
  return <SettingsPage slug="general">
    <Card>
      <CardHeader><CardTitle>Organization</CardTitle></CardHeader>
      <CardContent className="grid gap-4 sm:grid-cols-2">
        <Info label="Name" value={user?.organizationName} />
        <Info label="Slug" value={user?.organizationSlug} mono />
      </CardContent>
    </Card>
    {access?.is_admin ? <ItContact /> : null}
  </SettingsPage>;
}

function ItContact() {
  const cache = useQueryClient();
  const { data: contact } = useQuery({ queryKey: ["it-contact"], queryFn: () => governanceRequest<{ email: string }>("organization/it-contact") });
  const [email, setEmail] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => governanceRequest("organization/it-contact", "PUT", { email: email ?? contact?.email ?? "" }),
    onSuccess: async () => { setEmail(null); await cache.invalidateQueries({ queryKey: ["it-contact"] }); }
  });
  return <Card>
    <CardHeader><CardTitle>IT contact</CardTitle><CardDescription>Shown when an action is blocked or needs review, and to people who need access changed. Opening Contact IT drafts an email; it does not send one.</CardDescription></CardHeader>
    <CardContent>
      <form className="flex flex-wrap items-end gap-3" onSubmit={e => { e.preventDefault(); save.mutate(); }}>
        <div className="min-w-60 flex-1"><Label htmlFor="contact-email">Support email</Label><Input id="contact-email" type="email" placeholder="it@company.com" value={email ?? contact?.email ?? ""} onChange={e => setEmail(e.target.value)} /></div>
        <Button disabled={save.isPending || email === null}>Save contact</Button>
      </form>
      {save.error ? <p role="alert" className="mt-2 text-sm text-destructive">{save.error.message}</p> : save.isSuccess ? <p role="status" className="mt-2 text-sm text-muted-foreground">IT contact updated</p> : null}
    </CardContent>
  </Card>;
}

function Info({ label, value, mono }: { label: string; value?: string; mono?: boolean }) {
  return <div><div className="hud-label">{label}</div><div className={mono ? "mt-1 font-mono text-sm" : "mt-1 text-sm font-medium"}>{value ?? "Loading"}</div></div>;
}
