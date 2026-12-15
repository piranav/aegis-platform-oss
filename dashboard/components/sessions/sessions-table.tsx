"use client";

import Link from "next/link";

import { SessionStatusBadge } from "@/components/sessions/session-status-badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { totalTokens } from "@/lib/telemetry-api";
import { formatCompact, formatDuration, relativeTime } from "@/lib/utils";
import type { AgentSessionSummary } from "@/types/domain";

export function SessionsTable({
  sessions,
  isLoading,
  showAgent = true,
  showCustomer = true,
  agentLabel = "Agent",
  returnTo,
  emptyMessage = "No sessions have been reported yet."
}: {
  sessions: AgentSessionSummary[];
  isLoading?: boolean;
  showAgent?: boolean;
  /** Coding-assistant sessions have no customer; hide the column for them. */
  showCustomer?: boolean;
  agentLabel?: string;
  /** Where the session page's back link returns: the list (with its filters) it was opened from. */
  returnTo?: string;
  emptyMessage?: string;
}) {
  const query = returnTo ? `?from=${encodeURIComponent(returnTo)}` : "";
  const columns = 7 + Number(showAgent) + Number(showCustomer);
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Session</TableHead>
          {showAgent ? <TableHead>{agentLabel}</TableHead> : null}
          {showCustomer ? <TableHead>Customer</TableHead> : null}
          <TableHead>Status</TableHead>
          <TableHead>Last active</TableHead>
          <TableHead className="text-right">Model calls</TableHead>
          <TableHead className="text-right">Tool calls</TableHead>
          <TableHead className="text-right">Tokens</TableHead>
          <TableHead className="text-right">Duration</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {isLoading ? (
          <TableRow>
            <TableCell colSpan={columns} className="text-muted-foreground">
              Loading sessions...
            </TableCell>
          </TableRow>
        ) : null}
        {!isLoading && sessions.length === 0 ? (
          <TableRow>
            <TableCell colSpan={columns} className="text-muted-foreground">
              {emptyMessage}
            </TableCell>
          </TableRow>
        ) : null}
        {sessions.map((session) => (
          <TableRow key={session.id}>
            <TableCell className="max-w-[320px]">
              <Link href={`/sessions/${session.id}${query}`} className="block hover:underline">
                <span className="block truncate font-medium">{session.inputPreview ?? session.externalId}</span>
                <span className="block text-xs text-muted-foreground">started {relativeTime(session.startedAt)}</span>
              </Link>
            </TableCell>
            {showAgent ? <TableCell className="text-muted-foreground">{session.agentName}</TableCell> : null}
            {showCustomer ? <TableCell className="text-muted-foreground">{session.customerId ?? "—"}</TableCell> : null}
            <TableCell>
              <SessionStatusBadge status={session.status} />
            </TableCell>
            <TableCell className="whitespace-nowrap text-muted-foreground" title={new Date(session.lastEventAt).toLocaleString()}>
              {relativeTime(session.lastEventAt)}
            </TableCell>
            <TableCell className="text-right tabular-nums">{session.llmCallCount}</TableCell>
            <TableCell className="text-right tabular-nums">{session.toolCallCount}</TableCell>
            <TableCell className="text-right tabular-nums" title={`${session.usage.inputTokens} in · ${session.usage.outputTokens} out`}>
              {formatCompact(totalTokens(session.usage))}
            </TableCell>
            <TableCell className="text-right tabular-nums">{formatDuration(session.durationMs)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
