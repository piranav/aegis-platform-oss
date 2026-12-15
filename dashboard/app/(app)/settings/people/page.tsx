"use client";
import { useQuery } from "@tanstack/react-query";
import { PeoplePanel } from "@/components/administration/people-panel";
import { SaveStatus, SettingsPage } from "@/components/settings/settings-page";
import { aegisApi } from "@/lib/api-client";
import { governanceApi } from "@/lib/governance-api";
import { usePermissions } from "@/lib/permissions";
import { useSave, useUnits } from "@/lib/use-organization";

export default function PeopleSettings() {
  const { data: access } = usePermissions();
  const allowed = Boolean(access?.can_manage_people);
  const { data: me } = useQuery({ queryKey: ["me"], queryFn: aegisApi.me });
  const { units, label } = useUnits(undefined, allowed);
  const { data: members = [], error: membersError } = useQuery({ queryKey: ["governance", "members"], queryFn: governanceApi.members, enabled: allowed });
  const { save, busy, message, error } = useSave();
  return <SettingsPage slug="people">
    <SaveStatus message={message} error={error || membersError} />
    <PeoplePanel units={units} label={label} members={members} meId={me?.id} canGrantAdmin={Boolean(access?.is_admin)} busy={busy} save={save} />
  </SettingsPage>;
}
