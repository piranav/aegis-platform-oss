"use client";

import { AgentPolicyPanel } from "@/components/agents-policy-panel";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Check, Copy, KeyRound, Power, RotateCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import * as React from "react";

import { DecisionBadge } from "@/components/audit/decision-badge";
import { AgentDependenciesCard } from "@/components/inventory/agent-dependencies-card";
import { AgentTokenDrivers } from "@/components/tokenomics/agent-token-drivers";
import { SessionsTable } from "@/components/sessions/sessions-table";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { agentSetupSnippetTitle, buildAgentSetupSnippet } from "@/lib/agent-setup-snippets";
import { aegisApi, getAegisApiUrl } from "@/lib/api-client";
import { telemetryApi } from "@/lib/telemetry-api";
import { formatNumber, formatPercent, relativeTime } from "@/lib/utils";
import type { AgentApiKey, AgentCreatedKey, AgentStatus } from "@/types/domain";

export default function AgentDetailPage() {
  const params = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const agentId = params.id;
  const [keyToRevoke, setKeyToRevoke] = React.useState<AgentApiKey | null>(null);
  const [createdKey, setCreatedKey] = React.useState<AgentCreatedKey | null>(null);
  const [copied, setCopied] = React.useState(false);
  const [savedConfirmed, setSavedConfirmed] = React.useState(false);
  const [closeAttempted, setCloseAttempted] = React.useState(false);

  const agentQuery = useQuery({ queryKey: ["agents", agentId], queryFn: () => aegisApi.getAgent(agentId) });
  const keysQuery = useQuery({ queryKey: ["agents", agentId, "keys"], queryFn: () => aegisApi.listAgentKeys(agentId), enabled: !!agentQuery.data?.capabilities?.includes("agent.keys") });
  const decisionsQuery = useQuery({
    queryKey: ["agents", agentId, "decisions"],
    enabled: !!agentQuery.data?.capabilities?.includes("audit.read"),
    queryFn: () => aegisApi.listAgentDecisions(agentId)
  });

  const sessionsQuery = useQuery({
    queryKey: ["sessions", { agentId, recent: true }],
    enabled: !!agentQuery.data?.capabilities?.includes("audit.read"),
    queryFn: () => telemetryApi.listSessions({ agentId, includeEmpty: false, limit: 5 })
  });

  const refreshAgent = () => {
    queryClient.invalidateQueries({ queryKey: ["agents"] });
    queryClient.invalidateQueries({ queryKey: ["agents", agentId] });
    queryClient.invalidateQueries({ queryKey: ["agents", agentId, "keys"] });
    queryClient.invalidateQueries({ queryKey: ["agents", agentId, "decisions"] });
  };

  const statusMutation = useMutation({
    mutationFn: (status: "active" | "disabled" | "archived") => aegisApi.updateAgentStatus(agentId, status),
    onSuccess: refreshAgent
  });
  const rotateMutation = useMutation({
    mutationFn: () => aegisApi.rotateAgentKey(agentId),
    onSuccess: (key) => {
      setCreatedKey(key);
      setCopied(false);
      setSavedConfirmed(false);
      setCloseAttempted(false);
      refreshAgent();
    }
  });
  const revokeMutation = useMutation({
    mutationFn: (keyId: string) => aegisApi.revokeKey(keyId),
    onSuccess: () => {
      setKeyToRevoke(null);
      refreshAgent();
    }
  });

  const agent = agentQuery.data;
  const decisions = decisionsQuery.data;
  const keys = keysQuery.data ?? [];
  const activeKeys = keys.filter((key) => !key.revokedAt).length;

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
  }

  if (agentQuery.isLoading) {
    return <p className="text-sm text-muted-foreground">Loading agent...</p>;
  }

  if (agentQuery.error || !agent) {
    return (
      <div className="space-y-4">
        <Button asChild variant="outline">
          <Link href="/agents">
            <ArrowLeft />
            Back to agents
          </Link>
        </Button>
        <Card>
          <CardHeader>
            <CardTitle>Agent not found</CardTitle>
            <CardDescription>{agentQuery.error instanceof Error ? agentQuery.error.message : "The agent could not be loaded."}</CardDescription>
          </CardHeader>
        </Card>
      </div>
    );
  }

  const nextStatus = agent.status === "active" ? "disabled" : "active";
  const setupSnippet =
    createdKey &&
    buildAgentSetupSnippet({
      framework: agent.framework,
      apiUrl: getAegisApiUrl(),
      apiKey: createdKey.apiKey,
      agentName: agent.name
    });

  return (
    <div className="space-y-6">
      <AgentPolicyPanel agentId={agentId} />
      <div className="flex flex-col justify-between gap-4 lg:flex-row lg:items-center">
        <div>
          <Button asChild variant="ghost" className="mb-3 px-0">
            <Link href="/agents">
              <ArrowLeft />
              Back to agents
            </Link>
          </Button>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-normal">{agent.name}</h1>
            <StatusBadge status={agent.status} />
            <Badge variant="outline">{agent.framework}</Badge>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">{agent.description || "No description"}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => statusMutation.mutate(nextStatus)} disabled={statusMutation.isPending || !agent.capabilities?.includes("agent.operate")}>
            {statusMutation.isPending ? <RotateCw className="animate-spin" /> : <Power />}
            {nextStatus === "disabled" ? "Disable" : "Enable"}
          </Button>
          <Button onClick={() => rotateMutation.mutate()} disabled={rotateMutation.isPending || !agent.capabilities?.includes("agent.keys")}>
            {rotateMutation.isPending ? <RotateCw className="animate-spin" /> : <KeyRound />}
            Rotate key
          </Button>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-4">
        <Stat title="Total decisions" value={formatNumber(decisions?.totalDecisions ?? agent.totalDecisions)} />
        <Stat title="Violation rate" value={formatPercent(decisions?.violationRate ?? agent.violationRate)} />
        <Stat title="Active keys" value={formatNumber(activeKeys)} />
        <Stat title="Last seen" value={agent.lastSeen ? relativeTime(agent.lastSeen) : "Never"} />
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>Recent Decisions</CardTitle>
              <CardDescription>Latest audit cache rows attributed to this agent.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              {decisionsQuery.error ? <p className="text-sm text-destructive">{errorMessage(decisionsQuery.error)}</p> : null}
              {decisionsQuery.isLoading ? <p className="text-sm text-muted-foreground">Loading decisions...</p> : null}
              {decisions && decisions.recentDecisions.length === 0 ? (
                <p className="text-sm text-muted-foreground">No decisions have been mirrored into the audit cache yet.</p>
              ) : null}
              {decisions?.recentDecisions.map((decision) => (
                <div key={decision.id} className="rounded-md border p-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className="font-medium">{decision.toolName}</div>
                      <div className="mt-1 text-xs text-muted-foreground">
                        {decision.actionTypes.join(", ") || "Unclassified"} · {relativeTime(decision.timestamp)}
                      </div>
                    </div>
                    <DecisionBadge decision={decision.decision} />
                  </div>
                  {decision.violations.length ? (
                    <div className="mt-3 space-y-2">
                      {decision.violations.map((violation) => (
                        <div key={violation} className="rounded-md bg-secondary px-3 py-2 text-sm">
                          {violation}
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              ))}
            </CardContent>
          </Card>

          {agent.capabilities?.includes("audit.read") ? (
            <Card>
              <CardHeader className="flex flex-row items-start justify-between gap-4 space-y-0">
                <div>
                  <CardTitle>Recent Sessions</CardTitle>
                  <CardDescription>Runs reported by this agent, with model and tool activity.</CardDescription>
                </div>
                <Button asChild variant="outline" size="sm">
                  <Link href={`/sessions?agent=${agentId}`}>View all</Link>
                </Button>
              </CardHeader>
              <CardContent className="overflow-x-auto">
                {sessionsQuery.error ? <p className="mb-4 text-sm text-destructive">{errorMessage(sessionsQuery.error)}</p> : null}
                <SessionsTable
                  sessions={sessionsQuery.data?.sessions ?? []}
                  isLoading={sessionsQuery.isLoading}
                  showAgent={false}
                  emptyMessage="No sessions yet. Enable telemetry in the agent's Aegis SDK setup to report them."
                />
              </CardContent>
            </Card>
          ) : null}

          {agent.capabilities?.includes("audit.read") ? <AgentTokenDrivers agentId={agentId} /> : null}

          {agent.capabilities?.includes("audit.read") ? <AgentDependenciesCard agentId={agentId} /> : null}

          <Card>
            <CardHeader>
              <CardTitle>API Keys</CardTitle>
              <CardDescription>Prefixes are safe to display; full keys are only shown at creation.</CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              {keysQuery.error ? <p className="mb-4 text-sm text-destructive">{errorMessage(keysQuery.error)}</p> : null}
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Prefix</TableHead>
                    <TableHead>Scopes</TableHead>
                    <TableHead>Last used</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Action</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {keysQuery.isLoading ? (
                    <TableRow>
                      <TableCell colSpan={5} className="text-muted-foreground">
                        Loading keys...
                      </TableCell>
                    </TableRow>
                  ) : null}
                  {!keysQuery.isLoading && keys.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={5} className="text-muted-foreground">
                        No keys found for this agent.
                      </TableCell>
                    </TableRow>
                  ) : null}
                  {keys.map((key) => (
                    <TableRow key={key.id}>
                      <TableCell className="font-mono">{key.prefix}</TableCell>
                      <TableCell>{key.scopes.join(", ")}</TableCell>
                      <TableCell>{key.lastUsedAt ? relativeTime(key.lastUsedAt) : "Never"}</TableCell>
                      <TableCell>{key.revokedAt ? <Badge variant="secondary">revoked</Badge> : <Badge variant="success">active</Badge>}</TableCell>
                      <TableCell className="text-right">
                        <Button size="sm" variant="destructive" disabled={Boolean(key.revokedAt)} onClick={() => setKeyToRevoke(key)}>
                          <Trash2 />
                          Revoke
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardHeader>
            <CardTitle>Violation Breakdown</CardTitle>
            <CardDescription>Grouped by policy message for this agent.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {(decisions?.violationBreakdown.length ? decisions.violationBreakdown : agent.violationBreakdown).length === 0 ? (
              <p className="text-sm text-muted-foreground">No violations recorded.</p>
            ) : null}
            {(decisions?.violationBreakdown.length ? decisions.violationBreakdown : agent.violationBreakdown).map((item) => (
              <div key={item.label} className="rounded-md border p-3">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-sm">{item.label}</span>
                  <Badge variant="warning">{item.count}</Badge>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      </div>

      <Dialog
        open={Boolean(createdKey)}
        onOpenChange={(open) => {
          if (!open) closeKeyModal();
        }}
        title="New API key generated"
        description="This rotated key is shown once. Store it before closing."
      >
        <div className="space-y-5">
          <div className="flex gap-3 rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-100">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <p>You will not see this API key again. Revoke old keys after updating the agent runtime.</p>
          </div>
          <div className="rounded-md border bg-background p-3 font-mono text-sm break-all">{createdKey?.apiKey}</div>
          {setupSnippet ? (
            <div className="space-y-2">
              <div className="text-sm font-medium">{agentSetupSnippetTitle(agent.framework)}</div>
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

      <Dialog
        open={Boolean(keyToRevoke)}
        onOpenChange={(open) => {
          if (!open) setKeyToRevoke(null);
        }}
        title="Revoke API key"
        description="Revocation is immediate. Requests using this key will fail authentication."
      >
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Revoke key prefix <span className="font-mono text-foreground">{keyToRevoke?.prefix}</span>?
          </p>
          {revokeMutation.error ? <p className="text-sm text-destructive">{errorMessage(revokeMutation.error)}</p> : null}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setKeyToRevoke(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={revokeMutation.isPending || !keyToRevoke}
              onClick={() => {
                if (keyToRevoke) revokeMutation.mutate(keyToRevoke.id);
              }}
            >
              {revokeMutation.isPending ? <RotateCw className="animate-spin" /> : <Trash2 />}
              Revoke
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}

function Stat({ title, value }: { title: string; value: string }) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardDescription>{title}</CardDescription>
        <CardTitle className="text-2xl">{value}</CardTitle>
      </CardHeader>
    </Card>
  );
}

function StatusBadge({ status }: { status: AgentStatus }) {
  if (status === "active") return <Badge variant="success">active</Badge>;
  if (status === "disabled") return <Badge variant="secondary">disabled</Badge>;
  if (status === "archived") return <Badge variant="outline">archived</Badge>;
  return <Badge variant="warning">idle</Badge>;
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Request failed";
}
