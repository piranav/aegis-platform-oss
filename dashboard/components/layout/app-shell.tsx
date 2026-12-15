"use client";

import {
  Activity,
  Bot,
  MessageSquare,
  ChevronLeft,
  ChevronRight,
  Boxes,
  GitBranch,
  LayoutDashboard,
  Moon,
  Settings,
  ShieldCheck,
  TerminalSquare,
  LogOut,
  Sun
} from "lucide-react";
import { useTheme } from "next-themes";
import Link from "next/link";
import { usePathname } from "next/navigation";
import * as React from "react";
import { useQuery } from "@tanstack/react-query";

import { LogoMark } from "@/components/brand/logo-mark";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { governanceRequest } from "@/lib/governance-api";
import { Separator } from "@/components/ui/separator";
import { aegisApi } from "@/lib/api-client";
import { roleLabel, usePermissions } from "@/lib/permissions";
import { useSettingsSections } from "@/lib/settings-sections";
import { cn } from "@/lib/utils";
import { useDashboardStore } from "@/store/dashboard-store";

type NavSection = {
  label: string;
  items: {
    href: string;
    label: string;
    icon: React.ComponentType<{ className?: string }>;
  }[];
};

const navSections: NavSection[] = [
  {
    label: "Workspace",
    items: [
      { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
      { href: "/agent", label: "Assistant", icon: MessageSquare },
      { href: "/agents", label: "Agents", icon: Bot },
      { href: "/sessions", label: "Sessions", icon: GitBranch },
      { href: "/dependencies", label: "Dependencies", icon: Boxes },
      { href: "/subscriptions", label: "Subscriptions", icon: TerminalSquare }
    ]
  },
  {
    label: "Protection",
    items: [
      { href: "/rules", label: "Rules", icon: ShieldCheck },
      { href: "/audit", label: "Activity", icon: Activity }
    ]
  }
];

// Settings is the admin console: shown only to people who can open at least one section.
const settingsItem = { href: "/settings", label: "Settings", icon: Settings };
const flatNav = [...navSections.flatMap((section) => section.items), settingsItem];

function isActive(pathname: string, href: string) {
  if (href === "/dashboard") return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { data: access } = usePermissions();
  const { sections: settingsSections } = useSettingsSections();
  // Activity and Sessions are open to everyone: people always see their own agents, coding
  // assistants, and the actions their rules decided, plus whatever their team access covers.
  const gates: Record<string, boolean | undefined> = {
    "/agents": access?.can_read_agents,
    "/dependencies": access?.can_read_inventory,
    "/subscriptions": access?.can_view_subscriptions,
    "/rules": access?.can_view_rules || access?.can_create_rules,
    "/settings": settingsSections.length > 0,
    "/agent": access?.can_use_assistant
  };
  const visibleItem = (item: { href: string }) => item.href in gates ? Boolean(gates[item.href]) : true;
  const { theme, setTheme } = useTheme();
  const { sidebarCollapsed, toggleSidebar } = useDashboardStore();
  const { data: organizations = [] } = useQuery({ queryKey: ["organizations"], queryFn: () => governanceRequest<{ id: string; name: string }[]>("auth/organizations") });
  const [switchError, setSwitchError] = React.useState("");
  const { data: user } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });

  return (
    <div className="relative min-h-screen bg-background">
      {/* Ambient HUD backdrop */}
      <div aria-hidden className="pointer-events-none fixed inset-0 -z-10 hud-dots opacity-[0.35]" />
      <div
        aria-hidden
        className="pointer-events-none fixed inset-0 -z-10 bg-[radial-gradient(circle_at_top,_hsl(var(--primary)/0.08),_transparent_60%)]"
      />

      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-30 hidden border-r border-border/70 bg-card/80 backdrop-blur-md md:flex md:flex-col",
          sidebarCollapsed ? "w-20" : "w-64"
        )}
      >
        {/* Brand row */}
        <div className={cn("flex h-[65px] items-center border-b border-border/70 px-4", sidebarCollapsed && "justify-center px-0")}>
          {sidebarCollapsed ? <LogoMark variant="symbol" size={36} /> : <LogoMark variant="wordmark" size={34} />}
        </div>

        {/* Sections */}
        <nav className="flex-1 overflow-y-auto px-3 py-4">
          {navSections.filter(section => section.items.some(visibleItem)).map((section) => (
            <div key={section.label} className="mb-5 last:mb-0">
              {!sidebarCollapsed ? (
                <div className="mb-2 px-2 hud-label">{section.label}</div>
              ) : (
                <div className="mb-2 h-px bg-border/60" />
              )}
              <ul className="space-y-0.5">
                {section.items.filter(visibleItem).map((item) => {
                  const active = isActive(pathname, item.href);
                  const Icon = item.icon;
                  return (
                    <li key={item.href}>
                      <Link
                        href={item.href}
                        title={item.label}
                        className={cn(
                          "group relative flex h-9 items-center gap-3 rounded-sm px-2 text-sm text-muted-foreground transition-colors",
                          "hover:bg-secondary/70 hover:text-foreground",
                          active && "bg-secondary text-foreground",
                          sidebarCollapsed && "justify-center px-0"
                        )}
                      >
                        {/* Active indicator: copper bar on the left */}
                        <span
                          aria-hidden
                          className={cn(
                            "absolute left-0 top-1/2 h-5 w-[2px] -translate-y-1/2 rounded-r bg-primary opacity-0 transition-opacity",
                            active && "opacity-100"
                          )}
                        />
                        <Icon className={cn("h-4 w-4 shrink-0", active && "text-primary")} />
                        {!sidebarCollapsed ? <span className="truncate">{item.label}</span> : null}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>

        {/* Footer: settings and collapse */}
        <div className="space-y-1 border-t border-border/70 p-3">
          {visibleItem(settingsItem) ? (
            <Link
              href={settingsItem.href}
              title={settingsItem.label}
              className={cn(
                "flex h-9 items-center gap-3 rounded-sm px-2 text-sm text-muted-foreground transition-colors hover:bg-secondary/70 hover:text-foreground",
                isActive(pathname, settingsItem.href) && "bg-secondary text-foreground",
                sidebarCollapsed && "justify-center px-0"
              )}
            >
              <Settings className={cn("h-4 w-4 shrink-0", isActive(pathname, settingsItem.href) && "text-primary")} />
              {!sidebarCollapsed ? <span>Settings</span> : null}
            </Link>
          ) : null}
          <Button
            variant="ghost"
            size="sm"
            className="w-full justify-center font-mono text-[0.65rem] uppercase tracking-[0.18em]"
            onClick={toggleSidebar}
            aria-label="Toggle sidebar"
          >
            {sidebarCollapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
            {!sidebarCollapsed ? <span>Collapse</span> : null}
          </Button>
        </div>
      </aside>

      <div className={cn("min-h-screen transition-[padding]", sidebarCollapsed ? "md:pl-20" : "md:pl-64")}>
        <header className="sticky top-0 z-20 border-b border-border/70 bg-background/80 backdrop-blur-md">
          <div className="flex h-16 items-center gap-3 px-4 md:px-6">
            <Link href="/dashboard" className="flex items-center md:hidden" aria-label="Aegis home">
              <LogoMark variant="wordmark" size={22} href={null} />
            </Link>

            <p className="hidden text-sm font-medium text-muted-foreground md:block">{flatNav.find(item => isActive(pathname, item.href))?.label ?? "Workspace"}</p>

            <div className="ml-auto flex items-center gap-2">
              <div className="hidden text-right text-xs text-muted-foreground lg:block"><p>{user?.email}</p><p className="mt-1 text-primary">{user ? roleLabel(user.role) : "Loading…"}</p></div>
              {organizations.length > 1 && <Select aria-label="Organization" value={user?.organizationId ?? ""} onChange={async e => { try { await governanceRequest("auth/organization", "POST", { organization_id: e.target.value }); window.location.assign("/agents"); } catch (err) { setSwitchError(err instanceof Error ? err.message : "Unable to switch organizations"); } }}>{organizations.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}</Select>}
              {switchError && <span role="alert" className="text-destructive">{switchError}</span>}
              <div className="hidden h-9 max-w-52 items-center rounded-sm border border-border/70 bg-secondary/40 px-3 font-mono text-xs uppercase tracking-wider text-muted-foreground md:flex">
                <span className="truncate">{user?.organizationName ?? "Organization"}</span>
              </div>
              <Button
                variant="outline"
                size="icon"
                aria-label="Toggle theme"
                className="relative h-9 w-9 rounded-sm border-border/70"
                onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
              >
                <Sun className="h-4 w-4 rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0" />
                <Moon className="absolute h-4 w-4 rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100" />
              </Button>
              <Button
                variant="outline"
                size="icon"
                aria-label="Logout"
                className="h-9 w-9 rounded-sm border-border/70"
                onClick={async () => {
                  await aegisApi.logout();
                  window.location.href = "/login";
                }}
              >
                <LogOut className="h-4 w-4" />
              </Button>
            </div>
          </div>
          <Separator className="md:hidden" />
          <nav className="flex gap-1 overflow-x-auto px-3 py-2 md:hidden">
            {flatNav.filter(visibleItem).map((item) => {
              const active = isActive(pathname, item.href);
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={cn(
                    "flex h-9 shrink-0 items-center gap-2 rounded-sm px-3 text-xs font-medium uppercase tracking-wider text-muted-foreground",
                    active && "bg-secondary text-foreground"
                  )}
                >
                  <Icon className={cn("h-4 w-4", active && "text-primary")} />
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </header>

        <main className="mx-auto w-full max-w-7xl px-4 py-6 md:px-6">{children}</main>
      </div>
    </div>
  );
}
