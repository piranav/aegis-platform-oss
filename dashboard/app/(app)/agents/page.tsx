"use client";

import { useMemo, useState } from "react";
import { Select } from "@/components/ui/select";
import { governanceApi } from "@/lib/governance-api";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createColumnHelper, flexRender, getCoreRowModel, useReactTable } from "@tanstack/react-table";
import { Plus, Power, RotateCw } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { aegisApi } from "@/lib/api-client";
import { formatNumber, formatPercent, relativeTime } from "@/lib/utils";
import type { Agent } from "@/types/domain";

const columnHelper = createColumnHelper<Agent>();
// The table re-derives its rows (and resets its page) whenever `data` is a new array, which
// re-renders the page: rows must keep their identity between renders, or the page never
// settles and navigation away from it hangs.
const NO_AGENTS: Agent[] = [];

export default function AgentsPage() {
  const queryClient = useQueryClient();
  const [unitId, setUnitId] = useState("");
  const { data: units = [] } = useQuery({ queryKey: ["governance", "units"], queryFn: () => governanceApi.units() });
  const { data: createUnits = [] } = useQuery({ queryKey: ["governance", "create-units"], queryFn: () => governanceApi.units("agent.create") });
  const { data: agents = NO_AGENTS, error, isLoading, isFetching } = useQuery({ queryKey: ["agents"], queryFn: aegisApi.listAgents });
  const rows = useMemo(() => (unitId ? agents.filter(a => a.unitId === unitId) : agents), [agents, unitId]);
  const statusMutation = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "active" | "disabled" | "archived" }) => aegisApi.updateAgentStatus(id, status),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["agents"] })
  });

  const table = useReactTable({
    data: rows,
    columns: [
      columnHelper.accessor("name", {
        header: "Agent",
        cell: ({ row }) => (
          <div>
            <Link href={`/agents/${row.original.id}`} className="font-medium text-primary hover:underline">
              {row.original.name}
            </Link>
            <div className="text-sm text-muted-foreground">{row.original.description || "No description"}</div>
          </div>
        )
      }),
      columnHelper.accessor("status", {
        header: "Status",
        cell: ({ row }) => (
          <div className="flex items-center gap-2">
            <StatusBadge status={row.original.status} />
            <Button
              size="sm"
              className="h-8 w-24 shrink-0"
              variant="outline"
              disabled={statusMutation.isPending || !row.original.capabilities?.includes("agent.operate")}
              onClick={() =>
                statusMutation.mutate({
                  id: row.original.id,
                  status: row.original.status === "active" ? "disabled" : "active"
                })
              }
            >
              {statusMutation.isPending ? <RotateCw className="animate-spin" /> : <Power />}
              {row.original.status === "active" ? "Disable" : "Enable"}
            </Button>
          </div>
        )
      }),
      columnHelper.accessor("framework", {
        header: "Framework",
        cell: (info) => <Badge variant="outline">{info.getValue()}</Badge>
      }),
      columnHelper.accessor("lastSeen", {
        header: "Last seen",
        cell: (info) => (info.getValue() ? relativeTime(info.getValue() as string) : "Never")
      }),
      columnHelper.accessor("totalDecisions", {
        header: "Decisions",
        cell: (info) => formatNumber(info.getValue())
      }),
      columnHelper.accessor("violationRate", {
        header: "Blocked / review rate",
        cell: (info) => formatPercent(info.getValue())
      })
    ],
    getCoreRowModel: getCoreRowModel()
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
        <div>
          <h1 className="text-2xl font-semibold tracking-normal">Agents</h1>
          <p className="text-sm text-muted-foreground">Agents connected to Aegis within your team access.</p>
        </div>
      <Select aria-label="Filter by team" value={unitId} onChange={e => setUnitId(e.target.value)}><option value="">All authorized teams</option>{units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}</Select>
        {createUnits.length > 0 && <Button asChild>
          <Link href="/agents/new">
            <Plus />
            Connect agent
          </Link>
        </Button>}
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Agent Inventory</CardTitle>
          <CardDescription>
            Live API-key principals from `/v1/agents`.
            {isFetching && !isLoading ? " Refreshing..." : null}
          </CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          {error ? <p className="mb-4 text-sm text-destructive">{error instanceof Error ? error.message : "Unable to load agents"}</p> : null}
          <Table>
            <TableHeader>
              {table.getHeaderGroups().map((headerGroup) => (
                <TableRow key={headerGroup.id}>
                  {headerGroup.headers.map((header) => (
                    <TableHead key={header.id}>{flexRender(header.column.columnDef.header, header.getContext())}</TableHead>
                  ))}
                </TableRow>
              ))}
            </TableHeader>
            <TableBody>
              {isLoading ? (
                <TableRow>
                  <TableCell colSpan={table.getAllColumns().length} className="text-muted-foreground">
                    Loading agents...
                  </TableCell>
                </TableRow>
              ) : null}
              {!isLoading && table.getRowModel().rows.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={table.getAllColumns().length} className="text-muted-foreground">
                    No agents registered yet.
                  </TableCell>
                </TableRow>
              ) : null}
              {table.getRowModel().rows.map((row) => (
                <TableRow key={row.id}>
                  {row.getVisibleCells().map((cell) => (
                    <TableCell key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}

function StatusBadge({ status }: { status: Agent["status"] }) {
  if (status === "active") return <Badge className="h-8 w-24 shrink-0 justify-center" variant="success">active</Badge>;
  if (status === "disabled") return <Badge className="h-8 w-24 shrink-0 justify-center" variant="secondary">disabled</Badge>;
  if (status === "archived") return <Badge className="h-8 w-24 shrink-0 justify-center" variant="outline">archived</Badge>;
  return <Badge className="h-8 w-24 shrink-0 justify-center" variant="warning">idle</Badge>;
}
