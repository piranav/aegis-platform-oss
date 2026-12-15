import { relativeTime } from "@/lib/utils";
import type { AuditEvent } from "@/types/domain";

/** The person using the agent confirmed this call in the conversation, as a rule asked. */
export function ConfirmationNote({ event }: { event: AuditEvent }) {
  const confirmation = event.confirmation;
  if (!confirmation) return null;
  const inPrompt = confirmation.source === "assistant_prompt";
  return <section className="rounded-lg border border-success/30 bg-success/5 p-5">
    <h2 className="font-semibold">{inPrompt ? "Allowed by the person in the assistant's permission prompt" : "Confirmed by the user in the conversation"}</h2>
    <p className="mt-2 text-sm text-muted-foreground">An organization rule held this action until the person using the agent agreed to it.</p>
    <dl className="mt-3 space-y-2 text-sm">
      <div><dt className="text-xs text-muted-foreground">{inPrompt ? "The prompt asked" : "The agent asked"}</dt><dd className="break-words">{confirmation.question}</dd></div>
      {!inPrompt && <div><dt className="text-xs text-muted-foreground">They replied</dt><dd className="break-words">&ldquo;{confirmation.reply ?? "Yes"}&rdquo;</dd></div>}
      {confirmation.judgement && <div><dt className="text-xs text-muted-foreground">How Aegis read it</dt><dd className="break-words">{confirmation.judgement}</dd></div>}
      <div><dt className="text-xs text-muted-foreground">Confirmed by</dt><dd>{confirmation.confirmedBy ?? "The agent's user (no user ID was supplied)"}{confirmation.confirmedAt ? ` · ${relativeTime(confirmation.confirmedAt)}` : ""}</dd></div>
    </dl>
  </section>;
}
