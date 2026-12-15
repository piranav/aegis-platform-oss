"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { governanceApi, governanceRequest, type Member, type Unit } from "@/lib/governance-api";
import type { GrantSpec } from "@/lib/permissions";

/** Team roles: preset bundles of team-scoped permissions. Each includes the one before it. */
const VIEWER = ["agents.view", "rules.view", "activity.view", "sessions.view", "inventory.view"];
const BUILDER = [...VIEWER, "agents.create", "agents.manage"];
const LEAD = [...BUILDER, "rules.create", "rules.edit", "rules.delete", "rules.assign"];
const ROLES = [
  { key: "viewer", label: "Viewer", permissions: VIEWER, description: "Sees the team's agents, rules, activity, sessions, and dependencies." },
  { key: "builder", label: "Builder", permissions: BUILDER, description: "Also connects and manages the team's agents." },
  { key: "lead", label: "Lead", permissions: LEAD, description: "Also writes, edits, removes, and applies the team's rules." }
] as const;
type RoleKey = (typeof ROLES)[number]["key"];
const NEW_PERSON = "__new__";

const teamGrants = (unitId: string, role: RoleKey): GrantSpec[] =>
  ROLES.find(r => r.key === role)!.permissions.map(permission => ({ permission, scope: "team", unit_id: unitId }));
const specs = (member: Member): GrantSpec[] => member.grants.map(({ permission, scope, unit_id }) => ({ permission, scope, unit_id }));
const inTeam = (grant: GrantSpec, unitId: string) => grant.scope === "team" && grant.unit_id === unitId;

/** The member's role in a team: the preset their team permissions match, or "custom". */
function roleIn(member: Member, unitId: string): RoleKey | "custom" {
  const held = new Set(member.grants.filter(g => inTeam(g, unitId)).map(g => g.permission));
  const match = ROLES.find(r => r.permissions.length === held.size && r.permissions.every(p => held.has(p)));
  return match?.key ?? "custom";
}

type Props = {
  units: Unit[];
  label: (unitId: string) => string;
  busy: boolean;
  save: (work: () => Promise<unknown>, success: string) => Promise<void>;
};

/** Who belongs to a team (has access scoped to it), with simple roles instead of permission-by-permission editing. */
export function TeamMembers({ units, label, busy, save }: Props) {
  const teams = units.filter(u => u.parent_id);
  const [selected, setSelected] = useState("");
  const unitId = teams.some(t => t.id === selected) ? selected : teams[0]?.id ?? "";
  const { data: members = [] } = useQuery({ queryKey: ["governance", "members"], queryFn: governanceApi.members });
  const [person, setPerson] = useState(""); const [email, setEmail] = useState(""); const [role, setRole] = useState<RoleKey>("viewer");

  if (!teams.length) {
    return <Card><CardHeader><CardTitle>Members</CardTitle><CardDescription>Add a team first, then choose who belongs to it.</CardDescription></CardHeader></Card>;
  }

  const active = members.filter(m => m.active);
  const inThisTeam = active.filter(m => !m.admin && m.grants.some(g => inTeam(g, unitId)));
  const admins = active.filter(m => m.admin);
  const addable = active.filter(m => !m.admin && !inThisTeam.includes(m));
  const name = teams.find(t => t.id === unitId)?.name ?? "";

  const setRoleFor = (member: Member, next: RoleKey | null) => {
    const others = specs(member).filter(g => !inTeam(g, unitId));
    const grants = next ? [...others, ...teamGrants(unitId, next)] : others;
    return governanceRequest(`people/${member.user_id}/access`, "PUT", { grants });
  };

  const add = () => {
    const roleLabel = ROLES.find(r => r.key === role)!.label;
    if (person === NEW_PERSON) {
      void save(async () => {
        const result = await governanceRequest<{ emailed: boolean; delivery_error: string | null }>("invitations", "POST", { email, grants: teamGrants(unitId, role) });
        if (!result.emailed) throw new Error(`Invitation created, but the email wasn't sent${result.delivery_error ? `: ${result.delivery_error}` : ""}. Copy the link from Settings → People.`);
        setEmail(""); setPerson("");
      }, `Invited ${email} to ${name} as ${roleLabel}`);
      return;
    }
    const member = addable.find(m => m.user_id === person);
    if (!member) return;
    void save(async () => { await setRoleFor(member, role); setPerson(""); }, `${member.email} added to ${name} as ${roleLabel}`);
  };

  return <Card>
    <CardHeader>
      <CardTitle>Members</CardTitle>
      <CardDescription>People in a team can work with its agents and rules, depending on their role. Access also covers the team&apos;s sub-teams.</CardDescription>
    </CardHeader>
    <CardContent className="space-y-5">
      <div className="max-w-xs"><Label htmlFor="members-team">Team</Label><Select id="members-team" value={unitId} onChange={e => setSelected(e.target.value)}>{teams.map(t => <option key={t.id} value={t.id}>{label(t.id)}</option>)}</Select></div>

      <ul className="divide-y rounded-lg border">
        {inThisTeam.map(m => {
          const current = roleIn(m, unitId);
          return <li key={m.user_id} className="flex flex-wrap items-center justify-between gap-3 px-3 py-2.5">
            <span className="min-w-0 truncate text-sm">{m.email}</span>
            <span className="flex items-center gap-2">
              <Select aria-label={`${m.email}'s role in ${name}`} className="h-8 w-32" value={current} disabled={busy}
                onChange={e => { const next = e.target.value as RoleKey; void save(() => setRoleFor(m, next), `${m.email} is now ${ROLES.find(r => r.key === next)!.label} in ${name}`); }}>
                {current === "custom" && <option value="custom">Custom</option>}
                {ROLES.map(r => <option key={r.key} value={r.key}>{r.label}</option>)}
              </Select>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void save(() => setRoleFor(m, null), `${m.email} removed from ${name}`)}>Remove</Button>
            </span>
          </li>;
        })}
        {!inThisTeam.length && <li className="px-3 py-3 text-sm text-muted-foreground">No one in {name} yet.</li>}
      </ul>
      {admins.length > 0 && <p className="text-xs text-muted-foreground">{admins.length === 1 ? "1 admin" : `${admins.length} admins`} can also see and manage every team.</p>}

      <form className="space-y-3 rounded-lg border bg-secondary/20 p-4" onSubmit={e => { e.preventDefault(); add(); }}>
        <p className="text-sm font-medium">Add someone to {name}</p>
        <div className="flex flex-wrap gap-3">
          <div className="min-w-[12rem] flex-1"><Label htmlFor="member-person">Person</Label>
            <Select id="member-person" value={person} onChange={e => setPerson(e.target.value)}>
              <option value="">Choose a person</option>
              {addable.map(m => <option key={m.user_id} value={m.user_id}>{m.email}</option>)}
              <option value={NEW_PERSON}>Someone new (send an invitation)</option>
            </Select>
          </div>
          <div className="w-36"><Label htmlFor="member-role">Role</Label>
            <Select id="member-role" value={role} onChange={e => setRole(e.target.value as RoleKey)}>{ROLES.map(r => <option key={r.key} value={r.key}>{r.label}</option>)}</Select>
          </div>
        </div>
        {person === NEW_PERSON && <div><Label htmlFor="member-email">Work email</Label><Input id="member-email" type="email" placeholder="name@company.com" value={email} onChange={e => setEmail(e.target.value)} required /></div>}
        <p className="text-xs text-muted-foreground">{ROLES.find(r => r.key === role)!.description}</p>
        <Button disabled={busy || !person || (person === NEW_PERSON && !email)}>{person === NEW_PERSON ? "Send invitation" : "Add to team"}</Button>
      </form>
    </CardContent>
  </Card>;
}
