"use client";
import { SETTINGS_SECTIONS, useSettingsSections } from "@/lib/settings-sections";

/** A section's heading, or a plain refusal when this person's access doesn't cover it. */
export function SettingsPage({ slug, children }: { slug: string; children: React.ReactNode }) {
  const { sections } = useSettingsSections();
  const section = SETTINGS_SECTIONS.find(s => s.slug === slug)!;
  if (!sections.some(s => s.slug === slug)) return <ManagedByAdmin />;
  return <div className="space-y-6">
    <div><h2 className="text-xl font-semibold">{section.label}</h2><p className="mt-1 text-sm text-muted-foreground">{section.description}</p></div>
    {children}
  </div>;
}

export function ManagedByAdmin() {
  return <div className="rounded-lg border p-6"><h1 className="text-xl font-semibold">Managed by your admin</h1><p className="mt-2 text-muted-foreground">Your access doesn&apos;t include this. Contact IT if you need a change.</p></div>;
}

export function SaveStatus({ message, error }: { message: string; error: unknown }) {
  if (error) return <p role="alert" className="text-sm text-destructive">{error instanceof Error ? error.message : String(error)}</p>;
  if (message) return <p role="status" className="rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm">{message}</p>;
  return null;
}
