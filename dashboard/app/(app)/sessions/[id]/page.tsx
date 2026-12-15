"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Cpu, Wrench } from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import * as React from "react";

import { DecisionBadge } from "@/components/audit/decision-badge";
import { SessionStatusBadge } from "@/components/sessions/session-status-badge";
import { TokenDrivers } from "@/components/tokenomics/token-drivers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { activityTypeLabel } from "@/lib/activity-labels";
import { telemetryApi } from "@/lib/telemetry-api";
import { tokenomicsApi } from "@/lib/tokenomics-api";
import { formatCompact, formatDuration, formatNumber, formatUsd } from "@/lib/utils";
import type { AgentSessionDetail, LlmCallEntry, SessionTimelineEntry, ToolDecisionEntry } from "@/types/domain";

export default function SessionDetailPage() {
  return (
    <React.Suspense fallback={<p className="text-sm text-muted-foreground">Loading session...</p>}>
      <SessionDetail />
    </React.Suspense>
  );
}

function SessionDetail() {
  const { id } = useParams<{ id: string }>();
  const from = useSearchParams().get("from");
  const sessionQuery = useQuery({ queryKey: ["sessions", id], queryFn: () => telemetryApi.getSession(id) });
  const driversQuery = useQuery({ queryKey: ["tokenomics", "session", id], queryFn: () => tokenomicsApi.session(id) });
  const session = sessionQuery.data;

  if (sessionQuery.isLoading) return <p className="text-sm text-muted-foreground">Loading session...</p>;
  if (sessionQuery.error || !session) {
    return (
      <div className="space-y-4">
        <BackLink from={from} />
        <Card>
          <CardHeader>
            <CardTitle>Session not found</CardTitle>
            <CardDescription>{sessionQuery.error instanceof Error ? sessionQuery.error.message : "The session could not be loaded."}</CardDescription>
          </CardHeader>
        </Card>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <BackLink from={from} assistant={session.agentKind === "subscription"} />
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold tracking-normal">Session</h1>
          <SessionStatusBadge status={session.status} />
          {session.framework ? <Badge variant="outline">{session.framework}</Badge> : null}
        </div>
        <p className="mt-1 text-sm text-muted-foreground">
          {/* A person's coding assistant is managed under their subscriptions, not Agents. */}
          <Link
            href={session.agentKind === "subscription" && session.ownerId ? `/subscriptions/people/${session.ownerId}` : `/agents/${session.agentId}`}
            className="hover:underline"
          >
            {session.agentName}
          </Link>
          {session.customerId ? ` · customer ${session.customerId}` : ""}
          {session.endUserId ? ` · user ${session.endUserId}` : ""} · started {new Date(session.startedAt).toLocaleString()}
        </p>
        <p className="mt-1 break-all font-mono text-xs text-muted-foreground">{session.externalId}</p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <Stat label="Duration" value={formatDuration(session.durationMs)} />
        <Stat label="Model calls" value={formatNumber(session.llmCallCount)} />
        <Stat label="Tool calls" value={formatNumber(session.toolCallCount)} />
        <Stat
          label="Tokens in / out"
          value={`${formatCompact(session.usage.inputTokens)} / ${formatCompact(session.usage.outputTokens)}`}
          detail={session.usage.cacheReadTokens ? `${formatCompact(session.usage.cacheReadTokens)} input from cache` : undefined}
        />
        <Stat label="Reported cost" value={formatUsd(session.reportedCostUsd)} detail="As reported by the agent runtime" />
      </div>

      <TokenDrivers
        query={driversQuery}
        title="Where the tokens went"
        description="Each tool, MCP server, connector, skill, and subagent in this session, by the model that read its output."
        emptyMessage="No tool usage reported for this session. Newer SDK and plugin versions report it automatically."
      />

      <div className="grid gap-4 lg:grid-cols-[1fr_360px]">
        <Card>
          <CardHeader>
            <CardTitle>Timeline</CardTitle>
            <CardDescription>Model calls and governed tool calls in the order they happened.</CardDescription>
          </CardHeader>
          <CardContent>
            {session.timeline.length === 0 ? <p className="text-sm text-muted-foreground">No model or tool calls were reported for this session.</p> : null}
            <ol className="relative space-y-3 border-l pl-6">
              {session.timeline.map((entry) => (
                <TimelineItem key={`${entry.kind}-${entry.id}`} entry={entry} startedAt={session.startedAt} />
              ))}
            </ol>
            {session.timelineTruncated ? <p className="mt-4 text-xs text-muted-foreground">Showing the first 1,000 entries of each kind.</p> : null}
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Conversation session={session} />
          <Card>
            <CardHeader>
              <CardTitle>Details</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <Detail label="Models" value={session.models.join(", ") || "—"} />
              <Detail label="Last activity" value={new Date(session.lastEventAt).toLocaleString()} />
              {Object.entries(session.attributes).map(([key, value]) => (
                <Detail key={key} label={key} value={String(value)} />
              ))}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}

function TimelineItem({ entry, startedAt }: { entry: SessionTimelineEntry; startedAt: string }) {
  const offset = formatDuration(Math.max(0, new Date(entry.occurredAt).getTime() - new Date(startedAt).getTime()));
  return (
    <li className="relative rounded-md border p-3">
      <span className="absolute -left-[33px] top-3.5 flex h-4 w-4 items-center justify-center rounded-full border bg-card">
        {entry.kind === "llm_call" ? <Cpu className="h-2.5 w-2.5" /> : <Wrench className="h-2.5 w-2.5" />}
      </span>
      {entry.kind === "llm_call" ? <LlmCallRow call={entry} /> : <ToolDecisionRow decision={entry} />}
      <p className="mt-2 text-xs text-muted-foreground">+{offset}</p>
    </li>
  );
}

function LlmCallRow({ call }: { call: LlmCallEntry }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">{call.model}</p>
        <p className="text-xs text-muted-foreground">
          {[call.agentName, call.provider, call.latencyMs !== null ? formatDuration(call.latencyMs) : null].filter(Boolean).join(" · ")}
        </p>
      </div>
      <div className="text-right text-xs tabular-nums text-muted-foreground">
        <p>
          {formatNumber(call.usage.inputTokens)} in · {formatNumber(call.usage.outputTokens)} out
        </p>
        {call.usage.cacheReadTokens ? <p>{formatNumber(call.usage.cacheReadTokens)} cached</p> : null}
        {call.errorType ? <p className="text-destructive">{call.errorType}</p> : null}
      </div>
    </div>
  );
}

function ToolDecisionRow({ decision }: { decision: ToolDecisionEntry }) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="truncate text-sm font-medium">{decision.toolName}</p>
          <p className="text-xs text-muted-foreground">
            {decision.phase === "output" ? "Result check" : "Call check"}
            {decision.actionTypes.length ? ` · ${decision.actionTypes.map(activityTypeLabel).join(", ")}` : ""}
          </p>
        </div>
        <DecisionBadge decision={decision.decision} />
      </div>
      {decision.violations.map((violation) => (
        <p key={violation} className="rounded-md bg-secondary px-3 py-2 text-xs">
          {violation}
        </p>
      ))}
    </div>
  );
}

function Conversation({ session }: { session: AgentSessionDetail }) {
  const captured = session.inputPreview !== null || session.outputPreview !== null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Request and answer</CardTitle>
        <CardDescription>The latest turn: what the agent was asked and its final answer.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {captured ? (
          <>
            <Preview label="Request" text={session.inputPreview} />
            <Preview label="Answer" text={session.outputPreview ?? (session.status === "active" ? "Still working…" : null)} />
          </>
        ) : (
          <p className="text-sm text-muted-foreground">
            No text was captured for this session. The agent may have content capture turned off, or its integration predates it.
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function Preview({ label, text }: { label: string; text: string | null }) {
  return (
    <div>
      <p className="mb-1 text-xs uppercase text-muted-foreground">{label}</p>
      <p className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-md border bg-background p-3 text-sm">{text ?? "Not captured."}</p>
    </div>
  );
}

function Stat({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return (
    <Card>
      <CardContent className="pt-5">
        <p className="text-sm text-muted-foreground">{label}</p>
        <p className="mt-2 text-xl font-semibold tabular-nums">{value}</p>
        {detail ? <p className="mt-1 text-xs text-muted-foreground">{detail}</p> : null}
      </CardContent>
    </Card>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-4">
      <span className="text-muted-foreground">{label}</span>
      <span className="min-w-0 truncate text-right">{value}</span>
    </div>
  );
}

/** Back to the list the session was opened from, else to its section of Sessions. */
function BackLink({ from, assistant = false }: { from: string | null; assistant?: boolean }) {
  // Only same-site paths: never let a link's ?from= send people to another site.
  const safe = from && from.startsWith("/") && !from.startsWith("//") ? from : null;
  const href = safe ?? (assistant ? "/sessions?view=assistants" : "/sessions");
  const label = safe?.startsWith("/subscriptions/people/") ? "Back to person" : "Back to sessions";
  return (
    <Button asChild variant="ghost" className="mb-3 px-0">
      <Link href={href}>
        <ArrowLeft />
        {label}
      </Link>
    </Button>
  );
}
