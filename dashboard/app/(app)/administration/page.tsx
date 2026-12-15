import { redirect } from "next/navigation";

// Organization administration moved into Settings; rule assignments moved to Rules.
const MOVED: Record<string, string> = { directory: "/settings/directory", people: "/settings/people", teams: "/settings/teams", rules: "/rules", history: "/settings/history" };

export default async function AdministrationPage({ searchParams }: { searchParams: Promise<{ tab?: string }> }) {
  const { tab } = await searchParams;
  redirect(MOVED[tab ?? ""] ?? "/settings");
}
