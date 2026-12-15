# Rules, organization access, and recorded requests

The customer interface uses **Rules** for individual enforcement definitions.
Internal constraint types, DSL keywords, routes, and registry identifiers remain
compatible. Advanced rule collections group definitions; ordinary rule screens
show readable summaries, and source/identifiers are available in technical details.

## Access: permissions at a scope

There are no job-title roles. A person is either an **Admin** (full access; several people
can be admins, and the last active admin can't be removed) or holds individual permissions,
each granted at one scope:

| Scope | Meaning |
| --- | --- |
| Company | The whole organization |
| Team | One team and every team under it |
| Own | Only agents and rules the person created |

| Area | Permissions (allowed scopes) |
| --- | --- |
| Rules | View (C, T) · Create · Edit (incl. on/off) · Delete · Apply (C, T, O) |
| Agents | View · Manage (C, T, O) · Create (C, T) |
| Visibility | Activity · Sessions & cost · Plugins & dependencies (C, T) |
| Subscriptions | View · Manage · Apply subscription rules (C, T) |
| People | Manage people · Manage teams (C) |

Every rule lives somewhere: company-wide, a team, or one person's own agents. That decides
who may edit or delete it (the permission must reach the rule's level) and where it can be
applied (team rules only inside their team; personal rules only to their creator's agents).
Team rules are visible to people who can view rules in or above that team; personal rules
only to their creator and company-wide rule managers. A company rule applied to a team can
only be removed by someone with company-wide authority.

Organization → People & access edits a person's access with an Admin switch and one scope
choice per permission. People with **Manage people** can invite and change access but never
grant more than they hold themselves, and only admins can make or remove admins. Revoking
access never escalates, so people managers may remove any non-admin permission. The API
re-reads grants on every request, so changes apply immediately.

`POST /v1/evaluate` accepts an optional `prompt` string (up to 32,000 characters)
in addition to the existing agent name, tool name, and tool arguments. Prompts
provided by integrations and nested tool arguments are retained in activity
records for allowed, blocked, and review-required evaluations. Integrations that
do not send a prompt display an explicit “No prompt was supplied” explanation.
Existing SDK tool-call payloads continue to work without a prompt.

Blocked and review-required evaluation responses include `support_message` and
`support_email`. IT configures the address in Organization → People & access.
The activity UI offers **Contact IT**, which drafts an email containing the tool,
agent, outcome, and reference. It does not send email or attach prompt/argument
contents. A **Copy reference for IT** action works without a configured address.
Review-required records are historical decisions; this change does not add an
approval queue or an approval/resume execution mechanism.

## Assistant

The Assistant uses a wide conversation with optional history, contextual setup
links, and inline rule review cards. Agent creation lives on its dedicated page.
AEGIS provides the Assistant's and evaluator's models; customers never enter provider keys. Owners and IT administrators can access the Assistant.

General answers receive a live, read-only snapshot of up to 50 agents, rules, and
teams plus 12 recent messages. Only names, status, versions, and team references
are supplied; provider keys, agent metadata, and raw rule source are excluded.
Built-in controls are grouped in summaries. Snapshot definitions do not establish
which agents or teams are protected: assignment is required separately.

Activity questions summarize recent recorded outcomes. A specific activity
reference retrieves its tenant-scoped record and explains the outcome, tool,
agent, and matched rule names, with a link to the recorded request and Contact IT
guidance. Exact references are not limited to the recent summary window.

The Assistant drafts rules for explicit review, investigates recorded activity,
and guides setup. It does not execute customer tools, alter member access, or
approve/resume blocked requests. Enable and Disable controls on the Rules page
use the existing server-authorized activation endpoint; only owners and IT can
change activation.

## Local demonstration

Run the existing local deployment, then seed fictional personas:

```sh
./aegis-local
.venv/bin/python -m scripts.seed_ux_demo
```

The seed creates a separate local organization with Finance and Research teams,
seven fictional identities, two agents, three assigned rules, and real evaluation
records for allow/block/review outcomes. It uses the local pattern classifier and
never executes the demo tools. Credentials are saved with owner-only permissions
in `.local/ux-demo/access.json`; generated data is ignored by Git. The seed remediates
legacy imported rules and activates the registry only inside its own demo tenant.

Validation includes the Python suite on a disposable migrated PostgreSQL database,
dashboard lint and a production build, and browser checks of role-specific
navigation, rule creation controls, team isolation, recorded prompts, and Contact IT.
The walkthrough records actual browser sessions for each identity, including a
publishing grant and revocation by the owner and rule creation by a delegated author.
