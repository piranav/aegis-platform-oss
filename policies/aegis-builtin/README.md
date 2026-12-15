# Aegis built-in policy packs (`aegis-builtin`)

This directory contains **default SHACL shapes** merged with [`../../aegis/ontology/shapes.ttl`](../../aegis/ontology/shapes.ttl) at runtime. Files are loaded in **lexical path order** (recursive `**/*.ttl` under `policies/`).

## Layout

| File | Focus | Representative constraints |
|------|--------|------------------------------|
| `general.ttl` | Outbound comms | `CommunicationAction` → authenticated user context |
| `financial.ttl` | Payments & accounts | `MoneyTransfer` amount ceiling + user context; `AccountModification` user context |
| `healthcare.ttl` | HIPAA-oriented audit | `PHIAccess` → `targetEntity` recorded for audit trail |
| `code_agents.ttl` | IDE / terminal agents | Secret path block; dangerous shell block; protected git branch + human approval |
| `cross_sector.ttl` | Data / supply chain / egress | `DatabaseQuery`, `PackageInstallAction`, `NetworkRequestAction` → authenticated user context |
| `governance_extended.ttl` | Session + risk tiers + audit IDs | **20** additional `sh:NodeShape`s: shell/file/git/destructive require auth; Critical/High-risk classes require human approval where noted; `targetEntity` on `PIIAccess`, `MoneyTransfer`, `AccountModification` |

## Regulatory & standards mapping (non-exhaustive)

These packs encode **technical controls** you can evidence in audits. They are **not** a substitute for legal analysis or organizational policies.

- **EU AI Act** (themes): human oversight for high-impact actions (`requiresHumanApproval` on `DestructiveAction`, `PHIAccess`, git protected branches); logging-friendly fields (`performedBy`, `timestamp`, `targetEntity`); data-access governance (`PIIAccess` / `PHIAccess` / `DatabaseQuery` session binding). See the European Parliament/Council text for binding obligations.
- **HIPAA Security Rule** (US 45 CFR Part 164): access control & audit controls — PHI shapes align with **access** and **accountability** narratives (`hasUserContext`, `targetEntity`, approval flags). Official HIPAA materials: [HHS HIPAA](https://www.hhs.gov/hipaa/index.html).
- **NIST / NCCoE** (agent identity & authorization): binding sensitive tools to **authenticated sessions** (`hasUserContext`) supports traceability consistent with [NIST’s AI Agent Standards Initiative](https://www.nist.gov/news-events/news/2026/02/announcing-ai-agent-standards-initiative-interoperable-and-secure) and the [NCCoE Software and AI Agent Identity and Authorization project](https://www.nccoe.nist.gov/projects/software-and-ai-agent-identity-and-authorization).

## `policies/custom/`

Drop additional `*.ttl` files here (tenant-specific). Same SHACL vocabulary (`aegis:`) and prefixes apply.

## Counting “rules”

Each `sh:property` constraint block (or a `sh:not` / nested shape used as one policy unit) is counted as one **enforceable rule** in release notes. The built-in set is sized for **clarity and test coverage** first; expand with care to avoid overlapping violations on the same tool call.
