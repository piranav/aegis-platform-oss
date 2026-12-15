export const AEGIS_DSL_LANGUAGE_ID = "aegis-dsl";

export const DSL_KEYWORDS = ["policy", "when", "where", "require", "limit", "then", "reason"] as const;

export const DSL_PROPERTIES = [
  "amount",
  "user_context",
  "human_approval",
  "risk_level",
  "path",
  "target_branch",
  "command",
  "recipients"
] as const;

export const ONTOLOGY_CLASSES = [
  "FinancialAction",
  "MoneyTransfer",
  "AccountModification",
  "DataAccessAction",
  "PIIAccess",
  "PHIAccess",
  "DatabaseQuery",
  "CommunicationAction",
  "EmailAction",
  "NotificationAction",
  "DestructiveAction",
  "CodeAction",
  "FileAccessAction",
  "ShellCommandAction",
  "GitCommitAction",
  "PackageInstallAction",
  "NetworkRequestAction"
] as const;

export const DSL_TEMPLATE_KEYS = ["financial", "pii", "destructive", "rate"] as const;

export type DslTemplateKey = (typeof DSL_TEMPLATE_KEYS)[number];

export interface DslTemplate {
  key: DslTemplateKey;
  label: string;
  source: string;
}

export const DSL_TEMPLATES: DslTemplate[] = [
  {
    key: "financial",
    label: "Financial threshold",
    source:
      'policy "test"\n' +
      "  when FinancialAction\n" +
      "  where amount > 1000\n" +
      "  then deny\n" +
      '  reason "Financial actions over threshold require review"'
  },
  {
    key: "pii",
    label: "PII auth",
    source:
      'policy "pii-auth"\n' +
      "  when PIIAccess\n" +
      "  require user_context\n" +
      "  then deny\n" +
      '  reason "PII access requires authenticated user context"'
  },
  {
    key: "destructive",
    label: "Destructive approval",
    source:
      'policy "destructive-approval"\n' +
      "  when DestructiveAction\n" +
      "  require human_approval\n" +
      "  then deny\n" +
      '  reason "Destructive actions require human approval"'
  },
  {
    key: "rate",
    label: "Rate limit",
    source:
      'policy "email-rate"\n' +
      "  when EmailAction\n" +
      "  limit 10 per 1 hour\n" +
      "  then escalate\n" +
      '  reason "Too many email actions in a short window"'
  }
];

export function getDslTemplate(key: DslTemplateKey) {
  return DSL_TEMPLATES.find((template) => template.key === key) ?? DSL_TEMPLATES[0];
}
