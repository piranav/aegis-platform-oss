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

## Model keys and costs

Skip this section for a local demo with no provider charges. To enable model
calls, choose a provider from the [key directory](../README.md#prerequisites-and-api-keys).
Run these commands from the repository root. They preserve an existing file.

```sh
mkdir -p .local/deploy
chmod 700 .local/deploy
test -e .local/deploy/ai.env || cp ai.env.example .local/deploy/ai.env
chmod 600 .local/deploy/ai.env
${EDITOR:-vi} .local/deploy/ai.env
./aegis-local
```

Fill in only the keys you need. Use one assignment per line without `export`
or trailing comments. The launcher ignores model keys from the parent shell
and other configuration files. It reports the action classifier on startup.
Restart with `./aegis-local` after edits. To return to a keyless demo, clear
the keys and provider override and restart.

| In `.local/deploy/ai.env` | Local action classifier |
| --- | --- |
| No keys or explicit `AEGIS_CLASSIFIER_PROVIDER=pattern` | Local rules |
| Only `TYPESAFE_API_KEY` | Jev without fallback |
| Jev and OpenAI keys | Jev with OpenAI action fallback unless `AEGIS_CLASSIFIER_FALLBACK=none` |
| Other keys without Jev | First available of Anthropic, OpenAI, Gemini |

An explicit provider overrides automatic selection. Use `jev`, `openai`,
`anthropic` or `gemini` with its key. Explicit `auto` selects only among the
three general model providers. Jev does not provide Assistant chat.
Keep real keys out of Git, browser code, screenshots and support logs.

### What gets billed

An uncached action check can send tool information to the chosen provider.
Screening a result can send tool output in a separate request. Jev action
fallback can send action data to OpenAI if Jev fails. Set
`AEGIS_CLASSIFIER_FALLBACK=none` to prevent that transfer. Without a working
classifier, action checks fail closed. Review [result screening](RESULT_SCREENING.md)
before using sensitive data.

At [TypeSafe's published rate](https://typesafe.ai/pricing) of $0.042 per
million input tokens, 1,000 Jev requests averaging 2,000 input tokens cost
about $0.084. This example assumes two million input tokens in total.
Additional screening, retries and fallback calls can increase the bill.
Agent inference and Assistant messages are separate usage. Check current
[OpenAI](https://openai.com/api/pricing/), [Anthropic](https://claude.com/pricing)
and [Gemini](https://ai.google.dev/gemini-api/docs/pricing) pricing for the
models you choose. Live verification can make provider calls when enabled.

## Manage the local stack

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
