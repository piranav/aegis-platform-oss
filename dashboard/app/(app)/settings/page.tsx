"use client";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { useSettingsSections } from "@/lib/settings-sections";

export default function SettingsIndex() {
  const router = useRouter();
  const { sections } = useSettingsSections();
  const first = sections[0]?.slug;
  useEffect(() => { if (first) router.replace(`/settings/${first}`); }, [first, router]);
  return null;
}
