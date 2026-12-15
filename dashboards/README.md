# Grafana dashboards (as code)

JSON dashboard models committed for Grafana 11+. Import happens automatically when using `deploy/observability/compose.yml` (file provisioning mounts this directory into Grafana).

| File | Purpose |
|------|---------|
| `golden-signals.json` | QPS, HTTP error rate, latency percentiles by path |
| `product-metrics.json` | Decisions by outcome, violation leaderboard, agent ranking |
| `infrastructure.json` | Fuseki latency, Postgres pool, Valkey/cache hit rate, classifier cache |
| `per-tenant.json` | Same signals filtered by `tenant_id` template variable |

All dashboards expose a multi-select **tenant_id** variable sourced from `label_values(aegis_decisions_total, tenant_id)` (regex `.*` when “All” is selected).
