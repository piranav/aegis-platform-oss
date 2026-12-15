"use client";
import { useQuery } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { useState } from "react";
import { SaveStatus } from "@/components/settings/settings-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { aegisApi } from "@/lib/api-client";
import { governanceApi, governanceRequest, type Rule } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";
import { useSave, useUnits } from "@/lib/use-organization";

/** Apply rules to teams, and see where each rule applies. Organization-wide rules and AEGIS
 * presets are applied by admins; team leads apply their own team's rules. */
export function RuleAssignments() {
  const { data: access } = usePermissions();
  const admin = Boolean(access?.is_admin);
  const assign = admin || Boolean(access?.can_assign_rules);
  const { units, label } = useUnits();
  const { units: assignable } = useUnits("rule.attach", assign);
  const { data: rules = [] } = useQuery({ queryKey: ["governance", "rules"], queryFn: governanceApi.rules });
  const { data: assignments = [] } = useQuery({ queryKey: ["governance", "assignments"], queryFn: governanceApi.assignments });
  const { data: agents = [] } = useQuery({ queryKey: ["agents"], queryFn: aegisApi.listAgents, enabled: assign });
  const { data: subscriptions = [] } = useQuery({ queryKey: ["subscriptions"], queryFn: governanceApi.subscriptions, enabled: admin });
  const { data: presets = [] } = useQuery({ queryKey: ["governance", "catalog"], queryFn: () => governanceRequest<{ key: string; name: string; summary: string }[]>("rule-catalog"), enabled: admin });
  const { save, busy, message, error } = useSave();
  const [unit, setUnit] = useState(""); const [chosenRules, setChosenRules] = useState<string[]>([]); const [chosenPresets, setChosenPresets] = useState<string[]>([]);

  const ancestry = (id?: string | null) => { const chain: string[] = []; let cursor = id ?? undefined; while (cursor && !chain.includes(cursor)) { chain.push(cursor); cursor = units.find(u => u.id === cursor)?.parent_id ?? undefined; } return chain; };
  // Built-in platform rules already apply everywhere. A team rule applies only within its own
  // team; organization-wide rules are admins' to apply.
  const applicable = (r: Rule) => r.enabled && !r.name.startsWith("Platform: ") && (r.scope === "team" ? Boolean(unit) && ancestry(unit).includes(r.unit_id ?? "") : r.scope !== "own" && admin);
  const affected = unit ? agents.filter(a => ancestry(a.unitId).includes(unit)) : [];
  // Team assignments cover people's coding assistants too, which aren't in the agents list.
  const affectedSubscriptions = unit ? subscriptions.filter(s => s.status !== "revoked" && ancestry(s.unit_id).includes(unit)) : [];
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const ruleName = (id: string) => rules.find(r => r.id === id)?.name ?? "Rule";
  const companyRule = (id: string) => (rules.find(r => r.id === id)?.scope ?? "company") === "company";
  // Built-in platform rules are listed under Mandatory rules; here they'd only crowd out yours.
  const builtIn = (id: string) => ruleName(id).startsWith("Platform: ");
  const shown = assignments.filter(a => !builtIn(a.rule_id));
  const builtInCount = assignments.length - shown.length;
  const toggle = (list: string[], id: string, on: boolean) => on ? [...list, id] : list.filter(x => x !== id);

  return <div className="space-y-5">
    <SaveStatus message={message} error={error} />
    {assign && <Card>
      <CardHeader><CardTitle>Apply rules to a team</CardTitle><CardDescription>Applied rules are mandatory for current and future agents in the team and its child teams.</CardDescription></CardHeader>
      <CardContent className="space-y-4">
        <label className="block text-sm font-medium">Team<Select className="mt-2" value={unit} onChange={e => { setUnit(e.target.value); setChosenRules([]); setChosenPresets([]); }}><option value="">Choose a team</option>{assignable.map(u => <option key={u.id} value={u.id}>{label(u.id)}</option>)}</Select></label>
        {unit && <fieldset className="space-y-3">
          <legend className="mb-3 text-sm font-medium">Choose rules</legend>
          {presets.filter(p => !rules.some(r => r.name === p.name && r.enabled)).map(p => <label className="flex gap-3 rounded-lg border p-3 text-sm" key={p.key}><input type="checkbox" checked={chosenPresets.includes(p.key)} onChange={e => setChosenPresets(toggle(chosenPresets, p.key, e.target.checked))} /><span><span className="font-medium">{p.name}</span> <span className="text-xs text-muted-foreground">From AEGIS</span><span className="block text-muted-foreground">{p.summary}</span></span></label>)}
          {rules.filter(applicable).map(r => <label className="flex gap-3 rounded-lg border p-3 text-sm" key={r.id}><input type="checkbox" checked={chosenRules.includes(r.id)} onChange={e => setChosenRules(toggle(chosenRules, r.id, e.target.checked))} /><span>{r.name}<span className="block text-xs text-muted-foreground">{r.scope === "team" ? `${label(r.unit_id ?? "")} rule` : r.from_aegis ? "From AEGIS · organization-wide" : "Organization-wide"}</span></span></label>)}
          {!rules.some(applicable) && !presets.length && <p className="text-sm text-muted-foreground">No rules you can apply to this team yet.</p>}
          {!admin && <p className="flex items-center gap-2 text-xs text-muted-foreground"><Lock className="h-3.5 w-3.5" />Organization-wide rules are applied by admins.</p>}
        </fieldset>}
        <div className="rounded-lg bg-secondary/40 p-4 text-sm"><p>{unit ? `${plural(affected.length, "current agent")}${admin ? ` and ${plural(affectedSubscriptions.length, "coding assistant")}` : ""} will follow these rules.` : "Choose a team to preview the impact."}</p>{affected.length > 0 && <p className="mt-1 text-muted-foreground">Agents: {affected.map(a => a.name).join(", ")}</p>}{affectedSubscriptions.length > 0 && <p className="mt-1 text-muted-foreground">Coding assistants: {affectedSubscriptions.map(s => `${s.tool_label} · ${s.email}`).join(", ")}</p>}</div>
        <Button disabled={busy || !unit || (!chosenRules.length && !chosenPresets.length)} onClick={() => void save(async () => { await governanceRequest("rule-assignments/batch", "POST", { unit_id: unit, rule_ids: chosenRules, preset_keys: chosenPresets }); setChosenRules([]); setChosenPresets([]); }, "Rules applied")}>Apply selected rules</Button>
      </CardContent>
    </Card>}
    <Card>
      <CardHeader><CardTitle>Where rules apply</CardTitle><CardDescription>Team assignments are mandatory. Rules added to a single agent are extra and can be removed by whoever manages that agent.</CardDescription></CardHeader>
      <CardContent className="divide-y">
        {!shown.length && <p className="py-3 text-sm text-muted-foreground">None of your rules are applied to teams or agents yet.</p>}
        {shown.map(a => {
          const lifts = admin || Boolean(a.agent_id) || !companyRule(a.rule_id);
          return <div key={a.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
            <div><p className="font-medium">{ruleName(a.rule_id)}</p><p className="text-muted-foreground">{a.unit_id ? label(a.unit_id) : a.agent_id ? agents.find(agent => agent.id === a.agent_id)?.name ?? "An agent" : "A person"}{a.applies_to === "subscriptions" ? " · coding assistants" : ""} · {a.mandatory ? "Mandatory" : "Extra"}</p></div>
            {assign && (lifts ? <Button variant="outline" size="sm" disabled={busy} onClick={() => void save(() => governanceRequest(`rule-assignments/${a.id}`, "DELETE"), "Rule removed from there")}>Remove</Button> : <span className="flex items-center gap-1.5 text-xs text-muted-foreground"><Lock className="h-3.5 w-3.5" />Set by IT</span>)}
          </div>;
        })}
        {builtInCount > 0 && <p className="pt-3 text-xs text-muted-foreground">Plus {builtInCount} built-in AEGIS rules that apply across the organization. See Mandatory rules.</p>}
      </CardContent>
    </Card>
  </div>;
}
