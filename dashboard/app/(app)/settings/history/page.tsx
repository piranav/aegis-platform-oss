"use client";
import { useQuery } from "@tanstack/react-query";
import { SettingsPage } from "@/components/settings/settings-page";
import { Card, CardContent } from "@/components/ui/card";
import { governanceApi } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";

export default function HistorySettings() {
  const { data: access } = usePermissions();
  const { data: events = [], error } = useQuery({ queryKey: ["governance", "events"], queryFn: governanceApi.audit, enabled: Boolean(access?.is_admin) });
  return <SettingsPage slug="history">
    {error ? <p role="alert" className="text-sm text-destructive">{error.message}</p> : null}
    <Card><CardContent className="divide-y pt-2">
      {!events.length && <p className="py-3 text-sm text-muted-foreground">No changes recorded yet.</p>}
      {events.map(e => <details key={e.id} className="py-3"><summary className="cursor-pointer text-sm">{e.action.replaceAll(".", " · ").replaceAll("_", " ")} · {new Date(e.created_at).toLocaleString()}</summary><pre className="mt-3 overflow-auto text-xs">{JSON.stringify(e.details, null, 2)}</pre></details>)}
    </CardContent></Card>
  </SettingsPage>;
}
