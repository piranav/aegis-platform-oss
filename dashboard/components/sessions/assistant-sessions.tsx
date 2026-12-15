"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { SessionsTable } from "@/components/sessions/sessions-table";
import { telemetryApi, totalTokens } from "@/lib/telemetry-api";
import { formatCompact, formatNumber } from "@/lib/utils";

/** One coding assistant's sessions and model usage, for a person's assistant tab. */
export function AssistantSessions({
  agentId,
  label,
  tool,
  ownerId
}: {
  agentId: string;
  label: string;
  tool: string;
  ownerId: string;
}) {
  const usage = useQuery({
    queryKey: ["telemetry", "usage", "model", { agentId }],
    queryFn: () => telemetryApi.usage({ groupBy: "model", agentId, limit: 6 })
  });
  const sessions = useQuery({
    queryKey: ["sessions", { agentId, recent: true }],
    queryFn: () => telemetryApi.listSessions({ agentId, includeEmpty: false, limit: 10 })
  });
  const totals = usage.data?.totals;

  return (
    <section className="space-y-3" aria-label={`${label} sessions`}>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h3 className="font-mono text-[0.7rem] uppercase tracking-[0.12em] text-muted-foreground">Sessions · last 30 days</h3>
        <p className="text-sm">
          {totals ? (
            <>
              <span className="font-semibold tabular-nums">{formatCompact(totalTokens(totals.usage))}</span>{" "}
              <span className="text-muted-foreground">tokens · {formatNumber(totals.llmCalls)} model calls</span>
              {usage.data?.rows.length ? (
                <span className="text-muted-foreground">
                  {" "}
                  · {usage.data.rows.map((row) => `${row.label ?? row.key} ${formatCompact(totalTokens(row.usage))}`).join(", ")}
                </span>
              ) : null}
            </>
          ) : (
            <span className="text-muted-foreground">Loading usage...</span>
          )}
        </p>
      </div>
      <div className="overflow-x-auto">
        <SessionsTable
          sessions={sessions.data?.sessions ?? []}
          isLoading={sessions.isLoading}
          showAgent={false}
          showCustomer={false}
          returnTo={`/subscriptions/people/${ownerId}`}
          emptyMessage="No sessions yet. They appear as the plugin reports them."
        />
      </div>
      <Link
        href={`/sessions?view=assistants&tool=${encodeURIComponent(tool)}&person=${encodeURIComponent(ownerId)}`}
        className="inline-block text-sm text-primary hover:underline"
      >
        All {label} sessions, with filters →
      </Link>
    </section>
  );
}
