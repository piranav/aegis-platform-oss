import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { SESSION_COOKIE } from "@/lib/session";
import type { DashboardUser } from "@/types/domain";

const RAW_API_URL = process.env.AEGIS_API_URL ?? process.env.NEXT_PUBLIC_AEGIS_API_URL ?? "http://127.0.0.1:8080";
const API_URL = RAW_API_URL.replace(/\/$/, "");

export async function requireDashboardUser(options: { requireOnboarding?: boolean } = {}) {
  const cookieStore = await cookies();
  const token = cookieStore.get(SESSION_COOKIE)?.value;
  if (!token) redirect("/login");

  let response: Response;
  try {
    response = await fetch(`${API_URL}/v1/auth/me`, {
      headers: { authorization: `Bearer ${token}`, accept: "application/json" },
      cache: "no-store"
    });
  } catch {
    redirect("/login?error=api_unavailable");
  }
  if (!response.ok) redirect("/login");
  const user = mapDashboardUser(await response.json());
  if (options.requireOnboarding !== false && !user.onboardingComplete && ["owner", "it_admin", "admin"].includes(user.role)) {
    redirect("/onboarding");
  }
  return user;
}

function mapDashboardUser(user: {
  id: string;
  email: string;
  role: string;
  organization_id: string;
  organization_name: string;
  organization_slug: string;
  email_verified: boolean;
  onboarding_complete: boolean;
}): DashboardUser {
  return {
    id: user.id,
    email: user.email,
    role: user.role,
    organizationId: user.organization_id,
    organizationName: user.organization_name,
    organizationSlug: user.organization_slug,
    emailVerified: user.email_verified,
    onboardingComplete: user.onboarding_complete
  };
}
