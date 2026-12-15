"use client";
import { InviteCodes } from "@/components/settings/invite-codes";
import { SettingsPage } from "@/components/settings/settings-page";

export default function InviteCodeSettings() {
  return <SettingsPage slug="invite-codes"><InviteCodes /></SettingsPage>;
}
