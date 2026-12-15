import { Badge } from "@/components/ui/badge";
import type { Decision, RuleSeverity } from "@/types/domain";

export function DecisionBadge({ decision }: { decision: Decision }) {
  if (decision === "allow") return <Badge variant="success">Allowed</Badge>;
  if (decision === "escalate") return <Badge variant="warning">Review required</Badge>;
  return <Badge variant="destructive">Blocked</Badge>;
}

export function SeverityBadge({ severity }: { severity: RuleSeverity }) {
  const variant = severity === "critical" || severity === "high" ? "destructive" : severity === "medium" ? "warning" : "secondary";
  return <Badge variant={variant}>{severity}</Badge>;
}
