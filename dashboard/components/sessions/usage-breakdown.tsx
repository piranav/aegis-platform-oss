import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { totalTokens } from "@/lib/telemetry-api";
import { formatCompact, formatNumber } from "@/lib/utils";
import type { UsageReport } from "@/types/domain";

/** Ranked token volume for one usage dimension, e.g. by model or by customer. */
export function UsageBreakdown({
  title,
  description,
  report,
  unattributedLabel = "Unattributed",
  isLoading
}: {
  title: string;
  description: string;
  report: UsageReport | undefined;
  unattributedLabel?: string;
  isLoading?: boolean;
}) {
  const rows = report?.rows ?? [];
  const max = Math.max(1, ...rows.map((row) => totalTokens(row.usage)));
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {isLoading ? <p className="text-sm text-muted-foreground">Loading usage...</p> : null}
        {!isLoading && rows.length === 0 ? <p className="text-sm text-muted-foreground">No model calls in this period.</p> : null}
        {rows.map((row) => {
          const tokens = totalTokens(row.usage);
          return (
            <div key={row.key ?? "unattributed"}>
              <div className="mb-1.5 flex items-baseline justify-between gap-3 text-sm">
                <span className="min-w-0 truncate">{row.label ?? row.key ?? unattributedLabel}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">
                  {formatCompact(tokens)} tokens · {formatNumber(row.llmCalls)} calls
                </span>
              </div>
              <div className="h-2 rounded-full bg-secondary">
                <div className="h-2 rounded-full bg-primary" style={{ width: `${(tokens / max) * 100}%` }} />
              </div>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
