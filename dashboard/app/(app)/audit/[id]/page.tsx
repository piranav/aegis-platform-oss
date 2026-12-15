"use client";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { DecisionBadge } from "@/components/audit/decision-badge";
import { ContactIT } from "@/components/audit/contact-it";
import { ConfirmationNote } from "@/components/audit/confirmation-note";
import { PlatformIssueNote } from "@/components/audit/platform-issue-note";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { aegisApi } from "@/lib/api-client";
import { activityName, activityRuleName, activityExplanation } from "@/lib/activity-labels";
import { relativeTime } from "@/lib/utils";

export default function AuditDetailPage() {
  const params = useParams<{ id: string }>();
  const query = useQuery({ queryKey: ["audit", "detail", params.id], queryFn: () => aegisApi.listAuditEvents({ limit: 10000 }) });
  const event = query.data?.find(item => item.id === params.id || item.auditId === params.id);
  if (query.isLoading) return <p>Loading activity…</p>;
  if (!event) return <div className="space-y-4"><Button asChild variant="outline"><Link href="/audit">Back to activity</Link></Button><p role="alert">{query.error instanceof Error ? query.error.message : "This record is unavailable or outside your access."}</p></div>;
  return <div className="space-y-6">
    <Button asChild variant="ghost" className="px-0"><Link href="/audit">← Back to activity</Link></Button>
    <div className="flex flex-wrap items-center justify-between gap-3"><div><h1 className="text-2xl font-semibold">{activityName(event.action)}</h1><p className="mt-1 text-sm text-muted-foreground">{event.agentName} · {relativeTime(event.timestamp)} · {event.evaluationPhase === "output" ? "Response check" : "Request check"}</p></div><DecisionBadge decision={event.decision} /></div>
    <ContactIT event={event} />
    <ConfirmationNote event={event} />
    <PlatformIssueNote event={event} />
    <div className="grid gap-5 lg:grid-cols-2"><Card><CardHeader><CardTitle>Recorded request</CardTitle><CardDescription>The prompt and tool call supplied to Aegis for this evaluation.</CardDescription></CardHeader><CardContent className="space-y-4"><div><p className="text-sm font-medium">Prompt</p><p className="mt-2 whitespace-pre-wrap break-words rounded-lg border bg-background p-4 text-sm">{event.prompt ?? "No prompt was supplied by this integration. The tool call is recorded below."}</p></div><div><p className="text-sm font-medium">Tool</p><p className="mt-1 text-sm text-muted-foreground">{event.action}</p></div><div><p className="text-sm font-medium">Tool arguments</p><pre className="mt-2 overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-background p-4 text-xs">{Object.keys(event.toolArgs ?? {}).length ? JSON.stringify(event.toolArgs, null, 2) : "No arguments were supplied."}</pre></div></CardContent></Card>
    <Card><CardHeader><CardTitle>Why this happened</CardTitle><CardDescription>Rules and evaluation details associated with the outcome.</CardDescription></CardHeader><CardContent className="space-y-4"><p className="text-sm">{activityExplanation(event.classification.reasoning, event.actionType)}</p>{event.violations.length ? event.violations.map(v => <div key={v.ruleId} className="rounded-lg border p-4"><p className="break-words text-sm font-medium">{activityRuleName(v.ruleName)}</p><p className="mt-2 text-sm text-muted-foreground">{event.decision === "deny" ? "The action did not meet this rule and was blocked." : "The action triggered this rule. See the recorded outcome above."}</p></div>) : <p className="text-sm text-muted-foreground">No rule violations were reported for this evaluation.</p>}{event.resultEval && <div className="border-t pt-4"><p className="mb-2 text-sm font-medium">Response check</p><DecisionBadge decision={event.resultEval.decision} /><p className="mt-2 text-sm text-muted-foreground">{event.resultEval.summary}</p></div>}</CardContent></Card></div>
    <details className="rounded-lg border bg-card p-5"><summary className="cursor-pointer text-sm font-medium">Technical details</summary><p className="mt-3 break-all text-xs text-muted-foreground">Reference: {event.auditId ?? event.id} · Evaluation time: {event.latencyMs} ms</p><pre className="mt-4 max-h-96 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(event.fullPayload, null, 2)}</pre></details>
  </div>;
}
