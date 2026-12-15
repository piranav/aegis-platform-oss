import type { BadgeProps } from "@/components/ui/badge";
import type { Subscription, SubscriptionStatus } from "@/lib/governance-api";

/**
 * A connected plugin that hasn't been heard from for this long is shown as idle. Aegis
 * can't tell an unused assistant from one whose plugin was disabled or uninstalled (those
 * run no plugin code), so a quiet subscription isn't presented as connected. The server
 * marks it disconnected after 72 hours of silence.
 */
export const IDLE_AFTER_MS = 60 * 60 * 1000;

export type SubscriptionDisplayStatus = SubscriptionStatus | "idle" | "waiting";

export const SUBSCRIPTION_STATUS: Record<SubscriptionDisplayStatus, { label: string; variant: BadgeProps["variant"] }> = {
  active: { label: "Connected", variant: "success" },
  waiting: { label: "Waiting for first session", variant: "warning" },
  idle: { label: "Idle", variant: "secondary" },
  invited: { label: "Invited", variant: "secondary" },
  disconnected: { label: "Disconnected", variant: "warning" },
  suspended: { label: "Suspended", variant: "destructive" },
  revoked: { label: "Revoked", variant: "outline" }
};

export const IDLE_HINT =
  "No plugin activity in the last hour. The assistant may be unused, or its plugin disabled or uninstalled. After 72 hours of silence it counts as disconnected.";

export const WAITING_HINT =
  "The connect code was redeemed, but the assistant hasn't reported in since. Redeeming a code doesn't run the plugin inside the assistant, so nothing is checked yet. Start a new session; if this stays, the plugin may be disabled or its hooks failing (on Windows, check that python3 runs).";

/** The hint shown on a status badge, if any. */
export function statusHint(status: SubscriptionDisplayStatus) {
  return status === "idle" ? IDLE_HINT : status === "waiting" ? WAITING_HINT : undefined;
}

export function displayStatus(sub: Pick<Subscription, "status" | "last_seen_at" | "last_event">, now = Date.now()): SubscriptionDisplayStatus {
  if (sub.status !== "active") return sub.status;
  // Only a session or a checked call shows the plugin runs inside the assistant.
  if (sub.last_event === "connect") return "waiting";
  const seen = sub.last_seen_at ? new Date(sub.last_seen_at).getTime() : NaN;
  return Number.isNaN(seen) || now - seen > IDLE_AFTER_MS ? "idle" : "active";
}
