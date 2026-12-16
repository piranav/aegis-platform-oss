"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { GovernanceError, governanceApi, governanceRequest } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function RulePublisher() {
  const cache = useQueryClient();
  const { data: access } = usePermissions();
  const { data: teams = [] } = useQuery({ queryKey: ["governance", "units", "rule.create"], queryFn: () => governanceApi.units("rule.create"), enabled: Boolean(access?.can_create_rules) });
  const createScopes = access?.is_admin ? ["company", "team", "own"] : access?.scopes?.["rules.create"] ?? [];
  const teamChoices = teams.filter(t => t.parent_id);
  const [scope, setScope] = useState<"company" | "team" | "own" | "">("");
  const [teamId, setTeamId] = useState("");
  const chosenScope = scope || (createScopes.includes("company") ? "company" : createScopes.includes("team") ? "team" : "own");
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(""); const [tool, setTool] = useState(""); const [effect, setEffect] = useState("deny");
  const [advanced, setAdvanced] = useState(false); const [source, setSource] = useState("");
  const [status, setStatus] = useState(""); const [failure, setFailure] = useState(false); const [busy, setBusy] = useState(false);
  const generated = `constraint ${JSON.stringify(name)}\n  when Action\n  where tool_name = ${JSON.stringify(tool)}\n  then ${effect}`;
  const dsl = advanced ? source : generated;
  if (!access?.can_create_rules) return null;
  async function run(publish: boolean) {
    setBusy(true); setStatus(""); setFailure(false);
    try {
      if (publish) {
        await governanceRequest("constraints", "POST", { name, dsl_source: dsl, enabled: true, scope: chosenScope, unit_id: chosenScope === "team" ? teamId || teamChoices[0]?.id : null });
        await cache.invalidateQueries();
        setStatus(chosenScope === "own"
          ? "Rule saved. Apply it to an agent under Where they apply."
          : "Rule saved and applied. Review assignments under Where they apply.");
      } else {
        await governanceRequest("constraints/validate", "POST", { name, dsl_source: dsl, constraint_id: null });
        setStatus("Rule checked: no conflicts detected with active rules. Check assignments and test an agent action before relying on enforcement.");
      }
    } catch (e) { setFailure(true); setStatus(e instanceof GovernanceError ? [e.message, ...e.diagnostics.map(d => d.message)].join("\n") : e instanceof Error ? e.message : "Unable to save rule"); }
    finally { setBusy(false); }
  }
  return <section className="rounded-lg border bg-card p-5">
    <div className="flex items-center justify-between gap-3"><div><h2 className="font-semibold">Create a rule</h2><p className="text-sm text-muted-foreground">Describe when an agent action should be blocked or reviewed.</p></div><Button onClick={() => setOpen(!open)}>{open ? "Close builder" : "Create rule"}</Button></div>
    {open && <form className="mt-5 space-y-4 border-t pt-5" onSubmit={e => { e.preventDefault(); void run(true); }}>
      <p className="text-sm text-muted-foreground">To change an existing rule, use Edit on its card below.</p>
      <div className="grid gap-4 md:grid-cols-2"><div><Label htmlFor="rule-scope">Where does this rule live?</Label><Select id="rule-scope" value={chosenScope} onChange={e => setScope(e.target.value as typeof scope)}>{createScopes.includes("company") && <option value="company">Company-wide</option>}{(createScopes.includes("team") || createScopes.includes("company")) && teamChoices.length > 0 && <option value="team">A team</option>}{(createScopes.includes("own") || createScopes.includes("company")) && <option value="own">My agents only</option>}</Select><p className="mt-1 text-xs text-muted-foreground">{chosenScope === "own"
        ? "After saving, apply this rule to one of your agents."
        : chosenScope === "team"
          ? "Saving applies this rule to the selected team and its subteams immediately."
          : "Saving applies this rule to the entire organization immediately."}</p></div>
        {chosenScope === "team" && <div><Label htmlFor="rule-team">Team</Label><Select id="rule-team" value={teamId || teamChoices[0]?.id || ""} onChange={e => setTeamId(e.target.value)}>{teamChoices.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</Select></div>}</div>
      <div><Label htmlFor="rule-name">Rule name</Label><Input id="rule-name" placeholder="Prevent inventory deletion" value={name} onChange={e => setName(e.target.value)} required maxLength={120} /></div>
      {!advanced && <div className="grid gap-4 md:grid-cols-2"><div><Label htmlFor="rule-tool">When an agent calls this tool</Label><Input id="rule-tool" placeholder="delete_inventory" value={tool} onChange={e => setTool(e.target.value)} required /><p className="mt-1 text-xs text-muted-foreground">Use the exact tool name from your integration.</p></div><div><Label htmlFor="rule-effect">What should happen?</Label><Select id="rule-effect" value={effect} onChange={e => setEffect(e.target.value)}><option value="deny">Block the action</option><option value="escalate">Require review</option></Select></div></div>}
      {!advanced && <div className="rounded-lg bg-secondary/50 p-4"><p className="text-xs text-muted-foreground">Preview</p><p className="mt-1 font-medium">When an agent calls {tool || "the selected tool"}, {effect === "deny" ? "block the action" : "require review"}.</p><p className="mt-2 text-sm text-muted-foreground">Applies only where the rule is applied to a team or agent.</p></div>}
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={advanced} onChange={e => { if (e.target.checked) setSource(generated); setAdvanced(e.target.checked); }} />Advanced: edit rule source</label>
      {advanced && <div><Label htmlFor="rule-source">Rule source</Label><Textarea id="rule-source" className="min-h-48 font-mono" value={source} onChange={e => setSource(e.target.value)} required /></div>}
      <div className="flex gap-3"><Button type="button" variant="outline" disabled={busy || !name || !(advanced ? source : tool)} onClick={() => void run(false)}>Check rule</Button><Button disabled={busy}>Save rule</Button></div>
      {status && <p role={failure ? "alert" : "status"} className={`whitespace-pre-wrap text-sm ${failure ? "text-destructive" : "text-muted-foreground"}`}>{status}</p>}
    </form>}
  </section>;
}
