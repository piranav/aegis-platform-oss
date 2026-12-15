"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import * as React from "react";

import { SessionsTable } from "@/components/sessions/sessions-table";
import { UsageBreakdown } from "@/components/sessions/usage-breakdown";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { governanceApi } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";
import { telemetryApi, totalTokens } from "@/lib/telemetry-api";
import { formatCompact, formatNumber } from "@/lib/utils";
import type { SessionStatus } from "@/types/domain";

const PAGE_SIZE = 50;

export interface AssistantFilters {
  tool: string;
  person: string;
  status: SessionStatus | "";
  /** "1" lists sessions with no model or tool calls too; hidden by default. */
  empty: string;
}

/** People's coding-assistant sessions (Claude Code, Codex) and the tokens they used. */
export function AssistantSessionsView({
  filters,
  onChange,
  returnTo
}: {
  filters: AssistantFilters;
  onChange: (next: Partial<AssistantFilters>) => void;
  returnTo: string;
}) {
  const { data: access } = usePermissions();
  const canListPeople = Boolean(access?.can_view_subscriptions);
  const tools = useQuery({ queryKey: ["subscriptions", "tools"], queryFn: governanceApi.subscriptionTools, enabled: canListPeople });
  const subscriptions = useQuery({ queryKey: ["subscriptions"], queryFn: governanceApi.subscriptions, enabled: canListPeople });
  const people = React.useMemo(() => {
    const byId = new Map<string, string>();
    for (const sub of subscriptions.data ?? []) byId.set(sub.user_id, sub.email);
    return [...byId].sort((a, b) => a[1].localeCompare(b[1]));
  }, [subscriptions.data]);
  // Assistants anyone has connected, plus every assistant Aegis supports.
  const assistantOptions = React.useMemo(() => {
    const labels = new Map<string, string>([
      ["claude-code", "Claude Code"],
      ["codex", "Codex"]
    ]);
    for (const tool of tools.data ?? []) if (tool.available) labels.set(tool.key, tool.label);
    for (const sub of subscriptions.data ?? []) labels.set(sub.tool, sub.tool_label);
    return [...labels];
  }, [tools.data, subscriptions.data]);

  const scope = {
    agentKind: "subscription" as const,
    tool: filters.tool || undefined,
    ownerId: filters.person || undefined
  };
  const byAssistant = useQuery({
    queryKey: ["telemetry", "usage", "agent", scope],
    queryFn: () => telemetryApi.usage({ groupBy: "agent", limit: 10, ...scope })
  });
  const byModel = useQuery({
    queryKey: ["telemetry", "usage", "model", scope],
    queryFn: () => telemetryApi.usage({ groupBy: "model", limit: 8, ...scope })
  });
  const sessionsQuery = useInfiniteQuery({
    queryKey: ["sessions", { ...scope, status: filters.status, empty: filters.empty }],
    queryFn: ({ pageParam }) =>
      telemetryApi.listSessions({
        ...scope,
        status: filters.status || undefined,
        includeEmpty: filters.empty === "1",
        cursor: pageParam,
        limit: PAGE_SIZE
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.nextCursor
  });
  const sessions = sessionsQuery.data?.pages.flatMap((page) => page.sessions) ?? [];
  const totals = byModel.data?.totals;
  const error = sessionsQuery.error ?? byModel.error ?? byAssistant.error;
  const personEmail = people.find(([id]) => id === filters.person)?.[1];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <nav aria-label="Coding assistant" className="flex flex-wrap gap-1 rounded-lg border p-1">
          {[["", "All assistants"] as const, ...assistantOptions].map(([key, label]) => (
            <Button
              key={key || "all"}
              size="sm"
              variant={filters.tool === key ? "default" : "ghost"}
              aria-current={filters.tool === key ? "page" : undefined}
              onClick={() => onChange({ tool: key })}
            >
              {label}
            </Button>
          ))}
        </nav>
        <div className="flex flex-wrap items-end gap-3">
          {/* Rendered until permissions say otherwise, so the server and first client render match. */}
          {access === undefined || canListPeople ? (
            <div className="grid gap-1.5">
              <Label htmlFor="assistant-person">Person</Label>
              <Select id="assistant-person" value={filters.person} onChange={(event) => onChange({ person: event.target.value })}>
                <option value="">Everyone</option>
                {people.map(([id, email]) => (
                  <option key={id} value={id}>
                    {email}
                  </option>
                ))}
              </Select>
            </div>
          ) : null}
          <div className="grid gap-1.5">
            <Label htmlFor="assistant-status">Status</Label>
            <Select id="assistant-status" value={filters.status} onChange={(event) => onChange({ status: event.target.value as SessionStatus | "" })}>
              <option value="">Any status</option>
              <option value="active">Active</option>
              <option value="idle">Idle (no activity for 30 min)</option>
              <option value="completed">Completed</option>
              <option value="failed">Failed</option>
              <option value="interrupted">Interrupted</option>
            </Select>
          </div>
          <label className="flex items-center gap-2 pb-2 text-sm text-muted-foreground">
            <input type="checkbox" checked={filters.empty === "1"} onChange={(event) => onChange({ empty: event.target.checked ? "1" : "" })} />
            Show empty sessions
          </label>
        </div>
      </div>

      {error ? (
        <p role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm text-destructive">
          {error instanceof Error ? error.message : "Unable to load assistant sessions"}
        </p>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Metric label="Sessions with model calls" value={totals ? formatNumber(totals.sessions) : "—"} />
        <Metric label="Model calls" value={totals ? formatNumber(totals.llmCalls) : "—"} />
        <Metric label="Tokens" value={totals ? formatCompact(totalTokens(totals.usage)) : "—"} detail={totals ? `${formatCompact(totals.usage.cacheReadTokens)} served from cache` : undefined} />
        <Metric label="Output tokens" value={totals ? formatCompact(totals.usage.outputTokens) : "—"} detail={totals?.usage.reasoningTokens ? `${formatCompact(totals.usage.reasoningTokens)} reasoning` : undefined} />
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        <UsageBreakdown
          title="Usage by person and assistant"
          description="Last 30 days, reported by the Aegis plugin from each assistant's session files."
          report={byAssistant.data}
          isLoading={byAssistant.isLoading}
        />
        <UsageBreakdown title="Usage by model" description="Models the coding assistants called." report={byModel.data} isLoading={byModel.isLoading} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Sessions</CardTitle>
          <CardDescription>
            Newest first. Open a session for its timeline of model calls and governed tool calls.
            {filters.person && personEmail ? (
              <>
                {" "}
                <Link href={`/subscriptions/people/${filters.person}`} className="text-primary hover:underline">
                  See {personEmail}&apos;s assistants and their configuration
                </Link>
                .
              </>
            ) : null}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="overflow-x-auto">
            <SessionsTable
              sessions={sessions}
              isLoading={sessionsQuery.isLoading}
              agentLabel="Person · assistant"
              showCustomer={false}
              returnTo={returnTo}
              emptyMessage="No assistant sessions match. They appear once people's plugins report them."
            />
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
