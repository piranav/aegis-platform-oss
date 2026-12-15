"use client";
import { DirectoryPanel } from "@/components/administration/directory-panel";
import { SettingsPage } from "@/components/settings/settings-page";
import { usePermissions } from "@/lib/permissions";
import { useUnits } from "@/lib/use-organization";

export default function DirectorySettings() {
  const { data: access } = usePermissions();
  const { units, label } = useUnits(undefined, Boolean(access?.can_manage_people));
  return <SettingsPage slug="directory">
    <DirectoryPanel units={units} canGrantAdmin={Boolean(access?.is_admin)} label={label} />
  </SettingsPage>;
}
