"use client";

import { AlertTriangle, Check, Copy, RotateCw } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";
import { useMutation, useQueryClient, useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { agentSetupSnippetTitle, buildAgentSetupSnippet } from "@/lib/agent-setup-snippets";
import { governanceApi } from "@/lib/governance-api";
import { aegisApi, getAegisApiUrl } from "@/lib/api-client";
import type { AgentCreatedKey, AgentFramework } from "@/types/domain";

export default function NewAgentPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [unitId, setUnitId] = React.useState("");
  const [ownerId, setOwnerId] = React.useState("");
  const [ruleIds, setRuleIds] = React.useState<string[]>([]);
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const admin = ["owner", "it_admin", "admin"].includes(me?.role ?? "");
  const { data: units = [], error: unitsError } = useQuery({ queryKey: ["governance", "create-units"], queryFn: () => governanceApi.units("agent.create") });
  const { data: members = [] } = useQuery({ queryKey: ["governance", "members"], queryFn: governanceApi.members, enabled: admin });
  const { data: inherited } = useQuery({ queryKey: ["governance", "unit-policies", unitId], queryFn: () => governanceApi.unitPolicies(unitId), enabled: !!unitId });
  const { data: rules = [] } = useQuery({ queryKey: ["governance", "rules"], queryFn: governanceApi.rules });
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [framework, setFramework] = React.useState<AgentFramework>("openai-agents");
  const [createdKey, setCreatedKey] = React.useState<AgentCreatedKey | null>(null);
  const [copied, setCopied] = React.useState(false);
  const [savedConfirmed, setSavedConfirmed] = React.useState(false);
  const [closeAttempted, setCloseAttempted] = React.useState(false);

  const createMutation = useMutation({
    mutationFn: aegisApi.createAgent,
    onSuccess: (result) => {
      setCreatedKey(result.key);
      queryClient.invalidateQueries({ queryKey: ["agents"] });
    }
  });

  function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    createMutation.mutate({
      name,
      description,
      framework,
      unit_id: unitId,
      owner_id: ownerId || me?.id,
      rule_ids: ruleIds
    });
  }

  async function copyKey() {
    if (!createdKey) return;
    await navigator.clipboard.writeText(createdKey.apiKey);
    setCopied(true);
  }

  function closeKeyModal() {
    if (!savedConfirmed) {
      setCloseAttempted(true);
      return;
    }
    setCreatedKey(null);
    setCopied(false);
    setSavedConfirmed(false);
    setCloseAttempted(false);
    router.push("/agents");
  }

  const setupSnippet =
    createdKey &&
    buildAgentSetupSnippet({
      framework,
      apiUrl: getAegisApiUrl(),
      apiKey: createdKey.apiKey,
      agentName: name || "registered-agent"
    });

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-normal">Connect an agent</h1>
        <p className="text-sm text-muted-foreground">Choose a team, review inherited rules, and generate a connection key.</p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Agent Details</CardTitle>
          <CardDescription>Your team determines which rules the agent inherits. You will connect the agent after saving.</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="space-y-5" onSubmit={onSubmit}>
            {unitsError && <p role="alert">{String(unitsError)}</p>}
            <div className="grid gap-2"><Label htmlFor="team">Department or team</Label><Select id="team" value={unitId} onChange={e => setUnitId(e.target.value)} required><option value="">Select an authorized team</option>{units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}</Select></div>
            <div className="grid gap-2"><Label htmlFor="owner">Accountable owner</Label>{admin ? <Select id="owner" value={ownerId || me?.id || ""} onChange={e => setOwnerId(e.target.value)} required>{members.filter(m => m.active).map(m => <option key={m.id} value={m.user_id}>{m.email}</option>)}</Select> : <Input id="owner" value={me?.email ?? ""} readOnly />}</div>
            <fieldset className="space-y-2"><legend>Inherited rules</legend><p className="text-sm text-muted-foreground">These rules are managed by IT and inherited from the selected team.</p>{inherited?.policies.map(p => <label className="flex gap-2" key={p.assignment_id}><input type="checkbox" checked disabled />{p.name} · inherited</label>)}</fieldset>
            <fieldset className="space-y-2"><legend>Additional rules</legend>{rules.filter(r => r.enabled && !inherited?.policies.some(p => p.rule_id === r.id)).map(r => <label className="flex gap-2" key={r.id}><input type="checkbox" checked={ruleIds.includes(r.id)} onChange={e => setRuleIds(e.target.checked ? [...ruleIds, r.id] : ruleIds.filter(id => id !== r.id))} />{r.name}</label>)}</fieldset>
            {createMutation.error ? (
              <p className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
                {createMutation.error instanceof Error ? createMutation.error.message : "Unable to register agent"}
              </p>
            ) : null}
            <div className="grid gap-2">
              <Label htmlFor="name">Name</Label>
              <Input id="name" value={name} onChange={(event) => setName(event.target.value)} placeholder="production-bank-bot" required />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="framework">Framework</Label>
              <Select id="framework" value={framework} onChange={(event) => setFramework(event.target.value as AgentFramework)}>
                <option value="openai-agents">OpenAI Agents</option>
                <option value="claude">Claude Agent SDK</option>
                <option value="openclaw">OpenClaw</option>
                <option value="custom">Custom</option>
              </Select>
            </div>
            <div className="grid gap-2">
              <Label htmlFor="description">Description</Label>
              <Textarea
                id="description"
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="What tools and workflows does this agent operate?"
                required
              />
            </div>
            <div className="flex justify-end gap-2">
              <Button asChild variant="outline">
                <Link href="/agents">Cancel</Link>
              </Button>
              <Button type="submit" disabled={createMutation.isPending}>
                {createMutation.isPending ? <RotateCw className="animate-spin" /> : null}
                Generate API key
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Dialog
        open={Boolean(createdKey)}
        onOpenChange={(open) => {
          if (!open) closeKeyModal();
        }}
        title="API key generated"
        description="This key is shown once. Store it in the agent runtime environment before closing."
      >
        <div className="space-y-5">
          <div className="flex gap-3 rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-100">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <p>You will not see this API key again. Copy it now before returning to the agent list.</p>
          </div>
          <div className="rounded-md border bg-background p-3 font-mono text-sm break-all">{createdKey?.apiKey}</div>
          {setupSnippet ? (
            <div className="space-y-2">
              <div className="text-sm font-medium">{agentSetupSnippetTitle(framework)}</div>
              <pre className="max-h-72 overflow-auto rounded-md border bg-background p-3 text-xs text-muted-foreground">{setupSnippet}</pre>
            </div>
          ) : null}
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={savedConfirmed} onChange={(event) => setSavedConfirmed(event.target.checked)} />
            I have copied and stored this key.
          </label>
          {closeAttempted && !savedConfirmed ? <p className="text-sm text-destructive">Confirm that the key is saved before closing.</p> : null}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={copyKey}>
              {copied ? <Check /> : <Copy />}
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button onClick={closeKeyModal} disabled={!savedConfirmed}>
              Done
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
