"use client";

import { create } from "zustand";

import type { Agent, AuditEvent, Decision, OrgSettings, Rule } from "@/types/domain";

export interface AuditFilters {
  decision: Decision | "all";
  agentId: string;
  actionType: string;
  violatedShape: string;
  timeRange: "1h" | "24h" | "7d" | "30d";
}

interface DashboardState {
  sidebarCollapsed: boolean;
  agents: Agent[];
  rules: Rule[];
  auditEvents: AuditEvent[];
  settings: OrgSettings;
  auditFilters: AuditFilters;
  toggleSidebar: () => void;
  addAgent: (agent: Agent) => void;
  addRule: (rule: Rule) => void;
  updateSettings: (settings: OrgSettings) => void;
  setAuditFilters: (filters: Partial<AuditFilters>) => void;
  addApiKey: (key: OrgSettings["apiKeys"][number]) => void;
  revokeApiKey: (id: string) => void;
}

export const useDashboardStore = create<DashboardState>((set) => ({
  sidebarCollapsed: false,
  agents: [],
  rules: [],
  auditEvents: [],
  settings: {
    orgName: "",
    slug: "",
    classifierProvider: "openai",
    defaultEnvironment: "test",
    auditRetentionDays: 30,
    apiKeys: []
  },
  auditFilters: {
    decision: "all",
    agentId: "all",
    actionType: "all",
    violatedShape: "all",
    timeRange: "24h"
  },
  toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
  addAgent: (agent) => set((state) => ({ agents: [agent, ...state.agents] })),
  addRule: (rule) => set((state) => ({ rules: [rule, ...state.rules] })),
  updateSettings: (settings) => set({ settings }),
  setAuditFilters: (filters) =>
    set((state) => ({
      auditFilters: { ...state.auditFilters, ...filters }
    })),
  addApiKey: (key) =>
    set((state) => ({
      settings: { ...state.settings, apiKeys: [key, ...state.settings.apiKeys] }
    })),
  revokeApiKey: (id) =>
    set((state) => ({
      settings: {
        ...state.settings,
        apiKeys: state.settings.apiKeys.filter((key) => key.id !== id)
      }
    }))
}));
