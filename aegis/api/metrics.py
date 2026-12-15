"""Prometheus metrics for the API gateway."""

from __future__ import annotations

from opentelemetry import trace
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy.ext.asyncio import AsyncEngine

from aegis.api.principal import Principal
from aegis.telemetry.events import TokenUsage
from aegis.types import GovernanceDecision


def _trace_id_hex() -> str | None:
    span = trace.get_current_span()
    if span is None:
        return None
    ctx = span.get_span_context()
    if not ctx.is_valid:
        return None
    return format(ctx.trace_id, "032x")


class _PgPoolCollector:
    """Expose asyncpg pool stats as ``aegis_pg_pool`` gauges."""

    def __init__(self, engine: AsyncEngine | None) -> None:
        self._engine = engine

    def collect(self):
        if self._engine is None:
            return
        pool = self._engine.sync_engine.pool
        g = GaugeMetricFamily(
            "aegis_pg_pool",
            "SQLAlchemy connection pool state (async engine).",
            labels=("state",),
        )
        g.add_metric(("checked_out",), float(pool.checkedout()))
        g.add_metric(("checked_in",), float(pool.checkedin()))
        g.add_metric(("overflow",), float(pool.overflow()))
        yield g


class ApiMetrics:
    def __init__(self, pool_engine: AsyncEngine | None = None) -> None:
        self.registry = CollectorRegistry()
        self.constraint_rejections = Counter(
            "aegis_constraint_rejections_total",
            "Constraint verification rejections",
            ("code",),
            registry=self.registry,
        )
        self.constraint_solver_duration = Histogram(
            "aegis_constraint_solver_seconds",
            "Constraint verification duration",
            registry=self.registry,
        )
        self.constraint_selection_count = Histogram(
            "aegis_constraint_selection_count",
            "Eligible and selected constraint counts",
            ("phase", "kind"),
            buckets=(0, 1, 5, 10, 50, 100, 500, 1000, 5000),
            registry=self.registry,
        )
        self.constraint_selection_duration = Histogram(
            "aegis_constraint_selection_seconds",
            "Constraint selection and graph assembly duration",
            ("phase",),
            registry=self.registry,
        )
        self.constraint_selection_fallbacks = Counter(
            "aegis_constraint_selection_fallbacks_total",
            "Conservative selection fallbacks",
            ("reason",),
            registry=self.registry,
        )
        self.kernel_errors = Counter(
            "aegis_kernel_errors_total",
            "Kernel authorization and availability failures",
            ("status",),
            registry=self.registry,
        )
        self.kernel_identity_latency = Histogram(
            "aegis_kernel_identity_seconds",
            "Authoritative identity and grant resolution latency",
            registry=self.registry,
        )
        self.requests = Counter(
            "aegis_api_requests_total",
            "Total API requests.",
            ("method", "path", "status", "tenant_id"),
            registry=self.registry,
        )
        self.latency = Histogram(
            "aegis_api_request_latency_seconds",
            "API request latency.",
            ("method", "path", "tenant_id"),
            registry=self.registry,
            buckets=(
                0.005,
                0.01,
                0.025,
                0.05,
                0.075,
                0.1,
                0.25,
                0.5,
                0.75,
                1.0,
                2.5,
                5.0,
                7.5,
                10.0,
            ),
        )
        self.decisions = Counter(
            "aegis_decisions_total",
            "Governance decisions by outcome.",
            ("tenant_id", "agent_id", "decision", "risk_level"),
            registry=self.registry,
        )
        self.policy_violations = Counter(
            "aegis_policy_violations_total",
            "SHACL / policy violations by violated shape IRI.",
            ("tenant_id", "shape"),
            registry=self.registry,
        )
        self.classifier_cache = Counter(
            "aegis_classifier_cache_total",
            "Classifier signature cache outcomes.",
            ("tenant_id", "outcome"),
            registry=self.registry,
        )
        self.fuseki_request_duration = Histogram(
            "aegis_fuseki_request_duration_seconds",
            "Fuseki HTTP SPARQL / graph operation latency.",
            ("tenant_id", "operation"),
            registry=self.registry,
            buckets=(
                0.01,
                0.025,
                0.05,
                0.1,
                0.25,
                0.5,
                1.0,
                2.5,
                5.0,
                10.0,
                30.0,
            ),
        )
        self.cache_lookups = Counter(
            "aegis_cache_lookups_total",
            "Valkey / in-memory cache get_json outcomes by logical kind.",
            ("tenant_id", "kind", "outcome"),
            registry=self.registry,
        )
        self.audit_fanout_failures = Counter(
            "aegis_audit_fanout_failures_total",
            "Best-effort audit fan-out failures by target.",
            ("tenant_id", "target"),
            registry=self.registry,
        )
        # Customer and session ids are deliberately not labels: they are unbounded.
        self.telemetry_events = Counter(
            "aegis_telemetry_events_total",
            "Runtime telemetry events by type and ingest outcome.",
            ("tenant_id", "type", "outcome"),
            registry=self.registry,
        )
        self.llm_calls = Counter(
            "aegis_llm_calls_total",
            "LLM calls reported by governed agents.",
            ("tenant_id", "provider", "model"),
            registry=self.registry,
        )
        self.llm_tokens = Counter(
            "aegis_llm_tokens_total",
            "LLM tokens reported by governed agents, by token type.",
            ("tenant_id", "provider", "model", "token_type"),
            registry=self.registry,
        )
        self.inventory_reports = Counter(
            "aegis_inventory_reports_total",
            "Inventory items reported by agents: manifest components and usage items.",
            ("tenant_id", "report"),
            registry=self.registry,
        )
        if pool_engine is not None:
            self.registry.register(_PgPoolCollector(pool_engine))

    def record(
        self,
        method: str,
        path: str,
        status_code: int,
        elapsed_seconds: float,
        *,
        tenant_id: str = "-",
    ) -> None:
        self.requests.labels(
            method=method,
            path=path,
            status=str(status_code),
            tenant_id=tenant_id,
        ).inc()
        trace_id = _trace_id_hex()
        kwargs: dict = {}
        if trace_id is not None:
            kwargs["exemplar"] = {"trace_id": trace_id}
        self.latency.labels(
            method=method,
            path=path,
            tenant_id=tenant_id,
        ).observe(elapsed_seconds, **kwargs)

    def record_decision(self, principal: Principal, decision: GovernanceDecision) -> None:
        agent_label = str(principal.agent_id) if principal.agent_id is not None else "-"
        self.decisions.labels(
            tenant_id=str(principal.organization_id),
            agent_id=agent_label,
            decision=str(decision.decision.value),
            risk_level=str(decision.action.risk_level),
        ).inc()
        for shape in decision.violated_shapes or ():
            self.policy_violations.labels(
                tenant_id=str(principal.organization_id),
                shape=str(shape)[:256],
            ).inc()

    def record_classifier_cache(self, *, tenant_id: str, hit: bool) -> None:
        self.classifier_cache.labels(
            tenant_id=tenant_id,
            outcome="hit" if hit else "miss",
        ).inc()

    def record_fuseki_request(
        self,
        *,
        tenant_id: str,
        operation: str,
        elapsed_seconds: float,
    ) -> None:
        self.fuseki_request_duration.labels(
            tenant_id=tenant_id,
            operation=operation,
        ).observe(elapsed_seconds)

    def record_cache_lookup(self, *, kind: str, tenant_id: str, hit: bool) -> None:
        self.cache_lookups.labels(
            tenant_id=tenant_id,
            kind=kind,
            outcome="hit" if hit else "miss",
        ).inc()

    def record_audit_fanout_failure(self, *, tenant_id: str, target: str) -> None:
        self.audit_fanout_failures.labels(tenant_id=tenant_id, target=target).inc()

    def record_telemetry_events(
        self, *, tenant_id: str, event_type: str, outcome: str, count: int
    ) -> None:
        self.telemetry_events.labels(tenant_id=tenant_id, type=event_type, outcome=outcome).inc(
            count
        )

    def record_llm_usage(
        self, *, tenant_id: str, provider: str | None, model: str, usage: TokenUsage
    ) -> None:
        labels = {"tenant_id": tenant_id, "provider": provider or "unknown", "model": model[:128]}
        self.llm_calls.labels(**labels).inc()
        for token_type, count in usage.model_dump().items():
            if count:
                self.llm_tokens.labels(
                    **labels, token_type=token_type.removesuffix("_tokens")
                ).inc(count)

    def record_inventory_report(self, *, tenant_id: str, report: str, count: int) -> None:
        self.inventory_reports.labels(tenant_id=tenant_id, report=report).inc(count)

    def render(self) -> bytes:
        return generate_latest(self.registry)
