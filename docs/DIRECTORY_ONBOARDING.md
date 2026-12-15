# Directory onboarding and invitations

Admins (and people with *Manage people*) bring people in from the directory their organization
already uses, decide what access they get, and AEGIS emails each person an invitation. Everything lives in
**Organization → Directory & invites**.

| Source | How people arrive | Typical customers |
| --- | --- | --- |
| Google Workspace | Admin signs in once; Aegis pulls users, groups, org units | Gmail-based companies |
| Microsoft 365 / Entra ID | Global Administrator consents once; Aegis pulls users and groups | Outlook/Exchange companies |
| SCIM 2.0 (`/scim/v2`) | The identity provider pushes changes | Okta, JumpCloud, OneLogin, Rippling, Entra provisioning |
| CSV upload | Admin uploads `email,name,department,title,groups,admin` | Zoho, Fastmail, Proton, self-hosted mail |

Google and Microsoft directories re-sync every `AEGIS_DIRECTORY_SYNC_INTERVAL_SECONDS`
(0 disables; the local launcher uses 900) and on **Sync now**.

## Access rules, invitations, and deprovisioning

Each connection has access rules matched in order on group, org-unit path (prefix),
department, job title, or email domain. The first match decides the person's access (Admin,
or a set of permissions at Company / Team / Own scope; see [access](UI_UX_ROLES.md)); people
no rule matches get the default access (initially *View rules, company-wide*) or aren't
invited. A CSV row's `admin` column (yes/no) wins over rules. Rules are checked when saved and
again when inviting: nobody can map or invite people to more access than they hold.

- **Invite people automatically** emails new, active, mapped people as they appear. People
  with a pending invitation aren't emailed again. Without it, select people and invite them.
- **Suspend people who leave** suspends the Aegis membership of anyone suspended or removed
  in the directory and revokes their pending invitations. Admins are never suspended
  automatically. People IT suspended stay suspended after re-sync.

Invitations expire after `AEGIS_INVITATION_TTL_HOURS` (default 168). Only a token hash is
stored, so **Resend** issues a new link and the previous one stops working. **Revoke** stops
a link immediately. If delivery fails, the invitation still exists and the admin sees the
error and a link to share.

## Email delivery

`AEGIS_EMAIL_PROVIDER=auto` uses Resend when `RESEND_API_KEY` is set, then SMTP
(`AEGIS_SMTP_*`), then the API log if `AEGIS_ALLOW_CONSOLE_EMAIL=true`. Set
`AEGIS_EMAIL_FROM` to an address on a domain verified in Resend, and `AEGIS_DASHBOARD_URL`
to the public dashboard origin (invitation links point there).

## Provider setup

**Google Workspace.** In Google Cloud: enable the Admin SDK API, configure the OAuth consent
screen (Internal for your own Workspace; External apps using these scopes need Google
verification), and create a *Web application* OAuth client with redirect URI
`{AEGIS_DASHBOARD_URL}/directory/callback/google`. Set `AEGIS_GOOGLE_CLIENT_ID` and
`AEGIS_GOOGLE_CLIENT_SECRET`. Scopes requested: `admin.directory.user.readonly` and
`admin.directory.group.readonly`. The connecting account must be a Workspace admin with Users
and Groups read privileges; personal Gmail accounts are rejected. Aegis stores the refresh
token encrypted with `AEGIS_SECRET_ENCRYPTION_KEY`.

**Microsoft 365.** In Entra ID, register a multi-tenant app with redirect URI
`{AEGIS_DASHBOARD_URL}/directory/callback/microsoft`, add *application* permissions
`User.Read.All` and `GroupMember.Read.All`, and create a client secret. Set
`AEGIS_MICROSOFT_CLIENT_ID` and `AEGIS_MICROSOFT_CLIENT_SECRET`. Each customer's Global
Administrator consents once; Aegis stores only their tenant id. Guests are not synced.

**SCIM.** **Connect** under SCIM shows the base URL (`{AEGIS_PUBLIC_API_URL}/scim/v2`) and a
bearer token once; paste both into the identity provider. Users, groups, filters on
`userName`/`externalId`/`displayName`, PATCH (Okta and Entra styles), and DELETE are supported.
**New token** rotates it.

The OAuth `state` is signed, single use, expires in 15 minutes, and is bound to the admin
who started the connection; the dashboard callback completes it with that admin's session.
