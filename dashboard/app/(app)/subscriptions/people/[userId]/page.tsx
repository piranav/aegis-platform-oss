"use client";

import { useQueries, useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import * as React from "react";

import { COMPONENT_KINDS, DependencyStatusBadge, KIND_ORDER, KindIcon } from "@/components/inventory/component-kind";
import { DependencyTree } from "@/components/inventory/dependency-tree";
import { AssistantSessions } from "@/components/sessions/assistant-sessions";
import { AgentTokenDrivers } from "@/components/tokenomics/agent-token-drivers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { governanceApi, type Subscription } from "@/lib/governance-api";
import { SUBSCRIPTION_STATUS as STATUS, displayStatus, statusHint } from "@/lib/subscription-status";
import { dependencySource, flattenDependencies, inventoryApi } from "@/lib/inventory-api";
import { cn, formatNumber, relativeTime } from "@/lib/utils";
import type { AgentInventory, ComponentKind, DependencyNode } from "@/types/domain";

/** What a person's assistants can reach; built-in assistant tools are left to the per-assistant view. */
const MATRIX_KINDS: ComponentKind[] = ["mcp_server", "connector", "plugin", "skill", "subagent", "model"];

interface MatrixRow {
  key: string;
  kind: ComponentKind;
  name: string;
  componentId: string;
  sources: string[];
  description: string | null;
  byAssistant: Map<string, DependencyNode>;
  uses: number;
  lastUsedAt: string | null;
}

export default function PersonPage() {
  const { userId } = useParams<{ userId: string }>();
  const personQuery = useQuery({ queryKey: ["subscriptions", "people", userId], queryFn: () => governanceApi.person(userId) });
  const assistants = React.useMemo(() => personQuery.data?.assistants ?? [], [personQuery.data]);
  const inventories = useQueries({
    queries: assistants.map((assistant) => ({
      queryKey: ["inventory", "agent", assistant.agent_id, { includeRemoved: false }],
      queryFn: () => inventoryApi.agentInventory(assistant.agent_id)
    }))
  });
  const [tab, setTab] = React.useState<string>("");
  const [kind, setKind] = React.useState<ComponentKind | "">("");

  const loaded = inventories.map((query) => query.data);
  const matrix = React.useMemo(() => buildMatrix(assistants, loaded), [assistants, loaded]);

  if (personQuery.isLoading) return <p className="text-sm text-muted-foreground">Loading person...</p>;
  if (personQuery.error || !personQuery.data) {
    return (
      <div className="space-y-4">
        <BackLink />
        <Card>
          <CardHeader>
            <CardTitle>Person not found</CardTitle>
            <CardDescription>{personQuery.error instanceof Error ? personQuery.error.message : "They have no assistant subscriptions."}</CardDescription>
          </CardHeader>
        </Card>
      </div>
    );
  }

  const person = personQuery.data;
  const activeTab = assistants.some((a) => a.id === tab) ? tab : assistants[0]?.id;
  const activeIndex = assistants.findIndex((a) => a.id === activeTab);
  const active = assistants[activeIndex];
  const activeInventory = loaded[activeIndex];
  const rows = matrix.filter((row) => !kind || row.kind === kind);
  const shadow = matrix.filter((row) => [...row.byAssistant.values()].some((node) => node.status === "undeclared")).length;
  const count = (k: ComponentKind) => matrix.filter((row) => row.kind === k).length;
  // Skills mostly arrive inside plugins, so count every distinct skill, not just top-level ones.
  const skills = new Set(loaded.flatMap((inventory) => flattenDependencies(inventory?.dependencies ?? []).filter((n) => n.kind === "skill").map((n) => n.path))).size;

  return (
    <div className="space-y-6">
      <BackLink />
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm text-primary">{assistants[0]?.unit_name ?? "Team"}</p>
          <h1 className="mt-1 break-all text-2xl font-semibold">{person.email}</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Coding assistants this person uses, and everything they are connected to: MCP servers, plugins, skills, and models.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {assistants.map((assistant) => (
            <span key={assistant.id} className="inline-flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-sm">
              {assistant.tool_label}
              <Badge variant={STATUS[displayStatus(assistant)].variant} title={statusHint(displayStatus(assistant))}>{STATUS[displayStatus(assistant)].label}</Badge>
            </span>
          ))}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <Metric label="Assistants" value={assistants.length} detail={assistants.map((a) => a.tool_label).join(" · ")} />
        <Metric label="MCP servers" value={count("mcp_server") + count("connector")} detail="Across all assistants" />
        <Metric label="Plugins" value={count("plugin")} detail="Enabled in assistant settings" />
        <Metric label="Skills" value={skills} detail="Including plugin skills" />
        <Metric label="Undeclared in use" value={shadow} detail="Used, not in config" tone={shadow ? "warn" : undefined} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Across assistants</CardTitle>
          <CardDescription>
            One row per component, with its status in each assistant. Scanned from the assistant&apos;s configuration at session start and confirmed by
            governed tool calls.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <Filter active={kind === ""} onClick={() => setKind("")}>
              All · {matrix.length}
            </Filter>
            {MATRIX_KINDS.filter((k) => count(k)).map((k) => (
              <Filter key={k} active={kind === k} onClick={() => setKind(k)}>
                <KindIcon kind={k} className="h-3.5 w-3.5" />
                {COMPONENT_KINDS[k].plural} · {count(k)}
              </Filter>
            ))}
          </div>
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Component</TableHead>
                  <TableHead>Kind</TableHead>
                  {assistants.map((assistant) => (
                    <TableHead key={assistant.id}>{assistant.tool_label}</TableHead>
                  ))}
                  <TableHead className="text-right">Uses</TableHead>
                  <TableHead className="text-right">Last used</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {inventories.some((q) => q.isLoading) ? (
                  <TableRow>
                    <TableCell colSpan={4 + assistants.length} className="text-muted-foreground">
                      Loading inventory...
                    </TableCell>
                  </TableRow>
                ) : null}
                {!inventories.some((q) => q.isLoading) && rows.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={4 + assistants.length} className="text-muted-foreground">
                      Nothing reported yet. The plugin reports each assistant&apos;s configuration at the start of its next session.
                    </TableCell>
                  </TableRow>
                ) : null}
                {rows.map((row) => (
                  <TableRow key={row.key}>
                    <TableCell className="max-w-[26rem]">
                      <Link href={`/dependencies/${row.componentId}`} className="flex items-center gap-2 font-medium hover:underline">
                        <KindIcon kind={row.kind} className="h-4 w-4 shrink-0 text-muted-foreground" />
                        <span className="truncate">{row.name}</span>
                      </Link>
                      {row.description ? <p className="ml-6 line-clamp-1 text-xs text-muted-foreground">{row.description}</p> : null}
                      {row.sources.length ? (
                        <div className="ml-6 mt-1 flex flex-wrap gap-1">
                          {row.sources.map((source) => (
                            <span key={source} className="rounded-sm border border-border/70 px-1.5 py-0.5 text-[0.65rem] text-muted-foreground">
                              {source}
                            </span>
                          ))}
                        </div>
                      ) : null}
                    </TableCell>
                    <TableCell className="text-muted-foreground">{COMPONENT_KINDS[row.kind].label}</TableCell>
                    {assistants.map((assistant) => {
                      const node = row.byAssistant.get(assistant.id);
                      return <TableCell key={assistant.id}>{node ? <DependencyStatusBadge status={node.status} /> : <span className="text-muted-foreground">—</span>}</TableCell>;
                    })}
                    <TableCell className="text-right tabular-nums">{formatNumber(row.uses)}</TableCell>
                    <TableCell className="text-right text-muted-foreground">{row.lastUsedAt ? relativeTime(row.lastUsedAt) : "Never"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </CardContent>
      </Card>

      {active ? (
        <Card>
          <CardHeader className="space-y-4">
            <nav aria-label="Assistants" className="flex flex-wrap gap-2">
              {assistants.map((assistant) => (
                <Button key={assistant.id} size="sm" variant={assistant.id === activeTab ? "default" : "ghost"} aria-current={assistant.id === activeTab ? "page" : undefined} onClick={() => setTab(assistant.id)}>
                  {assistant.tool_label}
                </Button>
              ))}
            </nav>
            <div>
              <CardTitle>{active.tool_label}</CardTitle>
              <CardDescription>Its sessions and token usage, and everything it is configured with or was seen using.</CardDescription>
            </div>
            <dl className="grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2 lg:grid-cols-4">
              <Detail label="Status" value={STATUS[displayStatus(active)].label} />
              <Detail label="Machine" value={[active.client.hostname, active.client.os].filter(Boolean).join(" · ") || "—"} />
              <Detail label="Assistant account" value={active.client.account_email ?? "—"} />
              <Detail label="Plugin" value={active.client.plugin_version ?? "—"} />
              <Detail label="Last seen" value={active.last_seen_at ? relativeTime(active.last_seen_at) : "Never"} />
              <Detail label="Configuration reported" value={activeInventory?.summary.lastDeclaredAt ? relativeTime(activeInventory.summary.lastDeclaredAt) : "Not yet"} />
              <Detail label="Last tool use" value={activeInventory?.summary.lastUsedAt ? relativeTime(activeInventory.summary.lastUsedAt) : "None"} />
            </dl>
          </CardHeader>
          <CardContent className="space-y-8">
            <AssistantSessions key={active.agent_id} agentId={active.agent_id} label={active.tool_label} tool={active.tool} ownerId={userId} />
            <AgentTokenDrivers key={`drivers-${active.agent_id}`} agentId={active.agent_id} title={`What drives ${active.tool_label}'s tokens`} />
            <section aria-label={`${active.tool_label} dependencies`} className="space-y-3">
              <h3 className="font-mono text-[0.7rem] uppercase tracking-[0.12em] text-muted-foreground">Dependencies</h3>
              {activeInventory && activeInventory.dependencies.length ? (
                <DependencyTree dependencies={activeInventory.dependencies} />
              ) : (
                <p className="text-sm text-muted-foreground">Nothing reported for this assistant yet.</p>
              )}
            </section>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}

function buildMatrix(assistants: Subscription[], inventories: (AgentInventory | undefined)[]): MatrixRow[] {
  const rows = new Map<string, MatrixRow>();
  assistants.forEach((assistant, index) => {
    for (const node of inventories[index]?.dependencies ?? []) {
      if (!MATRIX_KINDS.includes(node.kind)) continue;
      const key = `${node.kind}:${node.name}`;
      const row = rows.get(key) ?? {
        key,
        kind: node.kind,
        name: node.name,
        componentId: node.componentId,
        sources: [],
        description: node.description,
        byAssistant: new Map(),
        uses: 0,
        lastUsedAt: null
      };
      row.byAssistant.set(assistant.id, node);
      row.uses += node.useCount;
      row.sources = [...new Set([...row.sources, ...dependencySource(node)])];
      if (node.lastUsedAt && (!row.lastUsedAt || node.lastUsedAt > row.lastUsedAt)) row.lastUsedAt = node.lastUsedAt;
      rows.set(key, row);
    }
  });
  return [...rows.values()].sort((a, b) => KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind) || a.name.localeCompare(b.name));
}

function BackLink() {
  return (
    <Button asChild variant="ghost" size="sm">
      <Link href="/subscriptions">
        <ArrowLeft className="h-4 w-4" />
        Subscriptions
      </Link>
    </Button>
  );
}

function Metric({ label, value, detail, tone }: { label: string; value: number; detail?: string; tone?: "warn" }) {
  return (
    <Card>
      <CardContent className="pt-5">
        <p className="text-sm text-muted-foreground">{label}</p>
        <p className={cn("mt-2 text-2xl font-semibold tabular-nums", tone === "warn" && "text-warn")}>{formatNumber(value)}</p>
        {detail ? <p className="mt-2 truncate text-xs text-muted-foreground">{detail}</p> : null}
      </CardContent>
    </Card>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex gap-2">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="truncate">{value}</dd>
    </div>
  );
}

function Filter({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs transition-colors",
        active ? "border-primary/40 bg-primary/15 text-primary" : "border-border/70 text-muted-foreground hover:text-foreground"
      )}
    >
      {children}
    </button>
  );
}
