"""Aegis -- Agent Governance Engine.

Usage::

    from uuid import UUID

    from aegis import Aegis

    aegis = Aegis(
        storage="fuseki",
        url="http://localhost:3030",
        tenant_id=UUID("00000000-0000-0000-0000-000000000001"),
    )

    # Attach guardrails to any function tool:
    @function_tool(
        tool_input_guardrails=[aegis.input_guardrail],
        tool_output_guardrails=[aegis.output_guardrail],
    )
    def my_tool(...): ...

    # Attach hooks to the runner:
    result = await Runner.run(agent, input, hooks=aegis.hooks)

    # Query the audit trail:
    await aegis.query("SELECT ?a ?tool WHERE { ?a aegis:toolName ?tool }")
"""

from typing import Literal
from uuid import UUID

from aegis.client import AegisGatewayClient, AegisGatewayError, GatewayEvaluationResponse
from aegis.compiler import PolicyAST, compile_dsl, decompile_shacl, parse_dsl
from aegis.engine import PolicyEngine
from aegis.integrations.openai_agents.guardrails import (
    make_aegis_guardrail,
    make_aegis_output_guardrail,
)
from aegis.integrations.openai_agents.hooks import AegisRunHooks
from aegis.rate_limiter import RateLimiter
from aegis.rules import RuleManager
from aegis.storage import MemoryBackend, StorageBackend, create_storage_backend
from aegis.types import (
    ActionContext,
    ClassifiedAction,
    DecisionVerdict,
    EvaluationPhase,
    GovernanceDecision,
    ResultClassification,
    ToolResultContext,
)


class Aegis:
    """Agent governance in three lines of code.

    Provides a ``guardrail`` (enforcement), ``hooks`` (observational tracing),
    and SPARQL access to the RDF audit trail.
    """

    def __init__(
        self,
        ontology_dir: str | None = None,
        policies_dir: str | None = None,
        classifier_provider: Literal[
            "auto", "openai", "anthropic", "gemini", "pattern", "jev"
        ] = "auto",
        classifier_model: str | None = None,
        output_classifier_model: str = "gpt-4.1-nano",
        storage: Literal["memory", "fuseki"] = "fuseki",
        url: str | None = None,
        tenant_id: UUID | None = None,
        storage_backend: StorageBackend | None = None,
    ):
        if tenant_id is None:
            raise ValueError("tenant_id is required")
        backend = storage_backend or create_storage_backend(
            storage,
            url=url,
            ontology_dir=ontology_dir,
            policies_dir=policies_dir,
        )
        if isinstance(backend, MemoryBackend):
            backend.seed_tenant_from_files(
                tenant_id,
                ontology_dir=ontology_dir,
                policies_dir=policies_dir,
            )
        self.engine = PolicyEngine(
            ontology_dir=ontology_dir,
            policies_dir=policies_dir,
            classifier_provider=classifier_provider,
            classifier_model=classifier_model,
            output_classifier_model=output_classifier_model,
            storage_backend=backend,
            tenant_id=tenant_id,
        )
        self.hooks = AegisRunHooks()
        self.input_guardrail = make_aegis_guardrail(self.engine)
        self.output_guardrail = make_aegis_output_guardrail(self.engine)
        self.guardrail = self.input_guardrail

    async def query(self, sparql: str) -> list[dict[str, str]]:
        """Run a SPARQL query against the audit trail."""
        return await self.engine.query_audit(sparql)

    async def violations(self) -> list[dict[str, str]]:
        """All denied / escalated actions."""
        return await self.engine.get_violations()

    @property
    def cache_stats(self) -> dict[str, int]:
        """Classification cache observability counters."""
        return self.engine.classifier.cache_stats

    async def audit_turtle(self) -> str:
        """Export the full audit trail as Turtle."""
        return await self.engine.audit.export_turtle()


__all__ = [
    "Aegis",
    "AegisGatewayClient",
    "AegisGatewayError",
    "ActionContext",
    "ClassifiedAction",
    "DecisionVerdict",
    "EvaluationPhase",
    "GovernanceDecision",
    "GatewayEvaluationResponse",
    "PolicyAST",
    "PolicyEngine",
    "RateLimiter",
    "RuleManager",
    "ResultClassification",
    "ToolResultContext",
    "compile_dsl",
    "decompile_shacl",
    "parse_dsl",
    "make_aegis_guardrail",
    "make_aegis_output_guardrail",
]
