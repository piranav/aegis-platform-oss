"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import * as React from "react";

import { SessionsTable } from "@/components/sessions/sessions-table";
import { UsageBreakdown } from "@/components/sessions/usage-breakdown";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { aegisApi } from "@/lib/api-client";
import { telemetryApi } from "@/lib/telemetry-api";
import { formatCompact, formatNumber } from "@/lib/utils";
import type { SessionStatus } from "@/types/domain";

const PAGE_SIZE = 50;

export interface AgentFilters {
  agent: string;
  status: SessionStatus | "";
  customer: string;
  /** "1" lists sessions with no model or tool calls too; hidden by default. */
  empty: string;
  /** Only this person's agents. */
  owner?: string;
}

/** Runs of the organization's own agents, with usage by model, agent, and customer. */
export function AgentSessionsView({
  filters,
  onChange,
  returnTo
}: {
  filters: AgentFilters;
  onChange: (next: Partial<AgentFilters>) => void;
  returnTo: string;
}) {
  const { agent: agentId, status, empty } = filters;
  const [customerInput, setCustomerInput] = React.useState(filters.customer);
  const customerId = useDebounced(customerInput.trim(), 300);
  React.useEffect(() => {
    if (customerId !== filters.customer) onChange({ customer: customerId });
  }, [customerId, filters.customer, onChange]);

  const agentsQuery = useQuery({ queryKey: ["agents", "sessions-filter"], queryFn: aegisApi.listAgents });
  const ownerId = filters.owner || undefined;
  const usageScope = { agentId: agentId || undefined, customerId: customerId || undefined, agentKind: "custom" as const, ownerId };
  const byModel = useQuery({
    queryKey: ["telemetry", "usage", "model", usageScope],
    queryFn: () => telemetryApi.usage({ groupBy: "model", limit: 8, ...usageScope })
  });
  const byAgent = useQuery({
    queryKey: ["telemetry", "usage", "agent", usageScope],
    queryFn: () => telemetryApi.usage({ groupBy: "agent", limit: 8, ...usageScope })
  });
  const byCustomer = useQuery({
    queryKey: ["telemetry", "usage", "customer", usageScope],
    queryFn: () => telemetryApi.usage({ groupBy: "customer", limit: 8, ...usageScope })
  });
  const sessionsQuery = useInfiniteQuery({
    queryKey: ["sessions", { agentKind: "custom", agentId, status, customerId, empty, ownerId }],
    queryFn: ({ pageParam }) =>
      telemetryApi.listSessions({
        agentKind: "custom",
        ownerId,
        agentId: agentId || undefined,
        status: status || undefined,
        customerId: customerId || undefined,
        includeEmpty: empty === "1",
        cursor: pageParam,
        limit: PAGE_SIZE
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.nextCursor
  });

  const sessions = sessionsQuery.data?.pages.flatMap((page) => page.sessions) ?? [];
  const totals = byModel.data?.totals;
  const error = sessionsQuery.error ?? byModel.error ?? agentsQuery.error;

  return (
    <div className="space-y-6">
      {error ? (
        <p role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm text-destructive">
          {error instanceof Error ? error.message : "Unable to load sessions"}
        </p>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Metric label="Sessions with model calls" value={totals ? formatNumber(totals.sessions) : "—"} />
        <Metric label="Model calls" value={totals ? formatNumber(totals.llmCalls) : "—"} />
        <Metric label="Input tokens" value={totals ? formatCompact(totals.usage.inputTokens) : "—"} detail={totals ? `${formatCompact(totals.usage.cacheReadTokens)} served from cache` : undefined} />
        <Metric label="Output tokens" value={totals ? formatCompact(totals.usage.outputTokens) : "—"} detail={totals?.usage.reasoningTokens ? `${formatCompact(totals.usage.reasoningTokens)} reasoning` : undefined} />
      </div>

      <div className="grid gap-5 lg:grid-cols-3">
        <UsageBreakdown title="Usage by model" description="Last 30 days, ranked by input and output tokens." report={byModel.data} isLoading={byModel.isLoading} />
        <UsageBreakdown title="Usage by agent" description="Last 30 days, by the agent that made the calls." report={byAgent.data} isLoading={byAgent.isLoading} />
        <UsageBreakdown
          title="Usage by customer"
          description="Attributed with bind_session(customer_id=...) in the agent runtime."
          report={byCustomer.data}
          isLoading={byCustomer.isLoading}
          unattributedLabel="No customer set"
        />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Sessions</CardTitle>
          <CardDescription>Newest first. Open a session to see its timeline of model calls and governed tool calls.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-4 md:grid-cols-3">
            <div className="grid gap-2">
              <Label htmlFor="session-agent">Agent</Label>
              <Select id="session-agent" value={agentId} onChange={(event) => onChange({ agent: event.target.value })}>
                <option value="">All agents</option>
                {(agentsQuery.data ?? []).map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name}
                  </option>
                ))}
              </Select>
            </div>
            <div className="grid gap-2">
              <Label htmlFor="session-status">Status</Label>
              <Select id="session-status" value={status} onChange={(event) => onChange({ status: event.target.value as SessionStatus | "" })}>
                <option value="">Any status</option>
                <option value="active">Active</option>
                <option value="idle">Idle (no activity for 30 min)</option>
                <option value="completed">Completed</option>
                <option value="failed">Failed</option>
                <option value="interrupted">Interrupted</option>
              </Select>
            </div>
            <div className="grid gap-2">
              <Label htmlFor="session-customer">Customer</Label>
              <Input id="session-customer" placeholder="Exact customer id" value={customerInput} onChange={(event) => setCustomerInput(event.target.value)} />
            </div>
          </div>
          <label className="flex items-center gap-2 text-sm text-muted-foreground">
            <input type="checkbox" checked={empty === "1"} onChange={(event) => onChange({ empty: event.target.checked ? "1" : "" })} />
            Show empty sessions
          </label>
          <div className="overflow-x-auto">
            <SessionsTable sessions={sessions} isLoading={sessionsQuery.isLoading} returnTo={returnTo} />
          </div>
          {sessionsQuery.hasNextPage ? (
            <div className="flex justify-center">
              <Button variant="outline" onClick={() => sessionsQuery.fetchNextPage()} disabled={sessionsQuery.isFetchingNextPage}>
                {sessionsQuery.isFetchingNextPage ? "Loading..." : "Load more"}
              </Button>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return (
    <Card>
      <CardContent className="pt-5">
        <p className="text-sm text-muted-foreground">{label}</p>
        <p className="mt-2 text-2xl font-semibold tabular-nums">{value}</p>
        <p className="mt-2 text-xs text-muted-foreground">{detail ?? "Last 30 days"}</p>
      </CardContent>
    </Card>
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
