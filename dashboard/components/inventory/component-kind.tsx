import { Bot, Cpu, Network, Plug, Puzzle, Server, Sparkles, Wrench, type LucideIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { ComponentKind, DependencyStatus } from "@/types/domain";

export const COMPONENT_KINDS: Record<ComponentKind, { label: string; plural: string; icon: LucideIcon }> = {
  model: { label: "Model", plural: "Models", icon: Cpu },
  tool: { label: "Tool", plural: "Tools", icon: Wrench },
  mcp_server: { label: "MCP server", plural: "MCP servers", icon: Server },
  connector: { label: "Connector", plural: "Connectors", icon: Plug },
  skill: { label: "Skill", plural: "Skills", icon: Sparkles },
  plugin: { label: "Plugin", plural: "Plugins", icon: Puzzle },
  subagent: { label: "Subagent", plural: "Subagents", icon: Bot },
  remote_agent: { label: "Remote agent", plural: "Remote agents", icon: Network }
};

/** Kinds in the order the dashboard lists them: what the agent thinks with, then what it reaches. */
export const KIND_ORDER: ComponentKind[] = ["model", "mcp_server", "connector", "tool", "skill", "plugin", "subagent", "remote_agent"];

export function KindIcon({ kind, className = "h-4 w-4" }: { kind: ComponentKind; className?: string }) {
  const Icon = COMPONENT_KINDS[kind]?.icon ?? Wrench;
  return <Icon className={className} aria-hidden />;
}

const STATUS = {
  in_use: { variant: "success", label: "In use", hint: "Declared and used" },
  unused: { variant: "secondary", label: "Unused", hint: "Declared but never used: capability the agent may not need" },
  undeclared: { variant: "warning", label: "Undeclared", hint: "Used without being declared: a shadow dependency" },
  removed: { variant: "outline", label: "Removed", hint: "No longer declared" }
} as const satisfies Record<DependencyStatus, { variant: "success" | "secondary" | "warning" | "outline"; label: string; hint: string }>;

export function DependencyStatusBadge({ status }: { status: DependencyStatus }) {
  const { variant, label, hint } = STATUS[status];
  return (
    <Badge variant={variant} title={hint}>
      {label}
    </Badge>
  );
}

export function statusLabel(status: DependencyStatus) {
  return STATUS[status].label;
}
