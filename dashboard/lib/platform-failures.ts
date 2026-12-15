/**
 * Checks Aegis itself couldn't run. Aegis blocks the action (fails closed) and records one
 * of these messages, which aren't rules anyone wrote. The message text is matched by the
 * coding-assistant plugin, so it stays as the platform sends it; people see these names.
 */
const FAILURES: Record<string, { title: string; explanation: string }> = {
  "Output classification unavailable -- fail-closed": {
    title: "Couldn't check a tool's result",
    explanation: "Aegis couldn't run its check on what a tool returned, so it blocked the result to be safe. This is a problem on the Aegis side, not one of your rules."
  },
  "Classification unavailable -- fail-closed": {
    title: "Couldn't check an action",
    explanation: "Aegis couldn't classify this action, so it blocked it to be safe. This is a problem on the Aegis side, not one of your rules."
  },
  "SHACL validation error -- fail-closed": {
    title: "Couldn't evaluate rules for an action",
    explanation: "Aegis couldn't evaluate your rules for this action, so it blocked it to be safe. This is a problem on the Aegis side, not one of your rules."
  },
  "Output SHACL validation error -- fail-closed": {
    title: "Couldn't evaluate rules for a tool's result",
    explanation: "Aegis couldn't evaluate your rules for what a tool returned, so it blocked the result to be safe. This is a problem on the Aegis side, not one of your rules."
  }
};

export function platformFailure(message: string) {
  return FAILURES[message.trim()] ?? null;
}

/** The recorded reason a check couldn't run ("Cause: ValueError: ..."), when there is one. */
export function failureCause(...texts: Array<string | null | undefined>) {
  for (const text of texts) {
    const match = text?.match(/Cause: ([\s\S]+)$/);
    if (match) return match[1].trim();
  }
  return null;
}
