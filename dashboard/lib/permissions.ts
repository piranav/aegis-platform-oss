"use client";
import { useQuery } from "@tanstack/react-query";
import { governanceRequest } from "@/lib/governance-api";

export type Scope = "company" | "team" | "own";
export type GrantSpec = { permission: string; scope: Scope; unit_id: string | null };
export type PermissionInfo = { key: string; group: string; label: string; description: string; scopes: Scope[] };

export type OrganizationPermissions = {
  is_admin: boolean;
  grants: GrantSpec[];
  scopes: Record<string, Scope[]>;
  can_administer: boolean;
  can_manage_people: boolean;
  can_manage_teams: boolean;
  can_view_rules: boolean;
  can_create_rules: boolean;
  can_publish_rules: boolean;
  can_assign_rules: boolean;
  can_read_activity: boolean;
  can_read_sessions: boolean;
  can_read_inventory: boolean;
  can_create_agents: boolean;
  can_read_agents: boolean;
  can_view_subscriptions: boolean;
  can_manage_subscriptions: boolean;
  can_use_assistant: boolean;
};

export function usePermissions() {
  return useQuery({ queryKey: ["organization-permissions"], queryFn: () => governanceRequest<OrganizationPermissions>("organization/permissions") });
}

export function usePermissionCatalog() {
  return useQuery({ queryKey: ["permission-catalog"], queryFn: () => governanceRequest<PermissionInfo[]>("permissions"), staleTime: Infinity });
}

/** The coarse label shown next to a person's name. Detailed access lives in their grants. */
export function roleLabel(role: string) {
  return ["owner", "it_admin", "admin"].includes(role) ? "Admin" : "Member";
}

export const SCOPE_LABELS: Record<Scope, string> = { company: "Company-wide", team: "Team", own: "Own items" };
