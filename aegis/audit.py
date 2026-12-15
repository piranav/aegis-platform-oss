"""RDF-based audit trail.

Every governance decision is stored as structured RDF triples, making the
audit log queryable via SPARQL rather than being flat text.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF, XSD

from aegis.namespaces import AEGIS, resolve_prefixed_iri
from aegis.storage.graphs import TENANT_AUDIT_GRAPH
from aegis.storage.protocol import StorageBackend
from aegis.tool_code_inference import apply_code_field_triples
from aegis.types import GovernanceDecision, ResultClassification

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuditEventEnvelope:
    """Portable audit event shape used by the hot cache and stream fan-out."""

    id: UUID
    organization_id: UUID
    agent_id: UUID | None
    audit_id: str
    tool_name: str
    action_types: tuple[str, ...]
    risk_level: str | None
    decision: str
    violations: tuple[str, ...]
    timestamp: datetime
    evaluation_phase: str
    full_payload: dict
    # Request-scoped selection provenance for kernel sinks; not part of the wire format.
    constraint_selection: dict = field(default_factory=dict, compare=False)
    # Each described concept's Jev judgement, for kernel sinks; see aegis/concepts.py.
    concepts: list = field(default_factory=list, compare=False)

    @property
    def subject(self) -> str:
        return f"aegis.audit.{self.organization_id}"

    def to_json(self) -> dict:
        return {
            "id": str(self.id),
            "organization_id": str(self.organization_id),
            "agent_id": str(self.agent_id) if self.agent_id is not None else None,
            "audit_id": self.audit_id,
            "tool_name": self.tool_name,
            "action_types": list(self.action_types),
            "risk_level": self.risk_level,
            "decision": self.decision,
            "violations": list(self.violations),
            "timestamp": self.timestamp.isoformat(),
            "evaluation_phase": self.evaluation_phase,
            "full_payload": self.full_payload,
        }


class AuditFanoutSink(Protocol):
    async def publish(self, event: AuditEventEnvelope) -> None: ...


class NoopAuditFanoutSink:
    async def publish(self, event: AuditEventEnvelope) -> None:
        return None


def build_audit_event_envelope(
    decision: GovernanceDecision,
    *,
    tenant_id: UUID,
    agent_id: UUID | None,
    audit_id: str,
    constraint_selection: dict | None = None,
    classifier_signals: dict | None = None,
    concepts: list[dict] | None = None,
) -> AuditEventEnvelope:
    """Build the cache/stream representation for a recorded governance decision."""

    timestamp = decision.action.context.timestamp
    if timestamp is None:
        timestamp = datetime.now(UTC)
    payload = decision.model_dump(mode="json")
    payload["request"] = {"prompt": getattr(decision.action.context, "prompt", None)}
    payload["audit_id"] = audit_id
    if classifier_signals:
        # What the classifier saw (e.g. Jev's per-class probabilities), for review and
        # for building labelled data. See aegis/classifiers/signals.py.
        payload["classifier_signals"] = classifier_signals
    payload["tenant_id"] = str(tenant_id)
    payload["agent_id"] = str(agent_id) if agent_id is not None else None
    payload["audit_cache_id"] = None
    event_id = uuid4()
    payload["audit_cache_id"] = str(event_id)
    return AuditEventEnvelope(
        id=event_id,
        organization_id=tenant_id,
        agent_id=agent_id,
        audit_id=audit_id,
        tool_name=decision.action.context.tool_name or "unknown",
        action_types=tuple(decision.action.action_types or ()),
        risk_level=decision.action.risk_level,
        decision=decision.decision.value,
        violations=tuple(decision.violations or ()),
        timestamp=timestamp,
        evaluation_phase=decision.evaluation_phase.value,
        full_payload=payload,
        constraint_selection=constraint_selection or {},
        concepts=concepts or [],
    )


class AuditTrail:
    """Tenant-scoped RDF audit trail.

    Every ``record()`` call appends triples describing the classified action,
    the governance decision, and any policy violations.
    """

    def __init__(self, storage_backend: StorageBackend, tenant_id: UUID) -> None:
        self.storage_backend = storage_backend
        self.tenant_id = tenant_id
        self._counter = 0
        self._lock = threading.Lock()

    async def record(self, decision: GovernanceDecision) -> str:
        """Record a governance decision as RDF triples.

        Returns a globally unique action node IRI
        so callers can link output evaluations to their input counterpart.
        """
        action_id, triples = self._build_input_triples(decision)
        await self.storage_backend.write_triples(self.tenant_id, TENANT_AUDIT_GRAPH, triples)
        return action_id

    async def record_output(
        self,
        decision: GovernanceDecision,
        input_action_id: str,
        result_classification: ResultClassification,
        result_content: str = "",
    ) -> str:
        """Record an output-evaluation decision linked to its input evaluation.

        Returns the output action node IRI.
        """
        action_id, triples = self._build_output_triples(
            decision,
            input_action_id=input_action_id,
            result_classification=result_classification,
            result_content=result_content,
        )
        await self.storage_backend.write_triples(self.tenant_id, TENANT_AUDIT_GRAPH, triples)
        return action_id

    async def query(self, sparql: str) -> list[dict[str, str]]:
        """Run a SPARQL query against the tenant audit trail."""
        rows = await self.storage_backend.sparql_query(self.tenant_id, sparql)
        return [{str(key): str(value) for key, value in row.items()} for row in rows]

    async def export_turtle(self) -> str:
        """Serialize the tenant audit graph as Turtle."""
        graph = await self.storage_backend.load_graph(self.tenant_id, TENANT_AUDIT_GRAPH)
        return graph.serialize(format="turtle")

    def __len__(self) -> int:
        return self._counter

    def _next_action_node(self) -> URIRef:
        with self._lock:
            self._counter += 1
            # Counters are process-local. UUIDs prevent overlapping records after
            # an API restart, policy revision change, or evaluation on another worker.
            action_node = AEGIS[f"action_{uuid4().hex}"]
            return action_node

    def _build_input_triples(self, decision: GovernanceDecision) -> tuple[str, list[tuple]]:
        action_node = self._next_action_node()
        graph = self._base_decision_graph(action_node, decision)
        graph.add((action_node, AEGIS.evaluationPhase, Literal("input", datatype=XSD.string)))
        return str(action_node), list(graph)

    def _build_output_triples(
        self,
        decision: GovernanceDecision,
        *,
        input_action_id: str,
        result_classification: ResultClassification,
        result_content: str,
    ) -> tuple[str, list[tuple]]:
        action_node = self._next_action_node()
        graph = self._base_decision_graph(action_node, decision)
        graph.add((action_node, AEGIS.evaluationPhase, Literal("output", datatype=XSD.string)))
        graph.add((action_node, AEGIS.linkedEvaluation, URIRef(input_action_id)))
        graph.add(
            (
                action_node,
                AEGIS.resultContainsPII,
                Literal(result_classification.contains_pii, datatype=XSD.boolean),
            )
        )
        graph.add(
            (
                action_node,
                AEGIS.resultContainsPHI,
                Literal(result_classification.contains_phi, datatype=XSD.boolean),
            )
        )
        graph.add(
            (
                action_node,
                AEGIS.resultContainsCredentials,
                Literal(result_classification.contains_credentials, datatype=XSD.boolean),
            )
        )

        if result_classification.risk_assessment:
            graph.add(
                (
                    action_node,
                    AEGIS.resultRiskAssessment,
                    Literal(result_classification.risk_assessment, datatype=XSD.string),
                )
            )

        for category in result_classification.data_categories:
            graph.add(
                (
                    action_node,
                    AEGIS.resultDataCategories,
                    Literal(category, datatype=XSD.string),
                )
            )

        if result_content:
            graph.add(
                (
                    action_node,
                    AEGIS.resultContent,
                    Literal(result_content, datatype=XSD.string),
                )
            )

        return str(action_node), list(graph)

    def _base_decision_graph(self, action_node: URIRef, decision: GovernanceDecision) -> Graph:
        graph = Graph()
        graph.bind("aegis", AEGIS)

        graph.add((action_node, RDF.type, AEGIS.Action))
        for action_type in decision.action.action_types:
            graph.add((action_node, RDF.type, resolve_prefixed_iri(action_type)))

        graph.add((action_node, AEGIS.performedBy, Literal(decision.action.context.agent_name)))
        graph.add((action_node, AEGIS.toolName, Literal(decision.action.context.tool_name)))
        graph.add(
            (
                action_node,
                AEGIS.timestamp,
                Literal(decision.action.context.timestamp.isoformat(), datatype=XSD.dateTime),
            )
        )

        graph.add(
            (
                action_node,
                AEGIS.hasRiskLevel,
                resolve_prefixed_iri(decision.action.risk_level),
            )
        )
        graph.add(
            (
                action_node,
                AEGIS.hasUserContext,
                Literal(decision.action.context.user_id is not None, datatype=XSD.boolean),
            )
        )
        graph.add(
            (
                action_node,
                AEGIS.requiresHumanApproval,
                Literal(decision.action.context.has_human_approval, datatype=XSD.boolean),
            )
        )

        if decision.action.involves_amount is not None:
            graph.add(
                (
                    action_node,
                    AEGIS.involvesAmount,
                    Literal(decision.action.involves_amount, datatype=XSD.decimal),
                )
            )

        if decision.action.target_entity:
            graph.add(
                (
                    action_node,
                    AEGIS.targetEntity,
                    Literal(decision.action.target_entity, datatype=XSD.string),
                )
            )

        prompt = getattr(decision.action.context, "prompt", None)
        if prompt is not None:
            graph.add((action_node, AEGIS.requestPrompt, Literal(prompt)))

        apply_code_field_triples(
            action_node,
            graph,
            decision.action.action_types,
            decision.action.context.tool_args,
        )

        graph.add((action_node, AEGIS.hasDecision, AEGIS[decision.decision.value.capitalize()]))
        for violation in decision.violations:
            graph.add((action_node, AEGIS.violatesPolicy, Literal(violation)))

        graph.add(
            (
                action_node,
                AEGIS.toolArgs,
                Literal(json.dumps(decision.action.context.tool_args, default=str)),
            )
        )

        if decision.action.reasoning:
            graph.add(
                (
                    action_node,
                    AEGIS.classificationReasoning,
                    Literal(decision.action.reasoning),
                )
            )

        return graph
