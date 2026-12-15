"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { aegisApi } from "@/lib/api-client";
import { ConstraintDiagnostic, GovernanceError, governanceApi, governanceRequest } from "@/lib/governance-api";

type Pack = { id: string; name: string; version: number; constraint_ids: string[] };
type Report = { ok: boolean; registry_enforced: boolean; diagnostics: ConstraintDiagnostic[] };
type Assignment = { id: string; pack_id: string; unit_id: string | null; agent_id: string | null };

export function ConstraintRegistryPanel() {
  const cache = useQueryClient();
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const isAdmin = ["owner", "it_admin", "admin"].includes(me?.role ?? "");
  const { data: constraints = [] } = useQuery({ queryKey: ["governance", "rules"], queryFn: governanceApi.rules });
  const { data: packs = [] } = useQuery({ queryKey: ["constraint-packs"], queryFn: () => governanceRequest<Pack[]>("constraint-packs"), enabled: isAdmin });
  const { data: units = [] } = useQuery({ queryKey: ["governance", "units"], queryFn: () => governanceApi.units(), enabled: isAdmin });
  const { data: assignments = [] } = useQuery({ queryKey: ["constraint-pack-assignments"], queryFn: () => governanceRequest<Assignment[]>("constraint-pack-assignments"), enabled: isAdmin });
  const [report, setReport] = useState<Report | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [packId, setPackId] = useState("");
  const [name, setName] = useState("");
  const [members, setMembers] = useState<string[]>([]);
  const [unitId, setUnitId] = useState("");
  const [agentId, setAgentId] = useState("");
  const [target, setTarget] = useState<"unit" | "agent">("unit");

  async function run(action: () => Promise<unknown>, success: string) {
    setBusy(true); setMessage("");
    try { await action(); setMessage(success); await cache.invalidateQueries(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Unable to save changes");
      if (error instanceof GovernanceError && error.diagnostics.length) setMessage(`${error.message}\n${JSON.stringify(error.diagnostics, null, 2)}`);
    } finally { setBusy(false); }
  }
  if (!isAdmin) return null;
  return <details className="rounded-md border p-4">
    <summary>Advanced: enforcement checks and rule collections</summary>
    <div className="space-y-4 pt-4">
      <p className="text-sm text-muted-foreground">Check compatibility before cutover. Existing enforcement stays active until every conflict and unverified expression is resolved.</p>
      <div className="flex gap-3">
        <Button disabled={busy} variant="outline" onClick={() => void run(async () => setReport(await governanceRequest<Report>("constraint-registry/preflight")), "Preflight complete")}>Check registry</Button>
        <Button disabled={busy || !report?.ok || report.registry_enforced} onClick={() => void run(async () => { await governanceRequest("constraint-registry/activate", "POST"); setReport(await governanceRequest<Report>("constraint-registry/preflight")); }, "Rule enforcement activated")}>Activate registry</Button>
      </div>
      {report && <div role="status"><p>{report.registry_enforced ? "Rule enforcement active" : report.ok ? "Ready for cutover" : "Remediation required"}</p><ul className="space-y-2">{report.diagnostics.map((d, i) => <li key={i} className="rounded border p-3 text-sm"><strong>{d.proposed?.name}</strong><p>{d.message}</p>{d.existing && <p>Existing rule: {d.existing.name}</p>}{d.witness && <pre className="overflow-auto text-xs">{JSON.stringify(d.witness, null, 2)}</pre>}</li>)}</ul></div>}
      <details><summary>Enable or disable rules</summary><div className="space-y-2 pt-2">{constraints.map(c => <div key={c.id} className="flex items-center justify-between gap-3 text-sm"><span>{c.name}</span><Button disabled={busy} size="sm" variant="outline" onClick={() => void run(() => governanceRequest(`constraints/${c.id}/activation`, "PATCH", { enabled: !c.enabled }), "Activation updated; rerun preflight")}>{c.enabled ? "Disable" : "Enable"}</Button></div>)}</div></details>
      <form className="space-y-3 border-t pt-4" onSubmit={e => { e.preventDefault(); void run(() => governanceRequest(packId ? `constraint-packs/${packId}/versions` : "constraint-packs", "POST", { name, constraint_ids: members }), "Collection version saved"); }}>
        <Select aria-label="Rule collection" value={packId} onChange={e => { const pack = packs.find(p => p.id === e.target.value); setPackId(e.target.value); setName(pack?.name ?? ""); setMembers(pack?.constraint_ids ?? []); }}><option value="">Create a rule collection</option>{packs.map(p => <option key={p.id} value={p.id}>{p.name} · v{p.version}</option>)}</Select>
        <Input aria-label="Collection name" value={name} onChange={e => setName(e.target.value)} required />
        <fieldset className="max-h-60 space-y-2 overflow-auto"><legend className="text-sm">Enabled rules</legend>{constraints.filter(c => c.enabled).map(c => <label key={c.id} className="flex gap-2 text-sm"><input type="checkbox" checked={members.includes(c.id)} onChange={e => setMembers(e.target.checked ? [...members, c.id] : members.filter(id => id !== c.id))} />{c.name}</label>)}</fieldset>
        <Button disabled={busy}>Save collection</Button>
      </form>
      {packId && <form className="space-y-3 border-t pt-4" onSubmit={e => { e.preventDefault(); void run(() => governanceRequest("constraint-pack-assignments", "POST", { pack_id: packId, unit_id: target === "unit" ? unitId : null, agent_id: target === "agent" ? agentId : null }), "Collection assigned"); }}>
        <Select aria-label="Assignment target" value={target} onChange={e => setTarget(e.target.value as "unit" | "agent")}><option value="unit">Team</option><option value="agent">Agent</option></Select>
        {target === "unit" ? <Select aria-label="Team" value={unitId} onChange={e => setUnitId(e.target.value)} required><option value="">Choose a team</option>{units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}</Select> : <Input aria-label="Agent ID" placeholder="Agent ID" value={agentId} onChange={e => setAgentId(e.target.value)} required />}
        <Button disabled={busy}>Assign collection</Button>
        {assignments.filter(a => a.pack_id === packId).map(a => <div key={a.id} className="flex justify-between text-sm"><span>{a.unit_id ? units.find(u => u.id === a.unit_id)?.name ?? a.unit_id : a.agent_id}</span><Button type="button" disabled={busy} variant="outline" size="sm" onClick={() => void run(() => governanceRequest(`constraint-pack-assignments/${a.id}`, "DELETE"), "Collection unassigned")}>Remove assignment</Button></div>)}
      </form>}
      {message && <pre role="status" className="whitespace-pre-wrap text-sm">{message}</pre>}
    </div>
  </details>;
}
