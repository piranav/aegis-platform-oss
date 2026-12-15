import { redirect } from "next/navigation";

import { requireDashboardUser } from "@/lib/server-auth";
import { OnboardingClient } from "./onboarding-client";

export default async function OnboardingPage() {
  const user = await requireDashboardUser({ requireOnboarding: false });
  if (user.onboardingComplete) redirect("/dashboard");
  return <OnboardingClient user={user} />;
}
