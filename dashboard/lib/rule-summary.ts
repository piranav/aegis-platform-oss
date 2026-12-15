// Summaries preserve the actual selectors; unsupported expressions stay in technical details.
export function ruleSummary(source: string) {
  if (source.startsWith("# Imported platform")) return { effect: "Built-in", summary: "Built-in protection. Open technical details for the original definition." };
  const outcome = source.match(/^\s*then\s+(deny|escalate|allow)/m)?.[1];
  const effect = outcome === "deny" ? "Block" : outcome === "escalate" ? "Review required" : outcome === "allow" ? "Allow" : "Evaluate";
  const selectors = [...source.matchAll(/^\s*(where|require)\s+(.+)$/gm)].map(m => m[2].replace(/concept "([^"]+)"/g, '$1').replace(/tool_name/g, "Tool").replace(/target_entity/g, "Destination").replace(/human_approval/g, "human approval"));
  const tool = source.match(/^\s*where\s+tool_name\s*=\s*"([^"]+)"\s*$/m)?.[1];
  if (tool && selectors.length === 1) return { effect, summary: `${outcome === "escalate" ? "Require review for" : effect} calls to ${tool}.` };
  const action = source.match(/^\s*when\s+(.+)$/m)?.[1]?.replace(/^Action$/, "any action").replace(/([a-z])([A-Z])/g, "$1 $2") ?? "an action";
  return { effect, summary: `${outcome === "escalate" ? "Require review for" : effect} ${action}${selectors.length ? ` when ${selectors.join(" and ")}` : ""}.` };
}
