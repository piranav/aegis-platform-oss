# Production deployment

This reference deployment uses one Hetzner server. It runs the API, dashboard, Fuseki, Caddy (HTTPS), and Grafana Alloy.
PostgreSQL is Supabase. Production deployment requires manual dispatch from `main`.
Grafana Cloud receives API metrics and traces.

The local and production stacks build Apache Jena Fuseki 6.3.0 from a
checksum-pinned distribution. Tenant provisioning uses the TDB2 form accepted
by both 5.0.0 and 6.3.0. Use a fresh volume for a new installation. Before
upgrading an existing 5.x installation, take a verified backup, rehearse
restoration on a separate instance and check file ownership for UID 100 and GID 101.
The image manages its own Shiro configuration. Preserve any custom rules
separately. A database upgrade may prevent an image-only rollback.

```
              Hostinger DNS: app.<domain>, api.<domain> → server IP
                                     │
  ┌──────────────────── Hetzner server (Docker Compose, /opt/aegis) ───────────────────┐
  │ Caddy :443 ─┬─ app.<domain> → dashboard (Next.js)  ──server-side──┐                │
  │  (Let's     └─ api.<domain> → API (FastAPI) ◄─────────────────────┘                │
  │  Encrypt)                      │      └──► Fuseki (RDF policy + audit store)       │
  │ Alloy ── scrapes /metrics and receives OTLP traces                             │
  └──────────────────────────────┬───────────────────────────────┬─────────────────────┘
                 Supabase Postgres (session pooler, TLS)     Grafana Cloud
```

Size the host for the API, dashboard, Fuseki and observability services together.
Allow space for application images and backups. Check provider pricing and data
retention terms before provisioning.

Files: [`deploy/production/`](../deploy/production) (compose, Caddyfile, Alloy, scripts),
[`Dockerfile`](../Dockerfile), [`dashboard/Dockerfile`](../dashboard/Dockerfile),
[`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml).

### Check runtime images before deployment

The API uses Wolfi for glibc compatibility with native Python wheels such as Z3.
Refresh the multi-architecture base digest in the root Dockerfile when updating
Python. The dashboard uses Node 24 on Alpine 3.24 in every stage so native
dependencies use the same C library at build time and runtime. Fuseki uses
Alpine's headless Java 21 and BusyBox for health checks and backups. When
changing Alpine versions, test the backup commands and volume permissions.
The Caddy build pins [Smallstep's JOSE v4 migration](https://github.com/smallstep/certificates/commit/cddde30af36e238f156bb557bfd1f11a05ffe6f9)
because Smallstep certificates 0.30.2 depends on the [affected JOSE v3 API](https://github.com/advisories/GHSA-mgcc-cww5-fp2q).
Replace the commit pin with a tagged release containing the migration when
available. Validate the Caddyfile and scan the compiled binary after any change.

Build for the deployment architecture. After loading the four tagged images
into Docker and pulling the Alloy version in Compose, run this check with
[Grype](https://github.com/anchore/grype) installed. It checks all five local
images and returns a failure if a scan fails or reports High or Critical matches.

```sh
(
  : "${TAG:?Set TAG to the local build tag}"
  grype db update || exit 1
  status=0
  for image in "aegis-api:$TAG" "aegis-dashboard:$TAG" "aegis-fuseki:$TAG" \
               "aegis-caddy:$TAG" grafana/alloy:v1.23.0; do
    GRYPE_DB_AUTO_UPDATE=false grype "docker:$image" --fail-on high || status=1
  done
  exit "$status"
)
```

Record the image IDs, architecture and database date with the results.
Review lower-severity advisories as well. Repeat the scans after rebuilding,
including when a floating base tag or an OS package changes.

Below, replace `example.com` with your domain and `203.0.113.10` with the server IP.

---

## 1. Supabase

1. **New project.** Pick the region closest to where the server will be (step 2):
   Frankfurt `eu-central-1` ↔ Hetzner Nuremberg/Falkenstein; N. Virginia `us-east-1` ↔
   Ashburn; Singapore ↔ Singapore. Every governance decision makes several database queries, so
   cross-continent placement adds noticeable latency to each one.
2. **Database password:** use letters and digits only (no URL-encoding needed). Store it in your
   password manager.
3. **Connect → Session pooler** (port **5432**). Copy the URI. It looks like
   `postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres`.
   Use the session pooler, not the direct connection (IPv6 only) or the transaction pooler (6543,
   breaks prepared statements).
4. **Project Settings → Data API → disable it.** Aegis never uses Supabase's REST API. The migration step also
   revokes the `anon`/`authenticated` roles from every Aegis table and function, so disabling it
   is a second lock, not the only one.

Free-tier notes: Supabase pauses free projects after a week without activity (the API's hourly
subscription monitor keeps it active), and it has no downloadable backups, so the server takes
its own nightly dumps (step 9).

## 2. Hetzner server

1. **Create server**: Ubuntu 24.04, **x86** type with at least 4 GB RAM, location matching
   Supabase. Add your own SSH key. Enable **Backups**. Keep the public IPv4.
2. **Firewall** (Hetzner Console → Firewalls, attached to the server): allow inbound TCP 22,
   80, 443 and UDP 443. SSH stays open to all addresses because GitHub's runners have no fixed IPs;
   it's key-only with fail2ban.
3. **CI deploy key**, on your laptop:
   ```bash
   ssh-keygen -t ed25519 -N "" -C aegis-deploy -f ~/.ssh/aegis-deploy
   ```
4. **Prepare the server** (Docker, `deploy` user, SSH hardening, firewall, swap, auto-updates,
   nightly backups):
   ```bash
   scp deploy/production/server-setup.sh root@203.0.113.10:
   ssh root@203.0.113.10 "bash server-setup.sh '$(cat ~/.ssh/aegis-deploy.pub)'"
   ```
5. **Copy the deployment files and create secrets.** Do this as `deploy`, who owns `/opt/aegis`.
   Root can't log in as `deploy` with your personal key, so add that key first:
   ```bash
   ssh root@203.0.113.10 "cat ~/.ssh/authorized_keys >> /home/deploy/.ssh/authorized_keys"
   rsync -a deploy/production/ deploy@203.0.113.10:/opt/aegis/
   ssh deploy@203.0.113.10 /opt/aegis/bin/init-env
   ssh deploy@203.0.113.10   # then: nano /opt/aegis/.env
   ```
   `init-env` generates the database role password, JWT secret, encryption key, and Fuseki
   password. Fill in the rest, following the comments in the file:
   - `APP_DOMAIN=app.example.com`, `API_DOMAIN=api.example.com`, `ACME_EMAIL`
   - `MIGRATION_DATABASE_URL`: the Supabase session-pooler URI, rewritten as
     `postgresql+asyncpg://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres?ssl=require`
   - `DATABASE_URL`: same host and ref, user `aegis_app.<ref>`; keep `${AEGIS_APP_DB_PASSWORD}`
   - `AEGIS_PLATFORM_ADMIN_EMAILS`: your email (comma-separate several)
   - [model credentials](#production-model-keys) for semantic classification
   - email settings (step 4) and Grafana settings (step 5)

   **Back up `.env` in your password manager.** `AEGIS_SECRET_ENCRYPTION_KEY` decrypts stored
   directory credentials; losing it makes them unrecoverable.

### Production model keys

The supplied Compose configuration starts in `pattern` mode for initial
checks. Adding keys alone does not switch production to Jev. Before allowing
real agent traffic, edit the existing entries in `/opt/aegis/.env` and replace
the placeholders with [server credentials](../README.md#prerequisites-and-api-keys).
For Jev with OpenAI action fallback, use the following settings.

```dotenv
AEGIS_CLASSIFIER_PROVIDER=jev
TYPESAFE_API_KEY=<your TypeSafe key>
AEGIS_TYPESAFE_MODEL=jev-1.13.0
AEGIS_OUTPUT_SEMANTIC_CLASSIFIER=auto
AEGIS_CLASSIFIER_FALLBACK=openai
OPENAI_API_KEY=<your OpenAI key>
```

This sends action data and screened results to Jev. Enable fallback only if
OpenAI is approved to receive action data when Jev fails. For Jev alone, set
`AEGIS_CLASSIFIER_FALLBACK=none` and leave the OpenAI key blank. The fallback
applies to action classification only. See [alternative providers](ACTION_CLASSIFICATION.md)
and [billing](LOCAL_DEPLOYMENT.md#what-gets-billed). Keep the file private
(mode 600). Recreate the API container after changing its environment and
check a synthetic decision in the audit log before enabling real traffic.

## 3. DNS at Hostinger

hPanel → Domains → your domain → **DNS / Nameservers** → add:

| Type | Name | Points to | TTL |
|---|---|---|---|
| A | `app` | `203.0.113.10` | 3600 |
| A | `api` | `203.0.113.10` | 3600 |

(Add matching AAAA records with the server's IPv6 address if you like.) Your root domain and
website are untouched. Check propagation with `dig +short app.example.com`. Caddy obtains
Let's Encrypt certificates automatically the first time each name is requested.

## 4. Email (required: signup sends verification codes)

**Resend (recommended):** resend.com → Domains → add `example.com` → copy the DNS records it
shows (SPF/DKIM TXT, MX for the bounce subdomain) into Hostinger DNS → Verify. Create an API
key with *Sending access*. In `.env`: `RESEND_API_KEY=...`,
`AEGIS_EMAIL_FROM=Aegis <noreply@example.com>`.

**Or a Hostinger mailbox:** create e.g. `noreply@example.com` in hPanel → Emails, then set
`AEGIS_SMTP_HOST=smtp.hostinger.com`, `AEGIS_SMTP_PORT=587`, `AEGIS_SMTP_USERNAME`,
`AEGIS_SMTP_PASSWORD`, `AEGIS_SMTP_FROM=Aegis <noreply@example.com>`, and leave
`RESEND_API_KEY` empty.

## 5. Grafana Cloud

1. grafana.com → **My Account → your stack → Details**. From the **Prometheus** and
   **OpenTelemetry (OTLP)** tiles, copy each URL and its user/instance ID into `.env`:
   `GRAFANA_PROM_URL/USER`, `GRAFANA_OTLP_URL/USER`.
2. **Access Policies → Create** with scopes `metrics:write`, `traces:write`.
   Add a token and paste it as `GRAFANA_CLOUD_TOKEN`.
3. In your Grafana instance: **Administration → Service accounts → Add** (role *Editor*) → add a
   token. This lets CI publish the four dashboards in [`dashboards/`](../dashboards) on every
   deploy (step 6).
4. **Testing & synthetics → Synthetics → Add check** (HTTP): `https://api.example.com/healthz`
   and `https://app.example.com/login`, every 2 minutes from 2 probes (stays inside the free
   allowance). These alert when the site is down from the outside.
5. **Alerting → Alert rules**, suggested starting set:

   | Alert | Query | Condition |
   |---|---|---|
   | API errors | `sum(rate(aegis_api_requests_total{status=~"5.."}[5m])) / sum(rate(aegis_api_requests_total[5m]))` | > 0.01 for 5m |
   | Slow decisions | `histogram_quantile(0.95, sum by (le) (rate(aegis_api_request_latency_seconds_bucket{path="/v1/evaluate"}[5m])))` | > 0.5 for 10m |
   | API down | `up{job="aegis-api"}` | < 1 for 2m |
   | Audit delivery | `sum(increase(aegis_audit_fanout_failures_total[15m]))` | > 0 |

Alloy collects API metrics and traces. The default stack grants no access to the
Docker socket or host filesystems. Host metrics and log panels require a separate
collector. Review telemetry for personal data before enabling external export.

## 6. GitHub

Protect `main`, require CI and reviews, then create a **production** environment
restricted to that branch with required reviewers. Configure environment secrets
there. Remove duplicate repository-level deployment secrets after verifying the move.
Record the server SSH host key from a trusted console in `known_hosts.verified`.
Keep keys outside the repository.

```bash
gh secret set DEPLOY_HOST --env production --body 203.0.113.10
gh secret set DEPLOY_SSH_KEY --env production < ~/.ssh/aegis-deploy
gh secret set DEPLOY_KNOWN_HOSTS --env production < known_hosts.verified
gh variable set APP_DOMAIN --body app.example.com
gh variable set API_DOMAIN --body api.example.com
gh variable set GRAFANA_URL --body https://example.grafana.net
gh secret set GRAFANA_SA_TOKEN --env production
```

When the environment is ready, set the repository variable
`ENABLE_PRODUCTION_DEPLOY` to `true`. Leave it unset in forks and development
repositories. Confirm CI passed on the selected main commit before dispatching.
The workflow performs these steps.

1. Build the API, dashboard, Caddy and Fuseki images on the amd64 runner.
2. Sync `deploy/production/` to `/opt/aegis`.
3. Stream the images over SSH.
4. `bin/deploy <commit>`: backup → migrate + grants → start → wait for health checks →
   automatic rollback to the previous release if unhealthy.
5. Smoke-test the public URLs (and assert `/metrics` isn't public).
6. Publish the Grafana dashboards.

Manual runs: **Actions → Deploy → Run workflow**. Enter an earlier commit tag in *image_tag*
to roll back without building. Choose a tag with all four images available. The server keeps the last three releases.

## 7. First deploy

Run **Deploy** manually from `main` after CI succeeds. Watch it in Actions; the
first build takes several minutes, later ones are cached. Then open `https://app.example.com`.

## 8. First administrator (invite-only signup)

With `AEGIS_SIGNUP_MODE=invite`, creating an organization needs a signup code. People in
`AEGIS_PLATFORM_ADMIN_EMAILS` can issue codes in the dashboard; the very first one comes from
the server:

```bash
ssh deploy@203.0.113.10 /opt/aegis/bin/aegis signup-code create --email you@example.com --send
```

You get an email with the code and a link to `/signup?code=...`. Sign up with the same address,
enter the 6-digit verification code from the second email, and finish onboarding. Because your
address is a platform admin, **Administration → Invite codes** now lets you issue codes for other
organizations' admins from the dashboard (emailed automatically). People joining an existing
organization use that organization's own invitation, not a code.

More from the CLI:

```bash
bin/aegis signup-code create --email cto@customer.com --send --label "Customer pilot"
bin/aegis signup-code create --uses 10 --days 30 --label "Launch cohort"   # prints the code
bin/aegis signup-code list
bin/aegis signup-code revoke AEG-7K2M
```

`--send` keeps the code out of your terminal and logs. Without it the code is printed once;
only its hash is stored.

## 9. Operations

On the server, in `/opt/aegis`:

| Task | Command |
|---|---|
| Status / logs | `bin/aegis status` · `bin/aegis logs api` |
| Restart a service | `bin/aegis restart api` |
| Backup now | `bin/backup` (`db` or `fuseki` for one) |
| Restore | `bin/restore db backups/postgres-<stamp>.dump` · `bin/restore fuseki backups/fuseki-<stamp>.tar.gz` |
| Roll back | Actions → Deploy → *image_tag* = previous tag, or `bin/deploy <tag>` |
| Change config | edit `.env`, then `bin/deploy $(sed -n 's/^IMAGE_TAG=//p' .env)` |

Backups run nightly at 02:30 UTC (14 days kept in `backups/`). They are also taken before
every migration. Audit retention runs at 03:00 UTC. Hetzner Backups copy the whole disk,
including `backups/`, off the machine.

## 10. Performance testing

[`deploy/loadtest/evaluate.js`](../deploy/loadtest/evaluate.js) ramps the gateway to a target
rate with a realistic mix (reads, outbound email, risky transfers). Each API key is limited to
120 requests a minute, so either raise `AEGIS_RATE_LIMIT_REQUESTS` for the test (and redeploy
the current tag), or pass several agent keys comma-separated.

```bash
AEGIS_API_URL=https://api.example.com AEGIS_API_KEY=<agent key> PEAK_RPS=20 \
  k6 run deploy/loadtest/evaluate.js
# or stream results to Grafana Cloud k6 (free monthly allowance):
k6 cloud login --token <token> && AEGIS_API_URL=... AEGIS_API_KEY=... k6 cloud run deploy/loadtest/evaluate.js
```

Watch **Aegis Golden Signals** and **Infrastructure** in Grafana while it runs. Thresholds:
p95 under 300 ms for reads and 400 ms for decisions that hit policy, under 1% errors. Run with
`AEGIS_CLASSIFIER_PROVIDER=pattern` first, then with an LLM classifier to see model latency.
Raise `PEAK_RPS` until p95 degrades; that's the box's capacity.

## Limits of this setup

- **One API process.** API request rate limits, the auth cache, and the live audit stream are
  in-process (rules' limits are kept in Postgres).
  To run several, add Valkey and NATS services and set `VALKEY_URL`/`NATS_URL`.
- Signup and login go through the dashboard's server, so their per-address rate limit sees the
  dashboard's address: it acts as one shared 120/minute limit for those endpoints.
- The `deploy` user is in the `docker` group, which is root-equivalent on that host. Protect the
  CI key accordingly; rotate it by replacing the line in `/home/deploy/.ssh/authorized_keys`
  and the `DEPLOY_SSH_KEY` secret.
- Fuseki's image is x86-only, so the server must be x86 (the Aegis images build for both).
