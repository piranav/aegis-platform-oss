# Aegis observability stack (Task B3)

Docker Compose bundle for **Prometheus**, **Grafana**, and **Tempo**. Intended for local demos and CI smoke checks; production compose will merge this into the full platform deploy.

## Start

From the repository root:

```bash
docker compose -f deploy/observability/compose.yml up -d
```

- Grafana: http://127.0.0.1:3001 (admin / admin)
- Prometheus: http://127.0.0.1:9090
- Tempo OTLP HTTP: http://127.0.0.1:4318

Four dashboards are provisioned automatically under folder **Aegis** (JSON sources live in `dashboards/`).

## Wire the API

Run the gateway with OTLP pointing at Tempo (paths append `/v1/traces` automatically):

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
export OTEL_SERVICE_NAME=aegis-api
uvicorn aegis.api.app:app --host 0.0.0.0 --port 8080
```

Prometheus scrapes `http://host.docker.internal:8080/metrics` (see `prometheus/prometheus.yml`). On Linux, `extra_hosts` is set so `host.docker.internal` resolves.

## Trace correlation

Histogram buckets on `aegis_api_request_latency_seconds` attach exemplars with `trace_id` when tracing is enabled; Grafana links exemplars to Tempo via the Prometheus datasource configuration.
