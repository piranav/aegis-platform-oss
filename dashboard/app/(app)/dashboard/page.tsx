"use client";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { DecisionBadge } from "@/components/audit/decision-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { aegisApi } from "@/lib/api-client";
import { roleLabel, usePermissions } from "@/lib/permissions";
import { relativeTime } from "@/lib/utils";

export default function DashboardPage() {
  const { data: access } = usePermissions();
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const audit = useQuery({ queryKey: ["dashboard", "audit"], queryFn: () => aegisApi.listAuditEvents({ limit: 10000, timeRange: "24h" }), enabled: Boolean(access?.can_read_activity) });
  const agentsQuery = useQuery({ queryKey: ["dashboard", "agents"], queryFn: aegisApi.listAgents });
  const rulesQuery = useQuery({ queryKey: ["rules"], queryFn: aegisApi.listRules });
  const events = audit.data ?? []; const agents = agentsQuery.data ?? []; const rules = rulesQuery.data ?? [];
  const blocked = events.filter(e => e.decision === "deny"); const review = events.filter(e => e.decision === "escalate");
  const error = audit.error ?? agentsQuery.error ?? rulesQuery.error;
  const counts = [
    { title: "Allowed", count: events.filter(e => e.decision === "allow").length, color: "bg-success" },
    { title: "Blocked", count: blocked.length, color: "bg-destructive" },
    { title: "Review required", count: review.length, color: "bg-warn" }
  ];
  const topRules = Object.entries(events.reduce<Record<string, number>>((acc, event) => { event.violations.forEach(v => { acc[v.ruleName] = (acc[v.ruleName] ?? 0) + 1; }); return acc; }, {})).sort((a, b) => b[1] - a[1]).slice(0, 5);
  // Checks Aegis couldn't run aren't rules: they're flagged as platform issues.
  const issues = Object.fromEntries(events.flatMap(e => e.violations).filter(v => v.platformIssue).map(v => [v.ruleName, v.platformIssue]));
  return <div className="space-y-6">
    <div className="flex flex-wrap items-center justify-between gap-4"><div><h1 className="text-2xl font-semibold">Overview</h1><p className="mt-1 text-sm text-muted-foreground">Your agents, their protection, and what needs attention.</p></div>{access?.can_read_activity && <Button asChild><Link href="/audit">View activity</Link></Button>}</div>
    {error && <p role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm text-destructive">{error instanceof Error ? error.message : "Unable to load overview"}</p>}
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <Metric label="Agents in your scope" value={agents.length} detail="Based on your team access" />
      <Metric label="Enabled rule definitions" value={rules.filter(r => r.enabled).length} detail="IT assigns these to teams and agents" />
      {access?.can_read_activity ? <><Metric label="Actions blocked" value={blocked.length} detail={`${events.length} evaluated actions in the last 24 hours`} /><Metric label="Review required" value={review.length} detail="Recorded actions routed for review" /></> : <><Metric label="Your access" value={me ? roleLabel(me.role) : "Loading…"} detail="Contact IT to request a different role" /><Metric label="Activity records" value="Restricted" detail="Your role cannot view recorded requests" /></>}
    </div>
    {access?.can_read_activity && <><Card><CardHeader><CardTitle>Needs attention</CardTitle><CardDescription>Actions that were routed for review. These are records, not an approval queue.</CardDescription></CardHeader><CardContent className="space-y-3">{!review.length && <p className="text-sm text-muted-foreground">No actions requiring review in the last 24 hours.</p>}{review.slice(0, 3).map(e => <Link className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4 hover:bg-secondary/30" key={e.id} href={`/audit/${e.id}`}><span>{e.agentName} · {e.action}</span><DecisionBadge decision={e.decision} /></Link>)}</CardContent></Card>
    <div className="grid gap-5 lg:grid-cols-2"><Card><CardHeader><CardTitle>Action outcomes</CardTitle><CardDescription>Last 24 hours · up to 10,000 recorded evaluations</CardDescription></CardHeader><CardContent className="space-y-5">{counts.map(c => <div key={c.title}><div className="mb-2 flex justify-between text-sm"><span>{c.title}</span><span className="font-semibold">{c.count}</span></div><div className="h-2 rounded-full bg-secondary"><div className={`h-2 rounded-full ${c.color}`} style={{ width: `${events.length ? c.count / events.length * 100 : 0}%` }} /></div></div>)}</CardContent></Card><Card><CardHeader><CardTitle>Most triggered rules</CardTitle><CardDescription>Rules involved in blocked actions or actions requiring review.</CardDescription></CardHeader><CardContent className="divide-y">{!topRules.length && <p className="text-sm text-muted-foreground">No rule triggers recorded in this time window.</p>}{topRules.map(([name, count]) => <div key={name} className="flex items-start gap-4 py-3"><div className="min-w-0 flex-1"><p className="break-words text-sm">{name}{issues[name] && <Badge variant="warning" className="ml-2 align-middle">Platform issue</Badge>}</p>{issues[name] && <p className="mt-1 text-xs text-muted-foreground">{issues[name]} <Link className="text-primary" href="/audit">See it in Activity</Link></p>}</div><span className="shrink-0 rounded bg-secondary px-2 py-1 text-sm font-semibold">{count}</span></div>)}</CardContent></Card></div>
    <Card><CardHeader><CardTitle>Recent activity</CardTitle><CardDescription>Allowed, blocked, and reviewed actions. Open a record to see the request and reason.</CardDescription></CardHeader><CardContent className="divide-y">{!events.length && <p className="text-sm text-muted-foreground">No activity recorded in the last 24 hours.</p>}{events.slice(0, 5).map(e => <Link key={e.id} href={`/audit/${e.id}`} className="flex flex-wrap items-center justify-between gap-3 py-4"><div><p className="font-medium">{e.action}</p><p className="text-sm text-muted-foreground">{e.agentName} · {relativeTime(e.timestamp)}</p></div><DecisionBadge decision={e.decision} /></Link>)}</CardContent></Card></>}
    {access?.can_administer && <Card><CardHeader><CardTitle>Set up protection</CardTitle><CardDescription>Connect an agent, apply team rules, then verify a test action before relying on protection.</CardDescription></CardHeader><CardContent className="flex flex-wrap gap-3"><Button asChild variant="outline"><Link href="/agents/new">Connect an agent</Link></Button><Button asChild variant="outline"><Link href="/settings/people">Manage people and access</Link></Button><Button asChild variant="outline"><Link href="/rules">Configure rules</Link></Button></CardContent></Card>}
  </div>;
}
function Metric({ label, value, detail }: { label: string; value: string | number; detail: string }) { return <Card><CardContent className="pt-5"><p className="text-sm text-muted-foreground">{label}</p><p className="mt-2 text-2xl font-semibold">{value}</p><p className="mt-2 text-xs text-muted-foreground">{detail}</p></CardContent></Card>; }
