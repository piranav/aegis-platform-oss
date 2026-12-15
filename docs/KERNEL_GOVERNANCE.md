# Kernel governance

Aegis now has a trusted application kernel in `aegis/kernel`. HTTP handlers establish
identity and call kernel authorization, compiler, policy resolution, evaluation, and
audit services. PostgreSQL is authoritative for memberships and scoped grants;
JWT roles and cached API-key records cannot grant access on their own.

## Roles and ownership

Human identities are shared across organization memberships. The legacy user
organization column is a nullable home-organization pointer for compatibility.
New invitations join an existing identity without creating an organization.
Owners appoint IT administrators. Only owners and IT administrators grant team
roles and publish mandatory rules. Developers can register/configure agents,
rotate agent keys, and attach additional approved restrictions within their scopes.
Operators can suspend agents and rotate keys. Auditors can read scoped decisions;
viewers can read resource metadata. Cross-team access requires separate grants or
an ancestor grant explicitly including descendants.

Every agent has a team and an accountable member. Machine keys can evaluate only
that agent. An agent never receives its owner's human permissions. Agent creation
requires a selected unit; the existing SDK evaluation payload remains unchanged.

## Rules and enforcement

Rule definitions have immutable, compiled versions. Assignments attach an active
rule to a unit subtree or an individual agent. Built-in controls always apply.
Developers cannot remove inherited or IT-mandated rules. IT publication advances
the version used by existing assignments; disabling a rule is an IT-only publication.
The Python compiler validates dashboard previews and publications. Rule/version
namespaces prevent SHACL shape collisions.

The kernel resolves only applicable assignments, records a durable evaluation
snapshot, and applies the original snapshot plus current restrictions during result
evaluation. Results are bound to the original agent. Policy snapshots are cached
by organization, team, agent, and authoritative revision in a bounded process cache.
Requests always read current database authority. Policy resolution or classification
failures cannot result in an authorization bypass.

Rules with a limit (`limit 5 per 1 hour`, optionally `by user` or `by organization`, or
`limit 50000 amount per 1 day` to add up a number) keep their counters in Postgres
(`rule_counter_entries`), so every API worker shares them and a restart doesn't reset
them. A counter is keyed by the rule across its versions and by what it counts per; it
counts only calls that matched the rule and went ahead (allowed, or approved by a person),
and the rule's own `then` applies once the limit is used up. See `aegis/rule_counters.py`.

Aegis evaluates and records decisions; customer SDK guardrails or a controlled
execution adapter must enforce them. Direct external calls with unrestricted
credentials remain outside Aegis's enforcement boundary. Subscription provisioning
and external credential brokerage are not part of this release.

## Dashboard and APIs

IT can select platform-reviewed rule presets without writing DSL. Selected presets
are compiled and published before their scope assignments in one transaction.

IT uses **Organization** to create/move teams, create expiring invitation links,
grant/revoke roles, suspend memberships, and assign mandatory rules. Assignment
selection shows affected existing agents and explains inheritance for future agents.
Invitation links use URL fragments and store only token hashes in PostgreSQL.
Share links through the organization's normal channel; this release does not send
invitation email automatically. Invitations expire after 48 hours and are single-use.

Developers select an authorized team and accountable owner during registration,
see locked inherited rules, and choose additional restrictions. Agent detail shows
effective rules and allows authorized local additions/removals. The Agents page
supports switching among authorized teams. Accounts with multiple memberships can
switch organizations in the header.

New `/v1` families include `org-units`, `roles`, `memberships`, `invitations`,
`role-assignments`, `rule-assignments`, rule `versions`, `rules/compile`, agent
`policies`, `effective-access`, and `placement`, and `administration/audit`.
`auth/organizations` lists memberships and `auth/organization` switches sessions.
Agent responses expose team, owner, and effective capabilities.

Audit filters apply the recorded event team before pagination and aggregation.
An agent move does not transfer historical audit visibility to the destination team.
Organization-wide SPARQL is IT-only. Streams recheck current authority every two
seconds, including while idle, and filter each event by its recorded scope.
Administrative changes have a separate append-only application audit feed.

## Migration and release

Back up PostgreSQL before running `python -m alembic upgrade head` with the migration
role. Migration `0009_kernel_governance` creates roots, memberships and grants,
assigns existing agents to their organization root with an accountable owner, and
compiles existing enabled rules into inherited root assignments. Existing agent keys
remain valid. Organizations with agents but no users must have ownership repaired
before migration. Invalid legacy DSL causes migration failure rather than silently
removing a rule. The migration is transactional.

Existing dashboard sessions expire at cutover; users sign in again. Use a runtime
PostgreSQL role without superuser or BYPASSRLS privileges. Migration and maintenance
roles are separate. The existing security-definer identity/key lookup functions must
be owned by the privileged provisioning role. Run the audit retention job using its
dedicated maintenance database role; it also prunes expired evaluation snapshots.

The migration intentionally refuses downgrade once team grants exist. Roll back by
restoring the pre-migration database backup and previous application deployment;
do not run the old application against the migrated schema.

In-memory adapters remain available for existing isolated engine and gateway tests.
The IT governance experience requires PostgreSQL. Deploy the API and dashboard
changes together after migration.

## Verification

```sh
python -m pytest tests/ -q
KERNEL_TEST_DATABASE_URL=<isolated-migrated-runtime-role-url> \
  python -m pytest tests/test_kernel.py tests/test_kernel_integration.py -q
cd dashboard
npm run lint
npm run build
```

Use only an isolated database for acceptance tests: fixtures create synthetic
organizations and identities. Integration coverage includes sibling-team isolation,
cross-team grants/revocation, mandatory inheritance, historical scope, result binding,
revoked cached keys, idle-stream revocation, hierarchy cycles, invitation replay,
failed compilation, and concurrent immutable publications.

Metrics include `aegis_kernel_errors_total` and `aegis_kernel_identity_seconds`, in
addition to existing API latency, governance decisions, classifier/validation errors,
and audit fan-out metrics. Administrative activity is available through the IT UI.
