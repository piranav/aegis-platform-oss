# Managing Claude Code and Codex

A subscription connects one person's coding assistant to their organization. A registered agent represents an application. Both inherit rules through the [organization kernel](KERNEL_GOVERNANCE.md) and appear in the audit trail.

## Connect an assistant

1. Set `AEGIS_PUBLIC_API_URL` to the HTTPS gateway users can reach and `AEGIS_DASHBOARD_URL` to the dashboard. Check `AEGIS_PLUGIN_MARKETPLACE` before sending invites. Configure email or share each invitation through a private channel.
2. In **Subscriptions**, select Claude Code or Codex, the person and team, then create the invitation. Each code is single-use and expires after 48 hours.
3. Follow the [plugin instructions](https://github.com/piranav/aegis-sdk/tree/main/plugins/aegis). In Codex trust the hooks in `/hooks`. Start a fresh session, connect and run `aegis status`. Verify the organization and server.
4. Check the subscription status and effective rules in the dashboard. Try a harmless tool call and inspect its audit entry. Test a denial with synthetic input before relying on enforcement.

## Operating limits

The plugin sends prompts and tool data for evaluation. Review the plugin's inventory and telemetry disclosures with users. The organization outage setting defaults to allowing calls with a warning. Select blocking behavior for workloads that must stop when the gateway is unavailable. Host permissions and managed plugin installation remain necessary. A post-tool check cannot undo the action.

Session events and evaluations update liveness. Silence can mean inactivity or a disabled plugin. Schedule `python -m aegis.jobs.subscription_monitor` or configure `AEGIS_SUBSCRIPTION_MONITOR_INTERVAL_SECONDS`. The default inactivity threshold is 72 hours. Adjust `AEGIS_SUBSCRIPTION_INACTIVITY_HOURS`, `AEGIS_SUBSCRIPTION_MAX_REMINDERS` and `AEGIS_SUBSCRIPTION_REMINDER_INTERVAL_HOURS` for your organization.

Use `aegis disconnect` to disconnect locally. Administrators can suspend or revoke access from the dashboard. For an exposed code or key, revoke the affected subscription and issue fresh credentials.
