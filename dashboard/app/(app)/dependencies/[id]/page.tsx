"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";

import { COMPONENT_KINDS, DependencyStatusBadge, KindIcon } from "@/components/inventory/component-kind";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { inventoryApi } from "@/lib/inventory-api";
import { formatNumber, relativeTime } from "@/lib/utils";

export default function ComponentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const query = useQuery({ queryKey: ["inventory", "component", id], queryFn: () => inventoryApi.component(id) });
  const component = query.data;

  if (query.isLoading) return <p className="text-sm text-muted-foreground">Loading component...</p>;
  if (query.error || !component) {
    return (
      <div className="space-y-4">
        <BackLink />
        <Card>
          <CardHeader>
            <CardTitle>Component not found</CardTitle>
            <CardDescription>It may belong to agents outside the teams you can see.</CardDescription>
          </CardHeader>
        </Card>
      </div>
    );
  }

  const kind = COMPONENT_KINDS[component.kind];
  return (
    <div className="space-y-6">
      <BackLink />
      <div className="flex items-start gap-3">
        <KindIcon kind={component.kind} className="mt-1 h-6 w-6 text-muted-foreground" />
        <div>
          <h1 className="text-2xl font-semibold tracking-normal">{component.path}</h1>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <Badge variant="outline">{kind?.label ?? component.kind}</Badge>
            {component.provider ? <span>{component.provider}</span> : null}
            <span>First seen {relativeTime(component.firstSeenAt)}</span>
            {component.parentId ? (
              <Link href={`/dependencies/${component.parentId}`} className="hover:underline">
                Part of {component.path.split(" / ").slice(0, -1).join(" / ")}
              </Link>
            ) : null}
          </div>
          {component.description ? <p className="mt-2 max-w-3xl text-sm">{component.description}</p> : null}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Metric label="Agents" value={formatNumber(component.agentCount)} detail={`${formatNumber(component.declaringAgents)} declare it`} />
        <Metric label="Uses" value={formatNumber(component.useCount)} detail="Across all agents" />
        <Metric label="Last used" value={component.lastUsedAt ? relativeTime(component.lastUsedAt) : "Never"} />
        <Metric
          label="Configuration"
          value={component.configChangedAt ? "Changed" : "Stable"}
          detail={component.configChangedAt ? `Changed ${relativeTime(component.configChangedAt)}` : "No changes reported"}
        />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Agents</CardTitle>
          <CardDescription>Who depends on this component, and whether they declare it, use it, or both.</CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Agent</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Configuration</TableHead>
                <TableHead className="text-right">Uses</TableHead>
                <TableHead className="text-right">Last used</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {component.agents.map((agent) => (
                <TableRow key={agent.agentId}>
                  <TableCell>
                    <Link href={`/agents/${agent.agentId}`} className="font-medium hover:underline">
                      {agent.agentName}
                    </Link>
                    {agent.agentKind === "subscription" ? <span className="ml-2 text-xs text-muted-foreground">coding assistant</span> : null}
                  </TableCell>
                  <TableCell>
                    <DependencyStatusBadge status={agent.status} />
                  </TableCell>
                  <TableCell className="font-mono text-xs text-muted-foreground">
                    {[agent.details.transport, agent.details.locator, agent.details.version && `v${agent.details.version}`].filter(Boolean).join(" · ") || "—"}
                    {agent.configChangedAt ? (
                      <span className="ml-2 inline-flex items-center gap-1 text-warn">
                        <TriangleAlert className="h-3 w-3" />
                        changed {relativeTime(agent.configChangedAt)}
                      </span>
                    ) : null}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{formatNumber(agent.useCount)}</TableCell>
                  <TableCell className="text-right text-muted-foreground">{agent.lastUsedAt ? relativeTime(agent.lastUsedAt) : "Never"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {component.agentsTruncated ? <p className="mt-3 text-xs text-muted-foreground">Showing the most recently active agents.</p> : null}
        </CardContent>
      </Card>

      {component.children.length > 0 ? (
        <Card>
          <CardHeader>
            <CardTitle>Contains</CardTitle>
            <CardDescription>Components provided by this {kind?.label.toLowerCase() ?? "component"}.</CardDescription>
          </CardHeader>
          <CardContent className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Component</TableHead>
                  <TableHead className="text-right">Agents</TableHead>
                  <TableHead className="text-right">Uses</TableHead>
                  <TableHead className="text-right">Last used</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {component.children.map((child) => (
                  <TableRow key={child.id}>
                    <TableCell>
                      <Link href={`/dependencies/${child.id}`} className="flex items-center gap-2 hover:underline">
                        <KindIcon kind={child.kind} className="h-4 w-4 text-muted-foreground" />
                        {child.name}
                      </Link>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{formatNumber(child.agentCount)}</TableCell>
                    <TableCell className="text-right tabular-nums">{formatNumber(child.useCount)}</TableCell>
                    <TableCell className="text-right text-muted-foreground">{child.lastUsedAt ? relativeTime(child.lastUsedAt) : "Never"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}

function BackLink() {
  return (
    <Button asChild variant="ghost" size="sm">
      <Link href="/dependencies">
        <ArrowLeft className="h-4 w-4" />
        Dependencies
      </Link>
    </Button>
  );
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return (
    <Card>
      <CardContent className="pt-5">
        <p className="text-sm text-muted-foreground">{label}</p>
        <p className="mt-2 text-2xl font-semibold tabular-nums">{value}</p>
        {detail ? <p className="mt-2 text-xs text-muted-foreground">{detail}</p> : null}
      </CardContent>
    </Card>
  );
}
