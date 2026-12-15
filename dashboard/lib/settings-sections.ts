"use client";
import { useQuery } from "@tanstack/react-query";
import { Building2, FolderTree, History, KeyRound, TerminalSquare, Ticket, Users, type LucideIcon } from "lucide-react";
import { governanceRequest } from "@/lib/governance-api";
import { usePermissions, type OrganizationPermissions } from "@/lib/permissions";

export type SettingsSection = {
  slug: string;
  group: string;
  label: string;
  description: string;
  icon: LucideIcon;
  allowed: (access: OrganizationPermissions, platformAdmin: boolean) => boolean;
};

/** Settings is the admin console. Each section shows only to people whose access covers it;
 * the API enforces the same permissions. */
export const SETTINGS_SECTIONS: SettingsSection[] = [
  { slug: "general", group: "Organization", label: "General", description: "Your organization and who people contact when something is blocked.", icon: Building2, allowed: a => a.is_admin },
  { slug: "people", group: "Organization", label: "People", description: "Invite people and choose exactly what they can do.", icon: Users, allowed: a => a.can_manage_people },
  { slug: "teams", group: "Organization", label: "Teams", description: "Teams decide which rules agents inherit and who manages them.", icon: FolderTree, allowed: a => a.can_manage_teams },
  { slug: "directory", group: "Organization", label: "Directory & SSO", description: "Bring people in from Google, Microsoft, SCIM, or a CSV, and track invitations.", icon: KeyRound, allowed: a => a.can_manage_people },
  { slug: "coding-assistants", group: "Protection", label: "Coding assistants", description: "How Claude Code and Codex behave when AEGIS can't be reached.", icon: TerminalSquare, allowed: a => a.can_manage_subscriptions },
  { slug: "history", group: "Security", label: "Audit log", description: "Every change to access, teams, rules, and settings.", icon: History, allowed: a => a.is_admin },
  { slug: "invite-codes", group: "AEGIS staff", label: "Invite codes", description: "Signup codes for new organizations.", icon: Ticket, allowed: (_, platformAdmin) => platformAdmin }
];

export function useSettingsSections() {
  const { data: access, isLoading } = usePermissions();
  const platform = useQuery({ queryKey: ["platform-me"], queryFn: () => governanceRequest<{ is_platform_admin: boolean }>("platform/me") });
  const sections = access ? SETTINGS_SECTIONS.filter(s => s.allowed(access, Boolean(platform.data?.is_platform_admin))) : [];
  return { sections, isLoading: isLoading || platform.isLoading };
}
