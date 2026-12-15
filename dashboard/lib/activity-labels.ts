/** Presentation labels only; stored identifiers and filter values stay unchanged. */
export function activityTypeLabel(value: string): string {
  const name = value.split(/[#:]/).pop()?.split("/").pop() ?? "";
  const labels: Record<string, string> = {
    Action: "General action",
    DatabaseQuery: "Database query",
    DestructiveAction: "Data deletion",
    DataAccessAction: "Data access",
    FinancialAction: "Financial action",
    ExternalCommunication: "External communication",
    ExternalCommunicationAction: "External communication",
    FileSystemAction: "File access",
    CredentialAccess: "Credential access",
    CredentialAccessAction: "Credential access",
  };
  return labels[name] ?? (name && !/^(action_|[a-f0-9]{16,})/i.test(name)
    ? name.replace(/([a-z])([A-Z])/g, "$1 $2").replaceAll("_", " ")
    : "Agent action");
}

export function activityName(value: string): string {
  if (!value || /^(https?:|urn:|aegis:)/i.test(value)) return "Agent request";
  const label = value.replaceAll("_", " ").replaceAll("-", " ");
  return label.charAt(0).toUpperCase() + label.slice(1);
}

export function activityReference(id: string): string {
  return `Request ${id.slice(0, 8).toUpperCase()}`;
}

export function activityRuleName(value: string): string {
  return /^(https?:|urn:|aegis:)/i.test(value) ? "Organization rule" : value.replaceAll("-", " ");
}

export function activityExplanation(reasoning: string, category: string): string {
  return reasoning && !/(?:aegis:|urn:aegis:|https?:\/\/[^\s]*ontology)/i.test(reasoning)
    ? reasoning
    : `This request was categorized as ${activityTypeLabel(category).toLowerCase()}.`;
}
