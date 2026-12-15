"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SettingsPage } from "@/components/settings/settings-page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { governanceApi, governanceRequest } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";

export default function CodingAssistantSettings() {
  const cache = useQueryClient();
  const { data: access } = usePermissions();
  const { data: settings } = useQuery({ queryKey: ["subscriptions", "settings"], queryFn: governanceApi.subscriptionSettings, enabled: Boolean(access?.can_manage_subscriptions) });
  const save = useMutation({
    mutationFn: (mode: "open" | "closed") => governanceRequest("subscriptions/settings", "PUT", { failure_mode: mode }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["subscriptions", "settings"] })
  });
  return <SettingsPage slug="coding-assistants">
    <Card>
      <CardHeader><CardTitle>When AEGIS can&apos;t be reached</CardTitle><CardDescription>What the plugin does if it can&apos;t reach AEGIS to check a tool call. Connected plugins pick up a change at their next session.</CardDescription></CardHeader>
      <CardContent className="space-y-3">
        <div className="grid gap-3 md:grid-cols-2">
          {(["open", "closed"] as const).map(mode => <label key={mode} className="flex gap-3 rounded-lg border p-3 text-sm">
            <input type="radio" name="failure-mode" checked={settings?.failure_mode === mode} disabled={save.isPending} onChange={() => save.mutate(mode)} />
            <span><span className="block font-medium">{mode === "open" ? "Allow and warn" : "Block tool calls"}</span><span className="text-muted-foreground">{mode === "open" ? "Developers keep working. They see a warning, and the call isn't checked or recorded." : "Nothing runs unchecked. Developers are blocked until AEGIS is reachable again."}</span></span>
          </label>)}
        </div>
        <p className="text-xs text-muted-foreground">Revoked or suspended connections are always blocked, whatever this setting says.</p>
        {save.error ? <p role="alert" className="text-sm text-destructive">{save.error.message}</p> : save.isSuccess ? <p role="status" className="text-sm text-muted-foreground">Setting saved</p> : null}
      </CardContent>
    </Card>
  </SettingsPage>;
}
