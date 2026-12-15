"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { SaveStatus, SettingsPage } from "@/components/settings/settings-page";
import { TeamMembers } from "@/components/settings/team-members";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { aegisApi } from "@/lib/api-client";
import { governanceRequest } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";
import { useSave, useUnits } from "@/lib/use-organization";

export default function TeamSettings() {
  const { data: access } = usePermissions();
  const allowed = Boolean(access?.can_manage_teams);
  const { units, label, error: unitsError } = useUnits(undefined, allowed);
  const { data: agents = [] } = useQuery({ queryKey: ["agents"], queryFn: aegisApi.listAgents, enabled: allowed });
  const { save, busy, message, error } = useSave();
  const [unit, setUnit] = useState(""); const [name, setName] = useState(""); const [parent, setParent] = useState("");
  const root = units.find(u => !u.parent_id);
  const teamPicker = (id: string) => <div><Label htmlFor={id}>Team</Label><Select id={id} value={unit} onChange={e => setUnit(e.target.value)}><option value="">Choose a team</option>{units.map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}</Select></div>;
  return <SettingsPage slug="teams">
    <SaveStatus message={message} error={error || unitsError} />
    <div className="grid gap-5 lg:grid-cols-2">
      <Card><CardHeader><CardTitle>Your teams</CardTitle><CardDescription>Agents inherit mandatory rules from their team and its parent teams.</CardDescription></CardHeader>
        <CardContent><ul className="divide-y">{units.map(u => <li key={u.id} className="py-3"><p className="font-medium">{u.name}</p><p className="mt-1 text-xs text-muted-foreground">{u.parent_id ? label(u.parent_id) : "Organization root"} · {agents.filter(a => a.unitId === u.id).length} agents</p></li>)}</ul></CardContent>
      </Card>
      <Card><CardHeader><CardTitle>Add a team</CardTitle><CardDescription>Choose where the new team belongs.</CardDescription></CardHeader>
        <CardContent><form className="space-y-4" onSubmit={e => { e.preventDefault(); void save(async () => { await governanceRequest("org-units", "POST", { name, parent_id: unit }); setName(""); }, "Team created"); }}>
          {teamPicker("team-parent")}
          <div><Label htmlFor="team-name">New team name</Label><Input id="team-name" placeholder="Finance" value={name} onChange={e => setName(e.target.value)} required /></div>
          <Button disabled={busy || !unit}>Add team</Button>
        </form></CardContent>
      </Card>
    </div>
    {access?.can_manage_people && <TeamMembers units={units} label={label} busy={busy} save={save} />}
    <details className="rounded-lg border bg-card p-5"><summary className="cursor-pointer text-sm font-medium">Move or remove a team</summary>
      <div className="mt-4 space-y-4">
        {teamPicker("team-move")}
        <div><Label htmlFor="new-parent">Move under</Label><Select id="new-parent" value={parent} onChange={e => setParent(e.target.value)}><option value="">Choose a parent team</option>{units.filter(u => u.id !== unit).map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}</Select></div>
        <p className="text-sm text-muted-foreground">Moving a team changes inherited rules for that team and its child teams. Only empty teams can be removed.</p>
        <div className="flex flex-wrap gap-3">
          <Button disabled={busy || !unit || !parent || unit === root?.id} onClick={() => void save(() => governanceRequest(`org-units/${unit}`, "PATCH", { name: units.find(u => u.id === unit)?.name, parent_id: parent }), "Team moved")}>Move team</Button>
          <Button variant="outline" disabled={busy || !unit || unit === root?.id} onClick={() => void save(async () => { await governanceRequest(`org-units/${unit}`, "DELETE"); setUnit(""); }, "Empty team removed")}>Remove empty team</Button>
        </div>
      </div>
    </details>
  </SettingsPage>;
}
