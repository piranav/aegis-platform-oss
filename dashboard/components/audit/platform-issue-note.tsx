import type { AuditEvent } from "@/types/domain";

/** Aegis couldn't run one of its checks for this event: say so, and why, in plain words. */
export function PlatformIssueNote({ event }: { event: AuditEvent }) {
  const issue = event.violations.find(v => v.platformIssue);
  if (!issue) return null;
  return <section role="note" className="rounded-lg border border-warn/40 bg-warn/5 p-5">
    <h2 className="font-semibold">{issue.ruleName}</h2>
    <p className="mt-2 text-sm text-muted-foreground">{issue.platformIssue}</p>
    <p className="mt-3 text-sm"><span className="text-xs text-muted-foreground">Recorded cause: </span><span className="break-words font-mono text-xs">{event.failureCause ?? "Not recorded for this event (it predates cause recording)."}</span></p>
  </section>;
}
