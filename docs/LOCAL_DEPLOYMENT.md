# One-command local deployment

From the repository root:

```sh
./aegis-local --verify
```

The first launch builds Fuseki from the checksum-pinned Apache distribution and needs internet access. Back up existing Fuseki volumes before upgrading from 5.x. See [storage upgrade notes](PRODUCTION_DEPLOYMENT.md).

This starts a dedicated Docker Compose project for PostgreSQL, Fuseki, Valkey, and
NATS, backs up PostgreSQL, applies migrations, builds the dashboard, and starts the
API and dashboard as background processes. It then exercises the live system and
runs the complete Python test suite, Python lint, and dashboard lint. Use
`./aegis-local` for startup without the full verification suite.

Requirements: Python 3.11+, Node.js 22+, npm, and a running Docker Desktop (or Docker
Engine with Compose). Missing Python and dashboard dependencies are installed into
`.venv` and `dashboard/node_modules`. The launcher works on macOS and Linux. Run it
from your normal user account. It never stops unrelated processes occupying a port.

Open **http://localhost:3000**. The local owner account's email and generated password
are in `.local/deploy/access.json`. Run `./aegis-local --no-seed` to start without that
account and sign up the first owner at `/signup` instead (sticky; `--seed` restores it). This file and the generated stack secrets are
private to your user and ignored by Git. The seeded organization is **Aegis Local**.
The operator supplies model-provider keys for action classification and the Assistant. For a local instance, put them in `.local/deploy/ai.env`
(`OPENAI_API_KEY=`, `ANTHROPIC_API_KEY=`, optionally `GOOGLE_API_KEY=`); without that file
the built-in pattern classifier is used, so governance works with no keys at all.

```sh
./aegis-local status    # Application processes and Docker services
./aegis-local verify    # Verify an already running deployment
./aegis-local down      # Stop applications and dependencies; retain data
./aegis-local           # Start again; preserve accounts, grants, agents, and rules
```

The API is at http://127.0.0.1:8080/docs. Dependencies bind only to loopback:
PostgreSQL 55532, Fuseki 53030, Valkey 56379, NATS 54222, NATS monitoring 58222,
Mailpit SMTP 51025 and inbox 58025.
Docker project `aegis-onecmd` uses separate volumes from the legacy Compose setup.
The API connects as `aegis_app`, without superuser/BYPASSRLS privileges. A separate
migration connection provisions schema and security-definer functions.

Application logs are `.local/deploy/api.log` and `.local/deploy/dashboard.log`.
All email the local API sends (signup codes, invitations, reminders) is captured by Mailpit
at http://localhost:58025 and never leaves the machine. To deliver real email, put
`RESEND_API_KEY=` and `AEGIS_EMAIL_FROM=` in `.local/deploy/email.env`. To connect real
directories, put `AEGIS_GOOGLE_CLIENT_ID=`/`_SECRET=` and `AEGIS_MICROSOFT_CLIENT_ID=`/`_SECRET=`
in `.local/deploy/directory.env` (see [directory onboarding](DIRECTORY_ONBOARDING.md)). Both
files are private to your user; restart with `./aegis-local` after editing them. This profile explicitly
allows HTTP session cookies for loopback development (`AEGIS_LOCAL_HTTP=true`);
regular production deployments retain secure-cookie behavior. Do not expose this
local profile to a network or use its configuration for a hosted production service.

Verification creates tagged teams, a developer, and two agents in Aegis Local,
checks invitation replay, scope isolation, privileged-role rejection, cross-team
grant/revocation, automatic inheritance, evaluation/result binding, historical audit
scope, and membership revocation. It suspends the verification agents and membership
afterward. The tagged audit records remain available for inspection. Each full Python
test run uses a newly created disposable database, dropped afterward; it does not
truncate the running application database. The Fuseki integration test exercises
persistent RDF storage, and live checks exercise shared Valkey counters and NATS-backed
audit delivery. Automated HTTP checks cover dashboard login/session cookies and
protected page responses; browser checks complement them for the rendered UI.

PostgreSQL backups are retained in `.local/deploy/backups` before each startup
migration. Docker volumes retain the live application data across stop/start. Never
delete `.local/deploy/settings.json` while keeping the volumes: it contains the
credentials needed to reopen those databases and decrypt stored directory credentials.
