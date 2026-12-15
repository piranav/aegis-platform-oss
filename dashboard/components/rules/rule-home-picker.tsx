"use client";
import { useQuery } from "@tanstack/react-query";
import { Select } from "@/components/ui/select";
import { governanceApi } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";

export type RuleHome = { scope: "company" | "team" | "own"; unitId: string | null };
type Choice = RuleHome & { key: string; label: string };

/** The places this person may create a rule, widest first: the whole organization (admins),
 * each team they write rules for, then their own agents. */
export function useRuleHomes(): Choice[] {
  const { data: access } = usePermissions();
  const scopes = access?.is_admin ? ["company", "team", "own"] : access?.scopes?.["rules.create"] ?? [];
  const { data: teams = [] } = useQuery({ queryKey: ["governance", "units", "rule.create"], queryFn: () => governanceApi.units("rule.create"), enabled: scopes.includes("team") });
  return [
    ...(scopes.includes("company") ? [{ key: "company", scope: "company" as const, unitId: null, label: "Whole organization" }] : []),
    ...(scopes.includes("team") ? teams.filter(t => t.parent_id).map(t => ({ key: t.id, scope: "team" as const, unitId: t.id, label: `${t.name} team` })) : []),
    ...(scopes.length ? [{ key: "own", scope: "own" as const, unitId: null, label: "Only my agents" }] : [])
  ];
}

export function RuleHomePicker({ id, choices, value, onChange }: { id: string; choices: Choice[]; value: string; onChange: (key: string) => void }) {
  return <div className="flex flex-wrap items-center gap-2 text-sm">
    <label htmlFor={id} className="text-muted-foreground">Applies to</label>
    <Select id={id} className="h-8 w-auto" value={value} onChange={e => onChange(e.target.value)}>{choices.map(c => <option key={c.key} value={c.key}>{c.label}</option>)}</Select>
  </div>;
}
