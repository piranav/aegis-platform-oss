"use client";

import { ChevronDown, ChevronRight, TriangleAlert } from "lucide-react";
import Link from "next/link";
import * as React from "react";

import { COMPONENT_KINDS, DependencyStatusBadge, KIND_ORDER, KindIcon } from "@/components/inventory/component-kind";
import { dependencySource } from "@/lib/inventory-api";
import { formatNumber, relativeTime } from "@/lib/utils";
import type { DependencyNode } from "@/types/domain";

/** An agent's bill of materials: top-level components grouped by kind, children nested. */
export function DependencyTree({ dependencies }: { dependencies: DependencyNode[] }) {
  const groups = KIND_ORDER.map((kind) => ({ kind, nodes: dependencies.filter((node) => node.kind === kind) })).filter(
    (group) => group.nodes.length > 0
  );
  return (
    <div className="space-y-5">
      {groups.map(({ kind, nodes }) => (
        <section key={kind} aria-label={COMPONENT_KINDS[kind].plural}>
          <h3 className="mb-2 flex items-center gap-2 font-mono text-[0.7rem] uppercase tracking-[0.12em] text-muted-foreground">
            <KindIcon kind={kind} className="h-3.5 w-3.5" />
            {COMPONENT_KINDS[kind].plural}
            <span className="tabular-nums">· {nodes.length}</span>
          </h3>
          <ul className="divide-y divide-border/60 rounded-md border border-border/70">
            {nodes.map((node) => (
              <DependencyRow key={node.componentId} node={node} depth={0} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function DependencyRow({ node, depth }: { node: DependencyNode; depth: number }) {
  const [open, setOpen] = React.useState(depth === 0 && node.children.length <= 8);
  const hasChildren = node.children.length > 0;
  const details = [node.details.transport, node.details.locator, node.details.version && `v${node.details.version}`].filter(Boolean);
  const heldBy = node.details.attributes?.agents;
  return (
    <li>
      <div className="flex items-start gap-3 px-3 py-2.5" style={{ paddingLeft: `${0.75 + depth * 1.5}rem` }}>
        <button
          type="button"
          className="mt-0.5 text-muted-foreground disabled:opacity-0"
          onClick={() => setOpen((value) => !value)}
          disabled={!hasChildren}
          aria-label={open ? `Collapse ${node.name}` : `Expand ${node.name}`}
          aria-expanded={hasChildren ? open : undefined}
        >
          {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </button>
        <KindIcon kind={node.kind} className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Link href={`/dependencies/${node.componentId}`} className="font-medium hover:underline">
              {node.name}
            </Link>
            <DependencyStatusBadge status={node.status} />
            {node.configChangedAt ? (
              <span className="inline-flex items-center gap-1 text-xs text-warn" title="The declared configuration changed, e.g. an MCP server's tool definitions">
                <TriangleAlert className="h-3.5 w-3.5" />
                changed {relativeTime(node.configChangedAt)}
              </span>
            ) : null}
            {hasChildren ? <span className="text-xs text-muted-foreground">{node.children.length} inside</span> : null}
            {dependencySource(node).map((source) => (
              <span key={source} className="rounded-sm border border-border/70 px-1.5 py-0.5 text-[0.65rem] text-muted-foreground">
                {source}
              </span>
            ))}
          </div>
          {node.description ? <p className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">{node.description}</p> : null}
          {details.length || typeof heldBy === "string" ? (
            <p className="mt-0.5 truncate font-mono text-[0.7rem] text-muted-foreground">
              {details.join(" · ")}
              {typeof heldBy === "string" ? `${details.length ? " · " : ""}held by ${heldBy}` : ""}
            </p>
          ) : null}
        </div>
        <div className="shrink-0 text-right text-xs tabular-nums text-muted-foreground">
          <div>{node.useCount ? `${formatNumber(node.useCount)} ${node.useCount === 1 ? "use" : "uses"}` : "no uses"}</div>
          <div>{node.lastUsedAt ? relativeTime(node.lastUsedAt) : "—"}</div>
        </div>
      </div>
      {hasChildren && open ? (
        <ul className="divide-y divide-border/40 border-t border-border/40">
          {node.children.map((child) => (
            <DependencyRow key={child.componentId} node={child} depth={depth + 1} />
          ))}
        </ul>
      ) : null}
    </li>
  );
}
