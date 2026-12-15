"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { governanceApi, governanceRequest } from "@/lib/governance-api";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { aegisApi } from "@/lib/api-client";

export function AgentPolicyPanel({ agentId }: { agentId: string }) {
  const cache = useQueryClient();
  const { data, error } = useQuery({ queryKey: ["governance", "agent-policy", agentId], queryFn: () => governanceApi.agentPolicies(agentId) });
  const { data: access } = useQuery({ queryKey: ["governance", "access", agentId], queryFn: () => governanceApi.access(agentId) });
  const { data: rules = [] } = useQuery({ queryKey: ["governance", "rules"], queryFn: governanceApi.rules });
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const admin = ["owner", "it_admin", "admin"].includes(me?.role ?? "");
  const { data: units = [] } = useQuery({ queryKey: ["governance", "units"], queryFn: () => governanceApi.units(), enabled: admin });
  const { data: members = [] } = useQuery({ queryKey: ["governance", "members"], queryFn: governanceApi.members, enabled: admin });
  const [ruleId, setRuleId] = useState(""); const [message, setMessage] = useState(""); const [busy, setBusy] = useState(false);
  const [unit, setUnit] = useState(""); const [owner, setOwner] = useState("");
  async function save(path: string, method: string, body?: unknown) {
    setBusy(true); setMessage("");
    try { await governanceRequest(path, method, body); await cache.invalidateQueries({ queryKey: ["governance"] }); await cache.invalidateQueries({ queryKey: ["agents"] }); setMessage("Changes saved"); }
    catch (e) { setMessage(e instanceof Error ? e.message : "Unable to save changes"); }
    finally { setBusy(false); }
  }
  return <Card><CardHeader><CardTitle>Rules protecting this agent</CardTitle></CardHeader><CardContent className="space-y-3">
    {(message || error) && <p role="status">{message || String(error)}</p>}
    <p className="text-sm text-muted-foreground">These are the rules currently assigned to this agent. Mandatory and inherited rules are managed by IT.</p>
    {data?.policies.map(p => <div key={p.assignment_id} className="flex justify-between gap-3"><span>{p.name} · v{p.version} · {p.inherited ? "Inherited — locked" : p.mandatory ? "IT assigned — locked" : "Additional rule"}</span>{!p.inherited && !p.mandatory && access?.capabilities.includes("rule.attach") && <Button disabled={busy} variant="outline" onClick={() => { void save(`rule-assignments/${p.assignment_id}`, "DELETE"); }}>Remove</Button>}</div>)}
    {access?.capabilities.includes("rule.attach") && <div className="flex gap-3"><Select aria-label="Additional rule" value={ruleId} onChange={e => setRuleId(e.target.value)}><option value="">Select an approved additional rule</option>{rules.filter(r => r.enabled && !data?.policies.some(p => p.rule_id === r.id)).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</Select><Button disabled={busy || !ruleId} onClick={() => { void save("rule-assignments", "POST", { rule_id: ruleId, agent_id: agentId }); }}>Add rule</Button></div>}
    {admin && <details><summary>Move agent or change owner</summary><div className="space-y-3 pt-3"><Select aria-label="Destination team" value={unit} onChange={e => setUnit(e.target.value)}><option value="">Select destination team</option>{units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}</Select><Select aria-label="Accountable owner" value={owner} onChange={e => setOwner(e.target.value)}><option value="">Select accountable owner</option>{members.filter(m => m.active).map(m => <option key={m.id} value={m.user_id}>{m.email}</option>)}</Select><p className="text-sm">Moving this agent immediately changes its inherited rules. Historical decisions retain their original team.</p><Button disabled={busy || !unit || !owner} onClick={() => { void save(`agents/${agentId}/placement`, "PATCH", { unit_id: unit, owner_id: owner }); }}>Update placement</Button></div></details>}
  </CardContent></Card>;
}
