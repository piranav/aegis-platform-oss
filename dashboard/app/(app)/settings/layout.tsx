"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ManagedByAdmin } from "@/components/settings/settings-page";
import { useSettingsSections } from "@/lib/settings-sections";
import { cn } from "@/lib/utils";

export default function SettingsLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { sections, isLoading } = useSettingsSections();
  if (isLoading) return <p>Loading settings…</p>;
  if (!sections.length) return <ManagedByAdmin />;
  const groups = [...new Set(sections.map(s => s.group))];
  return <div className="flex flex-col gap-6 md:flex-row md:gap-8">
    <nav aria-label="Settings" className="md:w-56 md:shrink-0">
      <h1 className="mb-4 text-2xl font-semibold">Settings</h1>
      <div className="-mx-4 flex gap-1 overflow-x-auto px-4 md:mx-0 md:block md:space-y-5 md:overflow-visible md:px-0">
        {groups.map(group => <div key={group} className="contents md:block">
          <p className="hidden px-2 pb-1.5 hud-label md:block">{group}</p>
          <ul className="contents md:block md:space-y-0.5">
            {sections.filter(s => s.group === group).map(s => {
              const href = `/settings/${s.slug}`; const active = pathname === href; const Icon = s.icon;
              return <li key={s.slug} className="shrink-0"><Link href={href} aria-current={active ? "page" : undefined} className={cn("flex h-9 items-center gap-2.5 whitespace-nowrap rounded-sm px-2.5 text-sm text-muted-foreground transition-colors hover:bg-secondary/70 hover:text-foreground", active && "bg-secondary text-foreground")}><Icon className={cn("h-4 w-4 shrink-0", active && "text-primary")} />{s.label}</Link></li>;
            })}
          </ul>
        </div>)}
      </div>
    </nav>
    <div className="min-w-0 flex-1">{children}</div>
  </div>;
}
