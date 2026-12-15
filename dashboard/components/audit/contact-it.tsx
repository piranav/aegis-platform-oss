"use client";
import { activityReference } from "@/lib/activity-labels";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { governanceRequest } from "@/lib/governance-api";
import { Button } from "@/components/ui/button";
import type { AuditEvent } from "@/types/domain";
export function ContactIT({ event }: { event: AuditEvent }) {
  const { data: contact } = useQuery({ queryKey: ["it-contact"], queryFn: () => governanceRequest<{ email: string }>("organization/it-contact") });
  const [copied, setCopied] = useState(false);
  if (event.decision === "allow") return null;
  const reference = event.id;
  const text = `Please review this Aegis action.\nAgent: ${event.agentName}\nTool: ${event.action}\nOutcome: ${event.decision === "deny" ? "Blocked" : "Review required"}\nReference: ${reference}`;
  return <section className="rounded-lg border border-primary/30 bg-primary/5 p-5">
    <h2 className="font-semibold">{event.violations.some(v => v.platformIssue) ? "This was blocked because Aegis couldn't run a check" : event.decision === "deny" ? "This action was blocked by an organization rule" : "This action needed the user's confirmation"}</h2>
    {event.decision !== "deny" && <p className="mt-2 text-sm text-muted-foreground">The agent was told to ask the person using it before going ahead. If they confirmed, the action ran and shows in Activity as a separate allowed action.</p>}
    <p className="mt-2 text-sm text-muted-foreground">Contact IT if you need help. Share the reference below so they can find the recorded request and decision.</p>
    <p className="mt-3 break-all text-xs text-muted-foreground">Reference: {activityReference(event.id)}</p>
    <div className="mt-4 flex flex-wrap gap-3">{contact?.email && <Button asChild><a href={`mailto:${contact.email}?subject=${encodeURIComponent("Review an Aegis action")}&body=${encodeURIComponent(text)}`}>Contact IT</a></Button>}<Button variant="outline" onClick={async () => { try { await navigator.clipboard.writeText(text); setCopied(true); } catch { setCopied(false); } }}>{copied ? "Reference copied" : "Copy reference for IT"}</Button></div>
    {!contact?.email && <p className="mt-3 text-xs text-muted-foreground">Your organization has not configured an IT email. Share the reference through your usual support channel.</p>}
    {copied && <p role="status" className="mt-2 text-xs">Ready to share with IT. Prompt and tool arguments are not included in this message.</p>}
  </section>;
}
