"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import * as React from "react";

import { COMPONENT_KINDS, KIND_ORDER, KindIcon } from "@/components/inventory/component-kind";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { inventoryApi } from "@/lib/inventory-api";
import { cn, formatNumber, relativeTime } from "@/lib/utils";
import type { ComponentKind } from "@/types/domain";

const PAGE_SIZE = 100;

export default function DependenciesPage() {
  const [kind, setKind] = React.useState<ComponentKind | "">("");
  const [searchInput, setSearchInput] = React.useState("");
  const search = useDebounced(searchInput.trim(), 300);
  // Without a kind filter, list top-level components; their tools are one click away.
  const rootsOnly = !kind && !search;

  const catalogQuery = useInfiniteQuery({
    queryKey: ["inventory", "catalog", { kind, search, rootsOnly }],
    queryFn: ({ pageParam }) =>
      inventoryApi.catalog({ kind: kind || undefined, search: search || undefined, rootsOnly, cursor: pageParam, limit: PAGE_SIZE }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.nextCursor
  });
  const components = catalogQuery.data?.pages.flatMap((page) => page.components) ?? [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-normal">Dependencies</h1>
        <p className="text-sm text-muted-foreground">
          Every model, tool, MCP server, connector, skill, plugin, and subagent your agents and coding assistants depend on, and which agents use each one.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Catalog</CardTitle>
          <CardDescription>
            Declared components come from agent manifests and assistant configuration; used ones from governed tool calls, model calls, and SDK
            usage reports.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <KindFilter active={kind === ""} onClick={() => setKind("")}>
              All
            </KindFilter>
            {KIND_ORDER.filter((value) => value !== "remote_agent").map((value) => (
              <KindFilter key={value} active={kind === value} onClick={() => setKind(value)}>
                <KindIcon kind={value} className="h-3.5 w-3.5" />
                {COMPONENT_KINDS[value].plural}
              </KindFilter>
            ))}
            <Input
              className="ml-auto w-full sm:w-64"
              placeholder="Search by name"
              aria-label="Search components"
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
            />
          </div>

          {catalogQuery.error ? (
            <p role="alert" className="text-sm text-destructive">
              {catalogQuery.error instanceof Error ? catalogQuery.error.message : "Unable to load the catalog"}
            </p>
          ) : null}

          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Component</TableHead>
                  <TableHead>Kind</TableHead>
                  <TableHead className="text-right">Agents</TableHead>
                  <TableHead className="text-right">Uses</TableHead>
                  <TableHead className="text-right">Last used</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {catalogQuery.isLoading ? (
                  <TableRow>
                    <TableCell colSpan={5} className="text-muted-foreground">
                      Loading catalog...
                    </TableCell>
                  </TableRow>
                ) : null}
                {!catalogQuery.isLoading && components.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={5} className="text-muted-foreground">
                      No components match. Agents report them as they run.
                    </TableCell>
                  </TableRow>
                ) : null}
                {components.map((component) => (
                  <TableRow key={component.id}>
                    <TableCell className="max-w-[28rem]">
                      <Link href={`/dependencies/${component.id}`} className="flex items-center gap-2 font-medium hover:underline">
                        <KindIcon kind={component.kind} className="h-4 w-4 shrink-0 text-muted-foreground" />
                        <span className="truncate">{component.path}</span>
                      </Link>
                      {component.description ? <p className="ml-6 line-clamp-1 text-xs text-muted-foreground">{component.description}</p> : null}
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {COMPONENT_KINDS[component.kind]?.label ?? component.kind}
                      {component.configChangedAt ? (
                        <TriangleAlert className="ml-1.5 inline h-3.5 w-3.5 text-warn" aria-label="Configuration changed" />
                      ) : null}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {formatNumber(component.agentCount)}
                      {component.declaringAgents !== component.agentCount ? (
                        <span className="block text-xs text-muted-foreground">{formatNumber(component.declaringAgents)} declared</span>
                      ) : null}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{formatNumber(component.useCount)}</TableCell>
                    <TableCell className="text-right text-muted-foreground">{component.lastUsedAt ? relativeTime(component.lastUsedAt) : "Never"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          {catalogQuery.hasNextPage ? (
            <div className="flex justify-center">
              <Button variant="outline" onClick={() => catalogQuery.fetchNextPage()} disabled={catalogQuery.isFetchingNextPage}>
                {catalogQuery.isFetchingNextPage ? "Loading..." : "Load more"}
              </Button>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}

function KindFilter({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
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

function useDebounced<T>(value: T, delayMs: number) {
  const [debounced, setDebounced] = React.useState(value);
  React.useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}
