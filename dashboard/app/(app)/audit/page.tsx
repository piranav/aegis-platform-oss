"use client";

import { useQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { AlertCircle, AlertTriangle, CheckCircle2, ExternalLink, Radio, RadioTower, ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import * as React from "react";

import { activityName, activityTypeLabel, activityRuleName, activityExplanation, activityReference } from "@/lib/activity-labels";
import { ContactIT } from "@/components/audit/contact-it";
import { ConfirmationNote } from "@/components/audit/confirmation-note";
import { PlatformIssueNote } from "@/components/audit/platform-issue-note";
import { DecisionBadge, SeverityBadge } from "@/components/audit/decision-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { aegisApi, getAegisAuditStreamUrl, mapAuditEvent } from "@/lib/api-client";
import { usePermissions } from "@/lib/permissions";
import { cn, relativeTime } from "@/lib/utils";
import { useDashboardStore, type AuditFilters } from "@/store/dashboard-store";
import type { Agent, AuditEvent, Decision } from "@/types/domain";

const EMPTY_AUDIT_EVENTS: AuditEvent[] = [];
const EMPTY_AGENTS: Agent[] = [];

const decisionIcons = {
  allow: CheckCircle2,
  deny: ShieldAlert,
  escalate: AlertTriangle
} satisfies Record<Decision, React.ComponentType<{ className?: string }>>;

export default function AuditPage() {
  const parentRef = React.useRef<HTMLDivElement>(null);
  const [liveEnabled, setLiveEnabled] = React.useState(true);
  const [liveEvents, setLiveEvents] = React.useState<AuditEvent[]>([]);
  const [flashingIds, setFlashingIds] = React.useState<Record<string, Decision>>({});
  const [selectedEvent, setSelectedEvent] = React.useState<AuditEvent | null>(null);
  const { auditFilters, setAuditFilters } = useDashboardStore();
  // Everyone sees their own agents' actions and those their rules decided; team access adds more.
  const { data: access } = usePermissions();
  const teamAccess = Boolean(access?.can_read_activity);
  const [onlyMine, setOnlyMine] = React.useState<boolean | null>(null);
  const mine = onlyMine ?? (access ? !teamAccess : false);

  const auditQuery = useQuery({
    queryKey: ["audit", auditFilters, mine],
    queryFn: () => aegisApi.listAuditEvents({ ...auditFilters, mine, limit: 10000 }),
    // The live stream covers team access; your own activity refreshes on a timer instead.
    refetchInterval: mine ? 15_000 : false
  });
  const agentsQuery = useQuery({
    queryKey: ["agents", "audit-filter"],
    queryFn: aegisApi.listAgents
  });
  const streamTokenQuery = useQuery({
    queryKey: ["audit", "stream-token"],
    queryFn: aegisApi.createAuditStreamToken,
    enabled: liveEnabled && teamAccess && !mine,
    staleTime: 240_000
  });

  const baseEvents = auditQuery.data ?? EMPTY_AUDIT_EVENTS;
  const agents = agentsQuery.data ?? EMPTY_AGENTS;
  const mergedEvents = React.useMemo(() => dedupeEvents(mine ? baseEvents : [...liveEvents, ...baseEvents]), [baseEvents, liveEvents, mine]);
  const actionTypes = React.useMemo(() => Array.from(new Set(mergedEvents.map((event) => event.actionType))).sort(), [mergedEvents]);
  const violatedShapes = React.useMemo(
    () => Array.from(new Set(mergedEvents.flatMap((event) => event.violations.map((violation) => violation.ruleName)))).sort(),
    [mergedEvents]
  );
  const filtered = React.useMemo(() => filterEvents(mergedEvents, auditFilters), [auditFilters, mergedEvents]);

  React.useEffect(() => {
    if (!liveEnabled) return;
    const streamToken = streamTokenQuery.data?.token;
    if (!streamToken) return;
    const streamUrl = getAegisAuditStreamUrl(streamToken);
    if (!streamUrl) return;
    const socket = new WebSocket(streamUrl);
    socket.onmessage = (message) => {
      try {
        const event = mapAuditEvent(JSON.parse(message.data));
        setLiveEvents((current) => dedupeEvents([event, ...current]).slice(0, 10000));
        setFlashingIds((current) => ({ ...current, [event.id]: event.decision }));
        window.setTimeout(() => {
          setFlashingIds((current) => {
            const next = { ...current };
            delete next[event.id];
            return next;
          });
        }, 1600);
      } catch {
        // Polling keeps the table fresh if a malformed stream event appears.
      }
    };
    return () => socket.close();
  }, [liveEnabled, streamTokenQuery.data?.token]);

  React.useEffect(() => {
    if (selectedEvent && !mergedEvents.some((event) => event.id === selectedEvent.id)) {
      setSelectedEvent(null);
    }
  }, [mergedEvents, selectedEvent]);

  const rowVirtualizer = useVirtualizer({
    count: filtered.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 58,
    overscan: 12
  });
  const error = auditQuery.error ?? agentsQuery.error;

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
        <div>
          <h1 className="text-2xl font-semibold tracking-normal">Activity</h1>
          <p className="text-sm text-muted-foreground">{mine ? "Actions by your agents and coding assistants, and actions your rules decided." : "Recorded agent requests and outcomes within your team access, plus your own."}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {teamAccess && <div role="tablist" aria-label="Whose activity" className="inline-flex rounded-lg border bg-secondary/50 p-1">
            {([[false, "Everything I can see"], [true, "Only mine"]] as const).map(([value, label]) => <button key={label} type="button" role="tab" aria-selected={mine === value} onClick={() => setOnlyMine(value)} className={cn("rounded-md px-3 py-1.5 text-sm transition-colors", mine === value ? "bg-card font-medium shadow-sm" : "text-muted-foreground hover:text-foreground")}>{label}</button>)}
          </div>}
          {teamAccess && !mine && <Button variant={liveEnabled ? "default" : "outline"} onClick={() => setLiveEnabled((enabled) => !enabled)}>
            {liveEnabled ? <RadioTower /> : <Radio />}
            {liveEnabled ? "Live mode on" : "Live mode off"}
          </Button>}
        </div>
      </div>

      {error ? (
        <Card className="border-destructive/50 bg-destructive/10">
          <CardHeader className="flex flex-row items-start gap-3 space-y-0">
            <AlertCircle className="mt-0.5 h-5 w-5 text-destructive" />
            <div>
              <CardTitle>Audit API is not connected</CardTitle>
              <CardDescription className="text-destructive">
                {error instanceof Error ? error.message : "Unable to load live audit data."}
              </CardDescription>
            </div>
          </CardHeader>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle>Filters</CardTitle>
          <CardDescription>Find a recorded action by agent, outcome, time, action type, or rule.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4 md:grid-cols-5">
          <Filter label="Decision">
            <Select value={auditFilters.decision} onChange={(event) => setAuditFilters({ decision: event.target.value as typeof auditFilters.decision })}>
              <option value="all">All</option>
              <option value="allow">Allowed</option>
              <option value="deny">Blocked</option>
              <option value="escalate">Review required</option>
            </Select>
          </Filter>
          <Filter label="Agent">
            <Select value={auditFilters.agentId} onChange={(event) => setAuditFilters({ agentId: event.target.value })}>
              <option value="all">All agents</option>
              {agents.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name}
                </option>
              ))}
            </Select>
          </Filter>
          <Filter label="Action type">
            <Select value={auditFilters.actionType} onChange={(event) => setAuditFilters({ actionType: event.target.value })}>
              <option value="all">All actions</option>
              {actionTypes.map((actionType) => (
                <option key={actionType} value={actionType}>
                  {activityTypeLabel(actionType)}
                </option>
              ))}
            </Select>
          </Filter>
          <Filter label="Triggered rule">
            <Select value={auditFilters.violatedShape} onChange={(event) => setAuditFilters({ violatedShape: event.target.value })}>
              <option value="all">All rules</option>
              {violatedShapes.map((shape) => (
                <option key={shape} value={shape}>
                  {activityRuleName(shape)}
                </option>
              ))}
            </Select>
          </Filter>
          <Filter label="Time range">
            <Select value={auditFilters.timeRange} onChange={(event) => setAuditFilters({ timeRange: event.target.value as typeof auditFilters.timeRange })}>
              <option value="1h">Last hour</option>
              <option value="24h">Last 24h</option>
              <option value="7d">Last 7d</option>
              <option value="30d">Last 30d</option>
            </Select>
          </Filter>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Recent Decisions</CardTitle>
          <CardDescription>
            {filtered.length.toLocaleString()} matching decisions. Click a row for classification, shapes, result eval, and original tool args.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-[132px_minmax(180px,1.4fr)_minmax(130px,1fr)_132px_150px_92px] border-b px-3 pb-2 text-xs font-medium uppercase text-muted-foreground">
            <span>Decision</span>
            <span>Action</span>
            <span>Agent</span>
            <span>Risk</span>
            <span>Escalation</span>
            <span>Time</span>
          </div>
          <div ref={parentRef} className="h-[590px] overflow-auto">
            <div className="relative w-full" style={{ height: `${rowVirtualizer.getTotalSize()}px` }}>
              {rowVirtualizer.getVirtualItems().map((virtualRow) => {
                const event = filtered[virtualRow.index];
                const Icon = decisionIcons[event.decision];
                return (
                  <button
                    type="button"
                    key={event.id}
                    className={cn(
                      "absolute left-0 grid w-full grid-cols-[132px_minmax(180px,1.4fr)_minmax(130px,1fr)_132px_150px_92px] items-center gap-3 border-b px-3 py-2 text-left text-sm transition-colors hover:bg-secondary/50",
                      flashingIds[event.id] === "allow" && "audit-flash-allow",
                      flashingIds[event.id] === "deny" && "audit-flash-deny",
                      flashingIds[event.id] === "escalate" && "audit-flash-escalate"
                    )}
                    style={{ height: `${virtualRow.size}px`, transform: `translateY(${virtualRow.start}px)` }}
                    onClick={() => setSelectedEvent(event)}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <Icon className="h-4 w-4 shrink-0 text-muted-foreground" />
                      <DecisionBadge decision={event.decision} />
                    </span>
                    <span className="min-w-0">
                      <span className="block truncate font-medium">{activityName(event.action)}</span>
                      <span className="block truncate text-xs text-muted-foreground">{activityTypeLabel(event.actionType)}</span>
                    </span>
                    <span className="truncate text-muted-foreground">{event.agentName}</span>
                    <SeverityBadge severity={event.risk} />
                    <span className="truncate text-xs text-muted-foreground">
                      {event.decision === "escalate" ? event.escalationTarget ?? "review queue" : "none"}
                    </span>
                    <span className="text-xs text-muted-foreground">{relativeTime(event.timestamp)}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </CardContent>
      </Card>

      <AuditDetailDrawer event={selectedEvent} onClose={() => setSelectedEvent(null)} />
    </div>
  );
}

function Filter({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-2">
      <Label>{label}</Label>
      {children}
    </div>
  );
}

function AuditDetailDrawer({ event, onClose }: { event: AuditEvent | null; onClose: () => void }) {
  if (!event) return null;
  const agentHref = `/agent?prompt=${encodeURIComponent(`Explain audit event ${event.auditId ?? event.id} and related violations`)}`;
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-background/70 backdrop-blur-sm">
      <aside className="h-full w-full max-w-2xl overflow-y-auto border-l bg-card shadow-2xl animate-in slide-in-from-right">
        <div className="sticky top-0 z-10 flex items-start justify-between gap-4 border-b bg-card p-5">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <DecisionBadge decision={event.decision} />
              <SeverityBadge severity={event.risk} />
              {event.decision === "escalate" ? (
                <span className="rounded-md border px-2 py-0.5 text-xs text-muted-foreground">{event.escalationTarget ?? "review queue"}</span>
              ) : null}
            </div>
            <h2 className="mt-3 truncate text-lg font-semibold">{activityName(event.action)}</h2>
            <p className="text-sm text-muted-foreground">
              {event.agentName} · {relativeTime(event.timestamp)}
            </p>
          </div>
          <Button size="icon" variant="ghost" aria-label="Close drawer" onClick={onClose}>
            <X />
          </Button>
        </div>

        <div className="space-y-5 p-5">
          <section className="grid gap-3 md:grid-cols-3">
            <Detail label="Category" value={activityTypeLabel(event.actionType)} />
            <Detail label="Check" value={event.evaluationPhase === "output" ? "Response check" : "Request check"} />
            <Detail label="Evaluation time" value={`${Math.round(event.latencyMs)}ms`} />
          </section>

          <Separator />

          <section className="space-y-3">
            <h3 className="text-sm font-semibold">Why this happened</h3>
            <p className="text-sm text-muted-foreground">{activityExplanation(event.classification.reasoning, event.actionType)}</p>
          </section>

          <section className="space-y-3">
            <h3 className="text-sm font-semibold">Triggered rules</h3>
            {event.violations.length ? (
              event.violations.map((violation) => (
                <div key={violation.ruleId} className="rounded-md border p-3">
                  <div className="text-sm font-medium">{activityRuleName(violation.ruleName)}</div>
                  <details className="mt-2 text-xs text-muted-foreground"><summary>Technical reason</summary><p className="mt-2 break-words">{violation.message}</p></details>
                </div>
              ))
            ) : (
              <p className="text-sm text-muted-foreground">No rule violations were recorded.</p>
            )}
          </section>

          <section className="space-y-3">
            <h3 className="text-sm font-semibold">Response check</h3>
            {event.resultEval ? (
              <div className="space-y-3 rounded-md border p-3">
                <DecisionBadge decision={event.resultEval.decision} />
                <p className="text-sm text-muted-foreground">{event.resultEval.summary}</p>
                {event.resultEval.violations.map((violation) => (
                  <div key={violation} className="rounded-md bg-secondary px-3 py-2 text-xs">
                    {violation}
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">No output evaluation has been linked yet.</p>
            )}
          </section>

          <ContactIT event={event} />
          <ConfirmationNote event={event} />
          <PlatformIssueNote event={event} />
          <section className="space-y-3"><h3 className="text-sm font-semibold">Recorded prompt</h3><p className="whitespace-pre-wrap break-words rounded-lg border bg-background p-4 text-sm">{event.prompt ?? "No prompt was supplied by this integration."}</p></section>
          <section className="space-y-3"><h3 className="text-sm font-semibold">Tool call</h3><p className="break-all text-sm text-muted-foreground">{event.action}</p>{Object.keys(event.toolArgs ?? {}).length ? <JsonBlock title="Arguments" value={event.toolArgs} /> : <p className="text-sm text-muted-foreground">No arguments were supplied.</p>}</section>
          <p className="text-xs text-muted-foreground">{activityReference(event.id)}</p>
          <details className="space-y-3 rounded-lg border p-4"><summary className="cursor-pointer text-sm font-medium">Technical details</summary><p className="mt-3 break-all text-xs text-muted-foreground">Original reference: {event.auditId ?? event.id}</p><p className="break-all text-xs text-muted-foreground">Classification: {event.classification.ontologyIri}</p><p className="break-words text-xs text-muted-foreground">{event.classification.reasoning}</p><JsonBlock title="Full decision payload" value={event.fullPayload} /></details>

          <Button asChild className="w-full">
            <Link href={agentHref}>
              Ask Assistant
              <ExternalLink />
            </Link>
          </Button>
        </div>
      </aside>
    </div>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-xs uppercase text-muted-foreground">{label}</div>
      <div className="mt-1 truncate text-sm font-medium">{value}</div>
    </div>
  );
}

function JsonBlock({ title, value }: { title: string; value: unknown }) {
  return (
    <section className="space-y-3">
      <h3 className="text-sm font-semibold">{title}</h3>
      <pre className="max-h-72 overflow-auto rounded-md border bg-background p-3 text-xs text-muted-foreground">{JSON.stringify(value, null, 2)}</pre>
    </section>
  );
}

function dedupeEvents(events: AuditEvent[]): AuditEvent[] {
  const seen = new Set<string>();
  return events.filter((event) => {
    if (seen.has(event.id)) return false;
    seen.add(event.id);
    return true;
  });
}

function filterEvents(events: AuditEvent[], filters: AuditFilters) {
  return events.filter((event) => {
    if (filters.decision !== "all" && event.decision !== filters.decision) return false;
    if (filters.agentId !== "all" && event.agentId !== filters.agentId) return false;
    if (filters.actionType !== "all" && event.actionType !== filters.actionType) return false;
    if (filters.violatedShape !== "all" && !event.violations.some((violation) => violation.ruleName === filters.violatedShape)) return false;
    const hours = filters.timeRange === "1h" ? 1 : filters.timeRange === "24h" ? 24 : filters.timeRange === "7d" ? 168 : 720;
    return Date.now() - new Date(event.timestamp).getTime() <= hours * 60 * 60 * 1000;
  });
}
