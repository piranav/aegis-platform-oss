"use client";

import { type UseQueryResult } from "@tanstack/react-query";
import { ArrowDownRight, Info } from "lucide-react";
import Link from "next/link";
import * as React from "react";

import { COMPONENT_KINDS, KindIcon } from "@/components/inventory/component-kind";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type DriverHint, type DriverRow, type TokenDriversReport, type TokenSplit } from "@/lib/tokenomics-api";
import { cn, formatCompact } from "@/lib/utils";

const MAX_MAJOR_ROWS = 6;
const MINOR_SHARE = 0.01;
// Below this, a cheaper model saves too little to be worth testing.
const MIN_SAVING_USD = 0.01;

const HINTS: Record<DriverHint, { label: string; title: string }> = {
  result_heavy: { label: "Large results", title: "Its results average over 4K tokens. Trimming or summarizing them cuts every later call's input." },
  long_lived_results: {
    label: "Re-read often",
    title: "Its results stay in context and are re-read many times over. Clearing old tool results (context editing) or ending sessions sooner helps."
  },
  delegated: { label: "Subagent", title: "Exact: every model call this subagent made." },
  unpriced: { label: "No price", title: "AEGIS doesn't have a price for this model yet." }
};

/** Where an agent's tokens went: which tools drove them, on which model, at what cost. */
export function TokenDrivers({
  query,
  title = "Token drivers",
  description,
  emptyMessage = "No tool-driven usage reported yet."
}: {
  query: UseQueryResult<TokenDriversReport>;
  title?: string;
  description: string;
  emptyMessage?: string;
}) {
  const report = query.data;
  const [showMethod, setShowMethod] = React.useState(false);
  const [showAll, setShowAll] = React.useState(false);
  // The few drivers that matter first; the long tail of tiny ones on request.
  const major = report?.drivers.filter((row, index) => index < MAX_MAJOR_ROWS && row.share >= MINOR_SHARE) ?? [];
  const minor = report?.drivers.slice(major.length) ?? [];
  const visible = showAll ? report?.drivers ?? [] : major;

  return (
    <Card>
      <CardHeader className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <CardTitle>{title}</CardTitle>
            <CardDescription>{description}</CardDescription>
          </div>
          {report ? (
            <div className="text-right">
              <p className="text-2xl font-semibold tabular-nums">{usd(report.totalCostUsd) ?? `${formatCompact(total(report.totalTokens))} tokens`}</p>
              <p className="text-xs text-muted-foreground">
                {formatCompact(total(report.totalTokens))} tokens · {Math.round(report.attributedShare * 100)}% traced to tools
              </p>
            </div>
          ) : null}
        </div>
        {report?.unpricedModels.length ? <UnpricedModels models={report.unpricedModels} /> : null}
      </CardHeader>
      <CardContent className="space-y-3">
        {query.error ? <p className="text-sm text-destructive">{query.error instanceof Error ? query.error.message : "Unable to load token drivers"}</p> : null}
        {query.isLoading ? <p className="text-sm text-muted-foreground">Loading token drivers...</p> : null}
        {report && report.drivers.length === 0 && report.unattributed.length === 0 ? <p className="text-sm text-muted-foreground">{emptyMessage}</p> : null}
        {report && (report.drivers.length > 0 || report.unattributed.length > 0) ? (
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Driver</TableHead>
                  <TableHead>Model</TableHead>
                  <TableHead className="text-right">Tokens</TableHead>
                  <TableHead className="text-right">Cost</TableHead>
                  <TableHead className="w-[22%]">Share</TableHead>
                  <TableHead>Try</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {visible.map((row) => (
                  <DriverTableRow key={`${row.driver}:${row.componentPath}:${row.model}`} row={row} />
                ))}
                {minor.length ? (
                  <TableRow>
                    <TableCell colSpan={6}>
                      <button type="button" className="text-xs text-primary hover:underline" onClick={() => setShowAll((v) => !v)}>
                        {showAll
                          ? "Show only the main drivers"
                          : `${minor.length} smaller ${minor.length === 1 ? "driver" : "drivers"} (${Math.round(minor.reduce((sum, r) => sum + r.share, 0) * 100)}% together)`}
                      </button>
                    </TableCell>
                  </TableRow>
                ) : null}
                {report.unattributed.map((row) => (
                  <TableRow key={`rest:${row.model}`} className="text-muted-foreground">
                    <TableCell>
                      <span className="font-medium text-foreground/80">Prompts, conversation &amp; reasoning</span>
                      <span className="block text-xs">System prompt, messages, thinking, and tool definitions</span>
                    </TableCell>
                    <TableCell className="whitespace-nowrap font-mono text-xs">{row.model}</TableCell>
                    <TokenCell tokens={row.tokens} />
                    <TableCell className="text-right tabular-nums">{usd(row.costUsd) ?? "—"}</TableCell>
                    <ShareCell share={row.share} muted />
                    <TableCell />
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        ) : null}
        {report ? (
          <button type="button" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground" onClick={() => setShowMethod((v) => !v)}>
            <Info className="h-3.5 w-3.5" />
            How this is measured
          </button>
        ) : null}
        {showMethod && report ? <p className="max-w-3xl text-xs text-muted-foreground">{report.method} Re-reads are counted each time a later call reads a result, mostly from the cache.</p> : null}
      </CardContent>
    </Card>
  );
}

function DriverTableRow({ row }: { row: DriverRow }) {
  const kind = COMPONENT_KINDS[row.componentKind];
  const name = row.componentId ? (
    <Link href={`/dependencies/${row.componentId}`} className="font-medium hover:underline">
      {row.componentPath}
    </Link>
  ) : (
    <span className="font-medium">{row.componentPath}</span>
  );
  const saving = row.cheaperCostUsd !== null && row.costUsd ? 1 - row.cheaperCostUsd / row.costUsd : null;
  return (
    <TableRow>
      <TableCell className="max-w-[22rem]">
        <div className="flex items-start gap-2">
          <KindIcon kind={row.componentKind} className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <div className="truncate">{name}</div>
            <p className="text-xs text-muted-foreground">
              {kind?.label ?? row.componentKind} · {row.driver === "delegated"
                ? `${row.modelCalls} subagent ${plural(row.modelCalls, "call")}`
                : `${row.toolCalls} ${plural(row.toolCalls, "call")}, ~${formatCompact(row.avgResultTokens)} tokens per result`}
              {row.estimated ? " · estimated" : " · exact"}
            </p>
            {row.hints.filter((h) => h !== "unpriced").length ? (
              <div className="mt-1 flex flex-wrap gap-1">
                {row.hints
                  .filter((h) => h !== "unpriced")
                  .map((hint) => (
                    <Badge key={hint} variant={hint === "delegated" ? "outline" : "warning"} title={HINTS[hint].title}>
                      {HINTS[hint].label}
                    </Badge>
                  ))}
              </div>
            ) : null}
          </div>
        </div>
      </TableCell>
      <TableCell className="whitespace-nowrap font-mono text-xs">{row.model}</TableCell>
      <TokenCell tokens={row.tokens} />
      <TableCell className="text-right tabular-nums">{usd(row.costUsd) ?? <span className="text-muted-foreground">No price</span>}</TableCell>
      <ShareCell share={row.share} />
      <TableCell className="text-xs">
        {row.cheaperModel && saving !== null && saving > 0.05 && (row.costUsd ?? 0) - (row.cheaperCostUsd ?? 0) >= MIN_SAVING_USD ? (
          <span className="inline-flex items-start gap-1 text-success" title="Same tokens at the cheaper model's list price. Check quality before switching.">
            <ArrowDownRight className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>
              {usd(row.cheaperCostUsd)} on <span className="font-mono">{row.cheaperModel}</span>
              <span className="block text-muted-foreground">−{Math.round(saving * 100)}% if quality holds</span>
            </span>
          </span>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </TableCell>
    </TableRow>
  );
}

function TokenCell({ tokens }: { tokens: TokenSplit }) {
  const cached = tokens.inputTokens ? Math.round((tokens.cachedInputTokens / tokens.inputTokens) * 100) : 0;
  return (
    <TableCell className="text-right tabular-nums" title={`${tokens.inputTokens} in (${tokens.cachedInputTokens} cached) · ${tokens.outputTokens} out`}>
      {formatCompact(tokens.inputTokens + tokens.outputTokens)}
      <span className="block text-xs text-muted-foreground">{tokens.inputTokens ? `${cached}% cached` : "output"}</span>
    </TableCell>
  );
}

function ShareCell({ share, muted }: { share: number; muted?: boolean }) {
  return (
    <TableCell>
      <div className="flex items-center gap-2">
        <div className="h-2 flex-1 rounded-full bg-secondary">
          <div className={cn("h-2 rounded-full", muted ? "bg-muted-foreground/40" : "bg-primary")} style={{ width: `${Math.max(1, Math.round(share * 100))}%` }} />
        </div>
        <span className="w-9 text-right text-xs tabular-nums text-muted-foreground">{Math.round(share * 100)}%</span>
      </div>
    </TableCell>
  );
}

function UnpricedModels({ models }: { models: string[] }) {
  return (
    <div className="rounded-md border border-warn/40 bg-warn/10 p-3 text-xs">
      No price yet for {models.map((m) => <span key={m} className="font-mono">{m} </span>)}— its usage is counted but not costed until AEGIS adds the model&apos;s price.
    </div>
  );
}

function total(tokens: TokenSplit) {
  return tokens.inputTokens + tokens.outputTokens;
}

function usd(value: number | null) {
  if (value === null) return null;
  const digits = value < 0.01 ? 4 : value < 1 ? 3 : 2;
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: digits }).format(value);
}

function plural(count: number, word: string) {
  return count === 1 ? word : `${word}s`;
}
