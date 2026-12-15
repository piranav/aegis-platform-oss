import { Badge } from "@/components/ui/badge";
import type { SessionStatus } from "@/types/domain";

const variants = {
  active: { variant: "default", label: "Active" },
  // Active, but nothing for 30 minutes and its end was never reported.
  idle: { variant: "secondary", label: "Idle" },
  completed: { variant: "success", label: "Completed" },
  failed: { variant: "destructive", label: "Failed" },
  interrupted: { variant: "warning", label: "Interrupted" }
} as const satisfies Record<SessionStatus, { variant: "default" | "secondary" | "success" | "destructive" | "warning"; label: string }>;

export function SessionStatusBadge({ status }: { status: SessionStatus }) {
  const { variant, label } = variants[status];
  const title = status === "idle" ? "No activity for 30 minutes; the assistant never reported the session ending" : undefined;
  return (
    <Badge variant={variant} title={title}>
      {label}
    </Badge>
  );
}
