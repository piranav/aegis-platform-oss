# Kernel constraint registry

Constraints are the canonical kernel objects. Existing rule IDs, API keys, DSL
sources, and rule endpoints remain compatible. Physical rule tables are retained;
the kernel exports `Constraint`, `ConstraintVersion`, and `ConstraintAssignment`.

For syntax and tested examples, see [Writing Aegis rules](RULE_DSL.md).

## Publication

`constraint "name"` and legacy `policy "name"` declarations are accepted. The
authoritative compiler produces SHACL, which is normalized into typed expressions
with a vocabulary digest and frozen concept bindings. Z3 analyzes these same
expressions, preserving the existing distinction between requirements and triggers.

The gate compares all active organization constraints, regardless of assignments.
It rejects incompatible mandatory requirements and equivalent renamed copies.
Deny and escalate rules may overlap. Deny wins when both match. Tracked requirement
references explain incompatible requirements; the unsat core is not necessarily
minimal. Witnesses explain effect conflicts. Assignment of an existing constraint
is the alternative to creating a duplicate.

Publication, activation, and pack changes use the organization governance lock.
Replacement excludes the old version. Failed checks publish nothing. The same precedence applies after activation.

Each solver query has a two-second limit and verification has a ten-second budget.
Solver use is serialized per worker to protect Z3's shared default context. Errors
return diagnostic codes, retryability, references, and witnesses where available:
409 for conflicts/duplicates, 422 for unsupported expressions, 503 for inconclusive
checks. Unsupported or inconclusive constraints may remain inactive drafts.

The verified profile supports boolean/string/IRI equality and membership, integer
term equality, numeric bounds, presence/counts, logical combinations, and action
ancestry. RDF term equality is preserved: integer and decimal terms are different.
Decimal lexical equality, datetime term equality, and datetime patterns remain unverified.
Vocabulary digest changes require recompilation before activation.

Regex literals, character ranges, groups, alternatives, repetition, and outer
anchors are supported. Flags, Unicode categories, word boundaries, internal
anchors, lookarounds, and backreferences are unverified. Rewrite those expressions
within the verified profile before activation.

A constraint with a limit takes its effect on a call that matches its conditions once
earlier calls used the limit up; until then it has none. The verifier models whether
each constraint's limit is reached as free runtime context, keyed by constraint
identity. Verification consumes no live counters and analyzes possible counter states
rather than proving a deployment's temporal history.

## Selection and packs

Database authority binds an API key to its agent. Resolution combines inherited
unit assignments, agent assignments, mandatory baselines, and tenant packs. Pack
versions freeze membership; assignments follow the latest pack version and current
active member versions. Disabled members do not participate.

The bounded revision cache stores lightweight selectors. Classification runs once
without injecting the registry into its prompt. Selection includes all matching
categories, ancestors, property-domain classes inferred by RDFS, global targets,
and applicable output targets. Proven output-only shapes skip input evaluation;
unknown or generic classifications select the whole eligible manifest. Referenced
helper shapes remain attached. Only selected immutable SHACL artifacts are fetched.

Snapshots retain the complete eligible version manifest. Output checks combine
original eligible versions with current restrictions, including constraints absent
from input selection. Duplicate assignment paths are deduplicated before validation
and counter consumption.

Kernel audit provenance records selection counts, versions, duration, and fallback.
Prometheus metrics: `aegis_constraint_rejections_total`,
`aegis_constraint_solver_seconds`, `aegis_constraint_selection_count`,
`aegis_constraint_selection_seconds`, `aegis_constraint_selection_fallbacks_total`.

## Interfaces

- `/v1/constraints`, `/{id}/versions`, `/compile`, `/validate`, `/{id}/activation`.
- `/v1/constraint-assignments` and `/{id}` removal.
- `/v1/constraint-packs` and `/{id}/versions`.
- `/v1/constraint-pack-assignments` and `/{id}` removal.
- `/v1/constraint-registry/preflight` and `/activate`.

Validation accepts an optional `constraint_id` for replacements. Activation uses
PATCH `{ "enabled": true|false }`. Packs accept a name and constraint ID list.
Assignments choose exactly one unit or agent. Existing IT/developer authorization
and mandatory-assignment protections apply. Legacy rule writes use the same gate;
legacy lists omit imported platform artifacts. Canonical lists expose them for
remediation. The dashboard displays diagnostics, witnesses, cutover, and packs.

## Migration and cutover

Back up PostgreSQL and run `alembic upgrade head` with the migration role. Deploy
API/dashboard together. Migration `0010_constraint_registry` imports platform
constraints with stable IDs and mandatory root assignments, freezes normalized
metadata, creates pack tables, and leaves `registry_enforced=false`. Grant the
runtime role CRUD access to the new pack tables. Tenant RLS, composite tenant
foreign keys, and immutable rule/pack versions remain enforced.

Read-only preflight uses the configured database connection:

```sh
python -m aegis.kernel.preflight --organization <organization-uuid>
```

It exits 1 when remediation is required. Review each diagnostic and consolidate,
rewrite or disable the affected constraints before retrying.
The original baseline remains enforced before
cutover, even when its imported counterpart is disabled for remediation.

Activation rechecks under the organization lock, advances its revision, and makes
active registry constraints replace the legacy baseline loader. Rollback requires
the pre-migration backup and previous application; downgrade is refused.

Run PostgreSQL acceptance tests only against an isolated database. Coverage includes
legacy migration, RLS, identity binding, publication races, packs, filtering, and
original output snapshots.
