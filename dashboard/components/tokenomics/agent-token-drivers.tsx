"use client";

import { useQuery } from "@tanstack/react-query";

import { TokenDrivers } from "@/components/tokenomics/token-drivers";
import { tokenomicsApi } from "@/lib/tokenomics-api";

/** An agent's or assistant's token drivers over the last 30 days. */
export function AgentTokenDrivers({ agentId, title = "Token drivers · last 30 days" }: { agentId: string; title?: string }) {
  const query = useQuery({
    queryKey: ["tokenomics", "agent", agentId],
    queryFn: () => tokenomicsApi.drivers({ agentId, limit: 20 })
  });
  return (
    <TokenDrivers
      query={query}
      title={title}
      description="Which tools, MCP servers, connectors, skills, and subagents drive token spend, on which model, and what a cheaper tier would cost."
    />
  );
}
