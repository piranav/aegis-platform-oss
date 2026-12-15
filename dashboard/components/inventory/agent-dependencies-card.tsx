"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import * as React from "react";

import { COMPONENT_KINDS, KIND_ORDER } from "@/components/inventory/component-kind";
import { DependencyTree } from "@/components/inventory/dependency-tree";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { inventoryApi } from "@/lib/inventory-api";
import { formatNumber, relativeTime } from "@/lib/utils";

/** The agent's bill of materials, with declared-vs-used status for each component. */
export function AgentDependenciesCard({ agentId }: { agentId: string }) {
  const [includeRemoved, setIncludeRemoved] = React.useState(false);
  const query = useQuery({
    queryKey: ["inventory", "agent", agentId, { includeRemoved }],
    queryFn: () => inventoryApi.agentInventory(agentId, includeRemoved)
  });
  const inventory = query.data;
  const summary = inventory?.summary;

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-4 space-y-0">
        <div>
          <CardTitle>Dependencies</CardTitle>
          <CardDescription>
            Models, tools, MCP servers, connectors, skills, plugins, and subagents this agent declares or was seen using.
          </CardDescription>
        </div>
        <Button asChild variant="outline" size="sm">
          <Link href="/dependencies">Catalog</Link>
        </Button>
      </CardHeader>
      <CardContent className="space-y-5">
        {query.error ? <p className="text-sm text-destructive">{query.error instanceof Error ? query.error.message : "Unable to load dependencies"}</p> : null}
        {query.isLoading ? <p className="text-sm text-muted-foreground">Loading dependencies...</p> : null}
        {summary && summary.components === 0 ? (
          <p className="text-sm text-muted-foreground">
            Nothing reported yet. Governed tool calls and model calls appear here automatically; pass an AegisInventory to the SDK integration to
            report the agent&apos;s full configuration.
          </p>
        ) : null}
        {summary && summary.components > 0 ? (
          <>
            <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
              {KIND_ORDER.filter((kind) => summary.byKind[kind]).map((kind) => (
                <span key={kind}>
                  <span className="font-semibold tabular-nums">{formatNumber(summary.byKind[kind] ?? 0)}</span>{" "}
                  <span className="text-muted-foreground">{COMPONENT_KINDS[kind].plural.toLowerCase()}</span>
                </span>
              ))}
            </div>
            <div className="flex flex-wrap gap-x-6 gap-y-2 text-xs text-muted-foreground">
              {summary.byStatus.undeclared ? (
                <span className="text-warn">{summary.byStatus.undeclared} used without being declared</span>
              ) : null}
              {summary.byStatus.unused ? <span>{summary.byStatus.unused} declared but unused</span> : null}
              {summary.lastDeclaredAt ? <span>Manifest {relativeTime(summary.lastDeclaredAt)}</span> : <span>No manifest reported</span>}
              {summary.lastUsedAt ? <span>Last use {relativeTime(summary.lastUsedAt)}</span> : null}
              <label className="ml-auto inline-flex items-center gap-1.5">
                <input type="checkbox" checked={includeRemoved} onChange={(event) => setIncludeRemoved(event.target.checked)} />
                Show removed
              </label>
            </div>
            <DependencyTree dependencies={inventory.dependencies} />
          </>
        ) : null}
      </CardContent>
    </Card>
  );
}
