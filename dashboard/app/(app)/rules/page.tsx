"use client";
import { useState } from "react";
import { Lock, Pencil, Power, RotateCw, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ConstraintRegistryPanel } from "@/components/constraint-registry-panel";
import { RulePublisher } from "@/components/rule-publisher";
import { MandatoryRuleGroups, RuleExamples } from "@/components/rules/rule-explainer";
import { RuleAssignments } from "@/components/rules/rule-assignments";
import { RuleEditor, RuleHistory } from "@/components/rules/rule-editor";
import { Select } from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { governanceApi, governanceRequest } from "@/lib/governance-api";
import { aegisApi } from "@/lib/api-client";
import { usePermissions } from "@/lib/permissions";
import { ruleSummary } from "@/lib/rule-summary";
import { cn, relativeTime } from "@/lib/utils";
import type { LiveRule, RuleCatalogGroup } from "@/types/domain";

const FALLBACK_GROUP: RuleCatalogGroup = { key: "custom", title: "Other rules", description: "Rules your organization added." };

export default function RulesPage() {
  const cache = useQueryClient();
  const activation = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => governanceRequest(`constraints/${id}/activation`, "PATCH", { enabled }),
    onSuccess: async () => { await cache.invalidateQueries({ queryKey: ["rules"] }); await cache.invalidateQueries({ queryKey: ["governance"] }); await cache.invalidateQueries({ queryKey: ["dashboard"] }); },
  });
  const { data: rules = [], error, isLoading } = useQuery({ queryKey: ["rules"], queryFn: aegisApi.listRules });
  const catalog = useQuery({ queryKey: ["rule-catalog"], queryFn: aegisApi.ruleCatalog, staleTime: Infinity });
  const { data: access } = usePermissions(); const [search, setSearch] = useState(""); const [status, setStatus] = useState("enabled");
  const [view, setView] = useState<"yours" | "mandatory" | "where">("yours");
  const { data: units = [] } = useQuery({ queryKey: ["governance", "units"], queryFn: () => governanceApi.units() });
  // A rule governs nothing until it's applied somewhere; unknown (no access) shows no warning.
  const { data: assignments } = useQuery({ queryKey: ["governance", "assignments"], queryFn: governanceApi.assignments });
  const applied = (id: string) => !assignments || assignments.some(a => a.rule_id === id);
  const removal = useMutation({
    mutationFn: (id: string) => governanceRequest(`rules/${id}`, "DELETE"),
    onSuccess: async () => { await cache.invalidateQueries({ queryKey: ["rules"] }); await cache.invalidateQueries({ queryKey: ["governance"] }); },
  });
  const home = (r: { scope: string; unitId: string | null }) => r.scope === "own" ? "Personal" : r.scope === "team" ? units.find(u => u.id === r.unitId)?.name ?? "Team" : "Company-wide";
  const term = search.trim().toLowerCase();
  const groups = catalog.data?.groups ?? [FALLBACK_GROUP];
  const visible = rules.filter(r => [r.name, r.description ?? ""].join(" ").toLowerCase().includes(term) && (status === "all" || (status === "enabled" ? r.enabled : !r.enabled)));
  const mandatory = (catalog.data?.rules ?? []).filter(r => [r.title, r.summary, r.details].join(" ").toLowerCase().includes(term));
  const groupOf = (rule: LiveRule) => groups.some(g => g.key === rule.category) ? rule.category : "custom";
  const tab = (key: "yours" | "mandatory" | "where", label: string, count?: number) => <button type="button" role="tab" aria-selected={view === key} onClick={() => setView(key)} className={cn("rounded-md px-3 py-1.5 text-sm transition-colors", view === key ? "bg-card font-medium shadow-sm" : "text-muted-foreground hover:text-foreground")}>{label}{count !== undefined && <span className="text-xs text-muted-foreground"> {count}</span>}</button>;
  return <div className="space-y-6">
    <div><h1 className="text-2xl font-semibold">Rules</h1><p className="mt-1 text-sm text-muted-foreground">Understand what your agents can do and where protection applies.</p></div>
    {!access?.can_create_rules && access && <p className="rounded-lg border bg-secondary/30 p-4 text-sm">You can view rules. Ask an admin if you need to create or change them.</p>}
    <RulePublisher />
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div role="tablist" aria-label="Rule sets" className="inline-flex rounded-lg border bg-secondary/50 p-1">{tab("yours", "Your organization's rules", rules.length)}{tab("mandatory", "Mandatory rules", catalog.data?.rules.length ?? 0)}{tab("where", "Where they apply")}</div>
      {view !== "where" && <div className="flex flex-wrap items-end gap-4"><label className="w-72 max-w-full text-sm">Find a rule<Input className="mt-2" placeholder="Search names and descriptions" value={search} onChange={e => setSearch(e.target.value)} /></label>{view === "yours" && <div className="text-sm"><label htmlFor="rules-status">Status</label><Select id="rules-status" className="mt-2" value={status} onChange={e => setStatus(e.target.value)}><option value="enabled">Enabled rules</option><option value="disabled">Disabled rules</option><option value="all">All rules</option></Select></div>}</div>}
    </div>
    {removal.error && <p role="alert" className="text-sm text-destructive">{removal.error instanceof Error ? removal.error.message : "Unable to delete rule"}</p>}
    {activation.error && <p role="alert" className="text-sm text-destructive">{activation.error instanceof Error ? activation.error.message : "Unable to change rule status"}</p>}
    {view === "where" ? <RuleAssignments /> : view === "yours" ? <>
      {error && <p role="alert" className="text-destructive">{error instanceof Error ? error.message : "Unable to load rules"}</p>}
      {isLoading && <p>Loading rules…</p>}
      {!isLoading && !visible.length && <p className="rounded-lg border p-6 text-muted-foreground">{search ? "No rules match your search." : "No rules yet. Ask the assistant to draft one, or create one above. Mandatory rules already protect every agent."}</p>}
      <div className="space-y-8">{groups.map(group => {
        const members = visible.filter(rule => groupOf(rule) === group.key);
        if (!members.length) return null;
        return <section key={group.key} aria-labelledby={`yours-${group.key}`}>
          <h2 id={`yours-${group.key}`} className="font-semibold">{group.title}</h2>
          <div className="mt-3 divide-y rounded-lg border bg-card">{members.map(rule => <RuleCard key={rule.id} rule={rule} groups={groups} home={home(rule)} applied={applied(rule.id)} onApply={() => setView("where")} busy={activation.isPending && activation.variables?.id === rule.id} pending={activation.isPending || removal.isPending} onToggle={() => activation.mutate({ id: rule.id, enabled: !rule.enabled })} onDelete={() => { if (window.confirm(`Delete “${rule.name}”? It stops applying everywhere it's assigned.`)) removal.mutate(rule.id); }} />)}</div>
        </section>;
      })}</div>
    </> : <>
      <p className="rounded-lg border bg-secondary/30 p-4 text-sm leading-6">These rules protect every agent in every organization and can&rsquo;t be turned off. Your own rules add to them. Where a rule that blocks and a rule that asks for review both apply to the same action, the block wins.</p>
      {catalog.error && <p role="alert" className="text-destructive">{catalog.error instanceof Error ? catalog.error.message : "Unable to load mandatory rules"}</p>}
      {catalog.isLoading && <p>Loading mandatory rules…</p>}
      {catalog.data && !mandatory.length && <p className="rounded-lg border p-6 text-muted-foreground">No mandatory rules match your search.</p>}
      {catalog.data && <MandatoryRuleGroups groups={catalog.data.groups} rules={mandatory} />}
    </>}
    <ConstraintRegistryPanel />
  </div>;
}

function RuleCard({ rule, groups, home, applied, onApply, busy, pending, onToggle, onDelete }: { rule: LiveRule; groups: RuleCatalogGroup[]; home: string; applied: boolean; onApply: () => void; busy: boolean; pending: boolean; onToggle: () => void; onDelete: () => void }) {
  const summary = ruleSummary(rule.dslSource);
  const [editing, setEditing] = useState(false); const [historyOpen, setHistoryOpen] = useState(false);
  const changedBy = rule.updatedByEmail && rule.updatedByEmail !== rule.createdByEmail ? rule.updatedByEmail : null;
  return <article className="p-5">
    <div className="flex flex-wrap items-start justify-between gap-3"><div className="min-w-0"><h3 className="font-semibold break-words">{rule.name.replaceAll("-", " ")}</h3><p className="mt-2 text-sm leading-6 text-muted-foreground break-words">{rule.description ?? summary.summary}</p></div><div className="flex shrink-0 items-center gap-2"><Badge className="h-8 w-24 shrink-0 justify-center" variant={rule.enabled ? "success" : "secondary"}>{rule.enabled ? "Enabled" : "Disabled"}</Badge>{rule.canEdit && !rule.fromAegis && <Button size="sm" variant="outline" className="h-8 shrink-0" aria-label={`Edit ${rule.name}`} aria-expanded={editing} disabled={pending} onClick={() => setEditing(!editing)}><Pencil />Edit</Button>}{rule.canEdit && <Button size="sm" variant="outline" className="h-8 w-24 shrink-0" aria-label={`${rule.enabled ? "Disable" : "Enable"} ${rule.name}`} disabled={pending} onClick={onToggle}>{busy ? <RotateCw className="animate-spin" /> : <Power />}{rule.enabled ? "Disable" : "Enable"}</Button>}{rule.canDelete && <Button size="sm" variant="ghost" className="h-8 shrink-0" aria-label={`Delete ${rule.name}`} disabled={pending} onClick={onDelete}><Trash2 />Delete</Button>}</div></div>
    <div className="mt-3 flex flex-wrap items-center gap-4 text-xs text-muted-foreground"><Badge variant="outline">{home}</Badge>{rule.fromAegis ? <Badge variant="secondary">From AEGIS</Badge> : null}{rule.scope === "company" && !rule.canEdit ? <span className="flex items-center gap-1"><Lock className="h-3.5 w-3.5" />Set by IT</span> : null}<span>{summary.effect}</span><span>Version {rule.version}</span><span>Updated {rule.updatedAt ? relativeTime(rule.updatedAt) : "—"}</span><span>Created by {rule.createdByEmail ?? "unknown"}</span>{changedBy && <span>Last changed by {changedBy}</span>}</div>
    {rule.enabled && !applied && <div role="status" className="mt-3 flex flex-wrap items-center gap-3 rounded-lg border border-warn/40 bg-warn/10 p-3 text-sm"><Badge variant="warning">Not applied to anyone</Badge><span className="text-muted-foreground">Enabled, but no team, agent or person has this rule yet, so it checks nothing.</span><Button size="sm" variant="outline" className="h-8" onClick={onApply}>Apply it</Button></div>}
    {editing && <RuleEditor rule={rule} groups={groups} onDone={() => setEditing(false)} />}
    {rule.description && <p className="mt-3 text-xs text-muted-foreground"><span className="font-medium text-foreground/80">What it checks:</span> {summary.summary}</p>}
    {rule.examples.length > 0 && <details className="mt-4 text-sm"><summary className="cursor-pointer text-primary">Examples</summary><div className="mt-3"><RuleExamples examples={rule.examples} /></div></details>}
    <details className="mt-4 text-sm" onToggle={e => setHistoryOpen(e.currentTarget.open)}><summary className="cursor-pointer text-primary">Version history</summary>{historyOpen && <RuleHistory ruleId={rule.id} />}</details>
    <details className="mt-4 text-sm"><summary className="cursor-pointer text-primary">Technical details</summary><p className="mt-3 break-all text-xs text-muted-foreground">Rule ID: {rule.shapeIri}</p><pre className="mt-3 overflow-auto whitespace-pre-wrap rounded border bg-background p-3 text-xs">{rule.dslSource}</pre></details>
  </article>;
}
