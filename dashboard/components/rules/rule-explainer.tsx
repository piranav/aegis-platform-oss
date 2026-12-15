"use client";

import { Badge } from "@/components/ui/badge";
import type { CatalogOutcome, CatalogRule, RuleCatalogGroup, RuleExample, RuleExampleOutcome } from "@/types/domain";

const EXAMPLE_STYLE: Record<RuleExampleOutcome, { label: string; variant: "destructive" | "warning" | "success" }> = {
  blocked: { label: "Blocked", variant: "destructive" },
  needs_review: { label: "Needs review", variant: "warning" },
  allowed: { label: "Allowed", variant: "success" }
};

const OUTCOME_STYLE: Record<CatalogOutcome, { label: string; variant: "destructive" | "warning" | "secondary" }> = {
  block: { label: "Blocks", variant: "destructive" },
  review: { label: "Needs review", variant: "warning" },
  block_or_review: { label: "Blocks or reviews", variant: "destructive" },
  record: { label: "Recorded", variant: "secondary" }
};

export function OutcomeBadge({ outcome }: { outcome: CatalogOutcome }) {
  const style = OUTCOME_STYLE[outcome];
  return <Badge variant={style.variant} className="shrink-0">{style.label}</Badge>;
}

export function RuleExamples({ examples }: { examples: RuleExample[] }) {
  if (!examples.length) return null;
  return <ul className="space-y-2">
    {examples.map((example, index) => {
      const style = EXAMPLE_STYLE[example.outcome];
      return <li key={index} className="flex items-start gap-3 text-sm">
        <Badge variant={style.variant} className="mt-0.5 w-28 shrink-0 justify-center">{style.label}</Badge>
        <span className="min-w-0 break-words">{example.scenario}</span>
      </li>;
    })}
  </ul>;
}

/** Inline `code` spans in catalog text, rendered without a markdown dependency. */
function Prose({ text }: { text: string }) {
  return <>{text.split(/(`[^`]+`)/g).map((part, i) => part.startsWith("`") ? <code key={i} className="rounded bg-secondary px-1 py-0.5 text-xs">{part.slice(1, -1)}</code> : part)}</>;
}

export function MandatoryRuleGroups({ groups, rules }: { groups: RuleCatalogGroup[]; rules: CatalogRule[] }) {
  return <div className="space-y-8">
    {groups.map(group => {
      const members = rules.filter(rule => rule.group === group.key);
      if (!members.length) return null;
      return <section key={group.key} aria-labelledby={`group-${group.key}`}>
        <h3 id={`group-${group.key}`} className="font-semibold">{group.title}</h3>
        <p className="mt-1 text-sm text-muted-foreground">{group.description}</p>
        <div className="mt-3 divide-y rounded-lg border bg-card">
          {members.map(rule => <details key={rule.key} className="group p-4">
            <summary className="flex cursor-pointer list-none items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="font-medium">{rule.title}</p>
                <p className="mt-1 text-sm text-muted-foreground">{rule.summary}</p>
              </div>
              <OutcomeBadge outcome={rule.outcome} />
            </summary>
            <div className="mt-4 space-y-4 text-sm">
              <div><p className="font-medium">How it works</p><p className="mt-1 leading-6 text-muted-foreground"><Prose text={rule.details} /></p></div>
              <div><p className="font-medium">Why it exists</p><p className="mt-1 leading-6 text-muted-foreground">{rule.why}</p></div>
              <div><p className="mb-2 font-medium">Examples</p><RuleExamples examples={rule.examples} /></div>
            </div>
          </details>)}
        </div>
      </section>;
    })}
  </div>;
}
