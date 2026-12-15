"use client";
import { ShieldCheck } from "lucide-react";
import { Select } from "@/components/ui/select";
import type { Unit } from "@/lib/governance-api";
import { type GrantSpec, type PermissionInfo, type Scope, usePermissionCatalog } from "@/lib/permissions";

type Props = {
  value: GrantSpec[];
  onChange: (grants: GrantSpec[]) => void;
  units: Unit[];
  label: (unitId: string) => string;
  /** Only admins may grant admin. */
  canGrantAdmin: boolean;
  disabled?: boolean;
  idPrefix?: string;
};

const ADMIN: GrantSpec = { permission: "admin", scope: "company", unit_id: null };
const NONE = "none";

/** One choice per permission: no access, own items, a team (and its sub-teams), or company-wide. */
export function AccessEditor({ value, onChange, units, label, canGrantAdmin, disabled, idPrefix = "access" }: Props) {
  const { data: catalog = [] } = usePermissionCatalog();
  const isAdmin = value.some(g => g.permission === "admin");
  const groups = catalog.filter(p => p.key !== "admin").reduce<Record<string, PermissionInfo[]>>((acc, p) => ({ ...acc, [p.group]: [...(acc[p.group] ?? []), p] }), {});
  const teams = units.filter(u => u.parent_id);

  function current(key: string) {
    return value.find(g => g.permission === key);
  }
  function choose(permission: PermissionInfo, choice: string) {
    const rest = value.filter(g => g.permission !== permission.key);
    if (choice === NONE) return onChange(rest);
    if (choice === "team") return onChange([...rest, { permission: permission.key, scope: "team", unit_id: current(permission.key)?.unit_id ?? teams[0]?.id ?? null }]);
    onChange([...rest, { permission: permission.key, scope: choice as Scope, unit_id: null }]);
  }
  function chooseTeam(permission: PermissionInfo, unitId: string) {
    onChange(value.map(g => g.permission === permission.key ? { ...g, unit_id: unitId } : g));
  }

  return <div className="space-y-4">
    <label className={`flex gap-3 rounded-lg border p-4 ${isAdmin ? "border-primary/50 bg-primary/5" : ""}`}>
      <input type="checkbox" className="mt-1" checked={isAdmin} disabled={disabled || (!canGrantAdmin && !isAdmin)} onChange={e => onChange(e.target.checked ? [ADMIN] : [])} aria-describedby={`${idPrefix}-admin-help`} />
      <span><span className="flex items-center gap-2 font-medium"><ShieldCheck className="h-4 w-4 text-primary" aria-hidden />Admin</span>
        <span id={`${idPrefix}-admin-help`} className="block text-sm text-muted-foreground">Full access to everything, including people, teams, directories, settings, and organization-wide rules.{!canGrantAdmin && " Only admins can grant this."}</span></span>
    </label>
    {!isAdmin && <div className="space-y-5">
      {Object.entries(groups).map(([group, permissions]) => <fieldset key={group} className="space-y-2">
        <legend className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">{group}</legend>
        <div className="divide-y rounded-lg border">
          {permissions.map(p => {
            const grant = current(p.key);
            const choice = grant ? grant.scope : NONE;
            const id = `${idPrefix}-${p.key}`;
            return <div key={p.key} className="grid gap-2 p-3 sm:grid-cols-[1fr_12rem] sm:items-center">
              <div><label htmlFor={id} className="text-sm font-medium">{p.label}</label><p className="text-xs text-muted-foreground">{p.description}</p></div>
              <div className="space-y-2">
                <Select id={id} value={choice} disabled={disabled} onChange={e => choose(p, e.target.value)}>
                  <option value={NONE}>No access</option>
                  {p.scopes.includes("own") && <option value="own">Own items</option>}
                  {p.scopes.includes("team") && teams.length > 0 && <option value="team">Team…</option>}
                  {p.scopes.includes("company") && <option value="company">Company-wide</option>}
                </Select>
                {choice === "team" && <Select aria-label={`${p.label}: team`} value={grant?.unit_id ?? ""} disabled={disabled} onChange={e => chooseTeam(p, e.target.value)}>
                  {teams.map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}
                </Select>}
              </div>
            </div>;
          })}
        </div>
      </fieldset>)}
      <p className="text-xs text-muted-foreground">Team access includes that team&apos;s sub-teams. &ldquo;Own items&rdquo; covers only agents and rules the person creates.</p>
    </div>}
  </div>;
}

/** A short description for lists: "Admin" or "Edit rules (Platform), View activity (company-wide)". */
export function describeAccess(grants: GrantSpec[], catalog: PermissionInfo[], label: (unitId: string) => string) {
  if (!grants.length) return "No access";
  if (grants.some(g => g.permission === "admin")) return "Admin";
  const names = Object.fromEntries(catalog.map(p => [p.key, p.label]));
  return grants.map(g => `${names[g.permission] ?? g.permission} (${g.scope === "company" ? "company-wide" : g.scope === "own" ? "own items" : label(g.unit_id ?? "")})`).join(", ");
}
