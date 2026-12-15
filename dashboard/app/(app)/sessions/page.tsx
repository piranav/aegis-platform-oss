"use client";

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import * as React from "react";

import { AgentSessionsView, type AgentFilters } from "@/components/sessions/agent-sessions-view";
import { AssistantSessionsView, type AssistantFilters } from "@/components/sessions/assistant-sessions-view";
import { Button } from "@/components/ui/button";
import { aegisApi } from "@/lib/api-client";
import { usePermissions } from "@/lib/permissions";
import { cn } from "@/lib/utils";
import type { SessionStatus } from "@/types/domain";

const VIEWS = {
  agents: {
    label: "Agents",
    description: "Each run of your organization's agents, from request to answer: the models it called, the tools it used, and the tokens it spent."
  },
  assistants: {
    label: "Coding assistants",
    description: "People's Claude Code and Codex sessions, reported by the Aegis plugin: who used which assistant, on which models, and how many tokens."
  }
} as const;
type View = keyof typeof VIEWS;

// Every filter lives in the URL, so a session's back link returns to this exact view.
const PARAMS = ["view", "agent", "status", "customer", "tool", "person", "empty", "mine"] as const;

export default function SessionsPage() {
  return (
    <React.Suspense fallback={<p className="text-sm text-muted-foreground">Loading sessions...</p>}>
      <SessionsWorkspace />
    </React.Suspense>
  );
}

function SessionsWorkspace() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const view: View = params.get("view") === "assistants" ? "assistants" : "agents";
  const status = (params.get("status") ?? "") as SessionStatus | "";
  // Everyone sees their own agents' and coding assistants' sessions; team access adds more.
  const { data: access } = usePermissions();
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const teamAccess = Boolean(access?.can_read_sessions);
  const mine = params.get("mine") ? params.get("mine") === "1" : Boolean(access) && !teamAccess;
  const myId = mine ? me?.id ?? "" : "";

  const update = React.useCallback(
    (next: Record<string, string>) => {
      const merged = new URLSearchParams(params.toString());
      for (const [key, value] of Object.entries(next)) {
        if (value) merged.set(key, value);
        else merged.delete(key);
      }
      const query = merged.toString();
      router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
    },
    [params, pathname, router]
  );
  const switchView = (next: View) => {
    // Filters belong to one view; start the other one fresh.
    const cleared = Object.fromEntries(PARAMS.map((key) => [key, ""]));
    update({ ...cleared, view: next === "agents" ? "" : next });
  };

  const query = params.toString();
  const returnTo = query ? `${pathname}?${query}` : pathname;
  const empty = params.get("empty") ?? "";
  const agentFilters: AgentFilters = { agent: params.get("agent") ?? "", status, customer: params.get("customer") ?? "", empty, owner: myId };
  const assistantFilters: AssistantFilters = { tool: params.get("tool") ?? "", person: myId || (params.get("person") ?? ""), status, empty };
  const onAgentChange = React.useCallback((next: Partial<AgentFilters>) => update(next as Record<string, string>), [update]);
  const onAssistantChange = React.useCallback((next: Partial<AssistantFilters>) => update(next as Record<string, string>), [update]);

  return (
    <div className="space-y-6">
      <div className="space-y-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-normal">Sessions</h1>
          <p className="text-sm text-muted-foreground">{VIEWS[view].description}</p>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b pb-3">
          <nav aria-label="Session sections" className="flex flex-wrap gap-2">
            {(Object.keys(VIEWS) as View[]).map((key) => (
              <Button key={key} variant={view === key ? "default" : "ghost"} aria-current={view === key ? "page" : undefined} onClick={() => switchView(key)}>
                {VIEWS[key].label}
              </Button>
            ))}
          </nav>
          {teamAccess && (
            <div role="tablist" aria-label="Whose sessions" className="inline-flex rounded-lg border bg-secondary/50 p-1">
              {([["", "Everything I can see"], ["1", "Only mine"]] as const).map(([value, label]) => (
                <button key={label} type="button" role="tab" aria-selected={mine === (value === "1")} onClick={() => update({ mine: value, person: "" })} className={cn("rounded-md px-3 py-1.5 text-sm transition-colors", mine === (value === "1") ? "bg-card font-medium shadow-sm" : "text-muted-foreground hover:text-foreground")}>
                  {label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
      {view === "agents" ? (
        <AgentSessionsView filters={agentFilters} onChange={onAgentChange} returnTo={returnTo} />
      ) : (
        <AssistantSessionsView filters={assistantFilters} onChange={onAssistantChange} returnTo={returnTo} />
      )}
    </div>
  );
}
