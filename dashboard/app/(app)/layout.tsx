import { AppShell } from "@/components/layout/app-shell";
import { requireDashboardUser } from "@/lib/server-auth";

export default async function AuthenticatedLayout({ children }: { children: React.ReactNode }) {
  await requireDashboardUser();
  return <AppShell>{children}</AppShell>;
}
