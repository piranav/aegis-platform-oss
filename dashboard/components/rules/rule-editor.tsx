"use client";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { GovernanceError, governanceApi, governanceRequest, type RuleChanges } from "@/lib/governance-api";
import { relativeTime } from "@/lib/utils";
import type { LiveRule, RuleCatalogGroup } from "@/types/domain";

/** Change a rule in place. A new name or source publishes a new version; the description changes as is. */
export function RuleEditor({ rule, groups, onDone }: { rule: LiveRule; groups: RuleCatalogGroup[]; onDone: () => void }) {
  const cache = useQueryClient();
  const [name, setName] = useState(rule.name); const [description, setDescription] = useState(rule.description ?? "");
  const [category, setCategory] = useState(rule.category); const [source, setSource] = useState(rule.dslSource);
  const [status, setStatus] = useState(""); const [failure, setFailure] = useState(false);
  const changes: RuleChanges = {
    ...(name.trim() !== rule.name ? { name: name.trim() } : {}),
    ...(source.trim() !== rule.dslSource.trim() ? { dsl_source: source } : {}),
    ...(description.trim() !== (rule.description ?? "") ? { description: description.trim() || null } : {}),
    ...(category !== rule.category ? { category } : {}),
  };
  const changed = Object.keys(changes).length > 0;
  const fail = (e: unknown) => { setFailure(true); setStatus(e instanceof GovernanceError ? [e.message, ...e.diagnostics.map(d => d.message)].join("\n") : e instanceof Error ? e.message : "Unable to save changes"); };
  const check = useMutation({
    mutationFn: () => governanceRequest("constraints/validate", "POST", { name: name.trim(), dsl_source: source, constraint_id: rule.id }),
    onMutate: () => { setStatus(""); setFailure(false); },
    onSuccess: () => setStatus("Rule checked: no conflicts with your other active rules."),
    onError: fail,
  });
  const save = useMutation({
    mutationFn: () => governanceApi.updateRule(rule.id, changes),
    onMutate: () => { setStatus(""); setFailure(false); },
    onSuccess: async () => { await cache.invalidateQueries({ queryKey: ["rules"] }); await cache.invalidateQueries({ queryKey: ["governance"] }); onDone(); },
    onError: fail,
  });
  const busy = check.isPending || save.isPending;
  return <form className="mt-4 space-y-4 rounded-lg border bg-secondary/20 p-4" onSubmit={e => { e.preventDefault(); if (changed) save.mutate(); }}>
    <div className="grid gap-4 md:grid-cols-2">
      <div><Label htmlFor={`rule-name-${rule.id}`}>Rule name</Label><Input id={`rule-name-${rule.id}`} value={name} onChange={e => setName(e.target.value)} required maxLength={120} /></div>
      <div><Label htmlFor={`rule-group-${rule.id}`}>Group</Label><Select id={`rule-group-${rule.id}`} value={groups.some(g => g.key === category) ? category : "custom"} onChange={e => setCategory(e.target.value)}>{groups.map(g => <option key={g.key} value={g.key}>{g.title}</option>)}{!groups.some(g => g.key === "custom") && <option value="custom">Other rules</option>}</Select></div>
    </div>
    <div><Label htmlFor={`rule-description-${rule.id}`}>What it does, in plain language</Label><Textarea id={`rule-description-${rule.id}`} value={description} onChange={e => setDescription(e.target.value)} maxLength={1200} /></div>
    <div><Label htmlFor={`rule-source-${rule.id}`}>Rule source</Label><Textarea id={`rule-source-${rule.id}`} className="min-h-40 font-mono text-xs" value={source} onChange={e => setSource(e.target.value)} required /><p className="mt-1 text-xs text-muted-foreground">Changing the name or source publishes version {rule.version + 1}. You can also ask the assistant to make the change for you.</p></div>
    <div className="flex flex-wrap gap-3"><Button type="button" variant="outline" disabled={busy || !source.trim()} onClick={() => check.mutate()}>Check rule</Button><Button disabled={busy || !changed}>Save changes</Button><Button type="button" variant="ghost" disabled={busy} onClick={onDone}>Cancel</Button></div>
    {status && <p role={failure ? "alert" : "status"} className={`whitespace-pre-wrap text-sm ${failure ? "text-destructive" : "text-muted-foreground"}`}>{status}</p>}
  </form>;
}

/** Every published version of a rule, newest first, with who published it. */
export function RuleHistory({ ruleId }: { ruleId: string }) {
  const { data = [], error, isLoading } = useQuery({ queryKey: ["governance", "rule-versions", ruleId], queryFn: () => governanceApi.ruleVersions(ruleId) });
  if (isLoading) return <p className="mt-3 text-xs text-muted-foreground">Loading history…</p>;
  if (error) return <p role="alert" className="mt-3 text-xs text-destructive">{error instanceof Error ? error.message : "Unable to load history"}</p>;
  return <ol className="mt-3 space-y-1 text-xs text-muted-foreground">{data.map(v => <li key={v.version}><span className="font-medium text-foreground/80">Version {v.version}</span> · {v.created_by_email ?? "Unknown author"}{v.created_at ? ` · ${relativeTime(v.created_at)}` : ""}</li>)}</ol>;
}
