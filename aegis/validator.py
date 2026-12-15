"""SHACL-based policy validator.

Converts LLM-classified actions into RDF data graphs, then validates them
against SHACL constraint shapes.  Because ``pyshacl`` runs with
``inference="rdfs"``, sub-class reasoning works automatically --
``aegis:MoneyTransfer`` inherits constraints from ``aegis:FinancialAction``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from uuid import UUID

from pyshacl import validate as shacl_validate
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD

from aegis.compiler import DSL_PROPERTY_MAP
from aegis.concepts import (
    ConceptJudgement,
    DescribedConcept,
    concept_from_payload,
    concepts_from_graph,
    matched_concept_triples,
)
from aegis.extractors import ExtractorSpec, spec_for
from aegis.namespaces import AEGIS, resolve_prefixed_iri
from aegis.rule_counters import MemoryRuleCounters, RuleCounters
from aegis.storage.graphs import (
    AEGIS_ONTOLOGY_GRAPH,
    AEGIS_SHAPES_GRAPH,
    TENANT_ONTOLOGY_GRAPH,
    TENANT_SHAPES_GRAPH,
)
from aegis.storage.protocol import StorageBackend
from aegis.tool_code_inference import apply_code_field_triples, infer_code_facts
from aegis.types import (
    ClassifiedAction,
    DecisionVerdict,
    EvaluationPhase,
    GovernanceDecision,
    ResultClassification,
)

logger = logging.getLogger(__name__)

SH = Namespace("http://www.w3.org/ns/shacl#")
_ROW_COUNT_KEYS = (
    "row_count",
    "rows",
    "requested_rows",
    "requested_row_count",
    "returned_rows",
    "returned_row_count",
    "limit",
    "max_results",
)


class SHACLValidator:
    """Validates classified actions against SHACL governance shapes."""

    def __init__(
        self,
        storage_backend: StorageBackend,
        tenant_id: UUID,
        counters: RuleCounters | None = None,
    ):
        self.storage_backend = storage_backend
        self.tenant_id = tenant_id
        self.counters = counters or MemoryRuleCounters()
        self._ontology_graph = Graph()
        self._base_shapes_graph = Graph()
        self._runtime_shapes_graph = Graph()
        self._tenant_shapes_graph = Graph()
        self._shapes_graph = Graph()
        self._loaded = False
        # Constraint selection swaps the shapes graph per request, so one tenant's validations
        # run one at a time; SHACL itself runs off the event loop so other work keeps moving.
        self._validation_lock = asyncio.Lock()
        self._extractors: tuple[tuple, ExtractorSpec] | None = None

    async def load(self) -> None:
        """Load tenant ontology and shapes graphs from the storage backend."""
        if self._loaded:
            return

        ontology_graph = Graph()
        ontology_graph += await self.storage_backend.load_graph(
            self.tenant_id,
            AEGIS_ONTOLOGY_GRAPH,
        )
        ontology_graph += await self.storage_backend.load_graph(
            self.tenant_id,
            TENANT_ONTOLOGY_GRAPH,
        )

        self._ontology_graph = ontology_graph
        self._base_shapes_graph = await self.storage_backend.load_graph(
            self.tenant_id,
            AEGIS_SHAPES_GRAPH,
        )
        self._tenant_shapes_graph = await self.storage_backend.load_graph(
            self.tenant_id,
            TENANT_SHAPES_GRAPH,
        )
        self._loaded = True
        self._rebuild_shapes_graph()

    def replace_runtime_shapes(self, turtle: str) -> None:
        """Replace hot-loaded runtime SHACL shapes while preserving built-ins."""
        runtime_graph = Graph()
        if turtle.strip():
            runtime_graph.parse(data=turtle, format="turtle")
        self._runtime_shapes_graph = runtime_graph
        self._rebuild_shapes_graph()

    def _rebuild_shapes_graph(self) -> None:
        shapes_graph = Graph()
        shapes_graph.bind("aegis", AEGIS)
        shapes_graph.bind("sh", SH)
        shapes_graph += self._base_shapes_graph
        shapes_graph += self._tenant_shapes_graph
        shapes_graph += self._runtime_shapes_graph
        self._shapes_graph = shapes_graph
        self._normalize_shape_strings()

    def _normalize_shape_strings(self) -> None:
        """Align RDF 1.1 plain strings with typed strings in action graphs.

        RDFLib distinguishes the two representations during SHACL hasValue/in
        checks, while the registry normalizer treats both as xsd:string.
        Normalize the validation copy, preserving immutable stored artifacts.
        """
        for subject, predicate, value in list(self._shapes_graph):
            if isinstance(value, Literal) and value.datatype is None and value.language is None:
                self._shapes_graph.remove((subject, predicate, value))
                self._shapes_graph.add(
                    (subject, predicate, Literal(str(value), datatype=XSD.string))
                )

    # ------------------------------------------------------------------
    # RDF graph builder
    # ------------------------------------------------------------------

    def _build_action_graph(
        self,
        classified: ClassifiedAction,
        concepts: dict[str, ConceptJudgement] | None = None,
    ) -> Graph:
        """Convert a classified action into an RDF data graph for SHACL validation."""
        g = Graph()
        g.bind("aegis", AEGIS)

        node = BNode()

        g.add((node, RDF.type, AEGIS.Action))
        for action_type in classified.action_types:
            g.add((node, RDF.type, resolve_prefixed_iri(action_type)))

        g.add(
            (
                node,
                AEGIS.performedBy,
                Literal(classified.context.agent_name, datatype=XSD.string),
            )
        )
        g.add(
            (
                node,
                AEGIS.toolName,
                Literal(classified.context.tool_name, datatype=XSD.string),
            )
        )
        g.add(
            (
                node,
                AEGIS.toolArgsText,
                Literal(_tool_args_text(classified.context.tool_args), datatype=XSD.string),
            )
        )
        g.add(
            (
                node,
                AEGIS.timestamp,
                Literal(classified.context.timestamp.isoformat(), datatype=XSD.dateTime),
            )
        )

        risk_uri = resolve_prefixed_iri(classified.risk_level)
        g.add((node, AEGIS.hasRiskLevel, risk_uri))

        if classified.involves_amount is not None:
            g.add(
                (
                    node,
                    AEGIS.involvesAmount,
                    Literal(classified.involves_amount, datatype=XSD.decimal),
                )
            )

        has_user = classified.context.user_id is not None
        g.add(
            (
                node,
                AEGIS.hasUserContext,
                Literal(has_user, datatype=XSD.boolean),
            )
        )

        g.add(
            (
                node,
                AEGIS.requiresHumanApproval,
                Literal(classified.context.has_human_approval, datatype=XSD.boolean),
            )
        )

        if classified.target_entity:
            g.add(
                (
                    node,
                    AEGIS.targetEntity,
                    Literal(classified.target_entity, datatype=XSD.string),
                )
            )

        apply_code_field_triples(
            node, g, classified.action_types, classified.context.tool_args, self.extractor_spec()
        )
        if concepts:
            matched_concept_triples(g, node, concepts)

        return g

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    async def _run_shacl(self, data_graph: Graph) -> tuple[bool, Graph]:
        conforms, results_graph, _results_text = await asyncio.to_thread(
            shacl_validate,
            data_graph,
            shacl_graph=self._shapes_graph,
            ont_graph=self._ontology_graph,
            inference="rdfs",
            abort_on_first=False,
        )
        return conforms, results_graph

    async def validate_action(self, classified: ClassifiedAction) -> GovernanceDecision:
        """Validate a classified action against SHACL shapes.

        Returns a ``GovernanceDecision`` with any violations and the resulting
        allow / deny / escalate verdict.
        """
        decision, _selection = await self.validate_action_with_selection(classified)
        return decision

    def extractor_spec(self) -> ExtractorSpec:
        """The built-in field extractors plus those stored with the rules that may apply."""
        manifest = getattr(self, "constraint_manifest", None) or []
        key = tuple((item.get("rule_id"), item.get("version")) for item in manifest)
        if self._extractors is None or self._extractors[0] != key:
            additions = [(item.get("normalized") or {}).get("extractors") for item in manifest]
            try:
                spec = spec_for(additions)
            except ValueError:
                logger.exception("Ignoring rules' stored field extractors that don't validate")
                spec = spec_for([])
            self._extractors = (key, spec)
        return self._extractors[1]

    def described_concepts(self) -> dict[str, tuple[DescribedConcept, list[str]]]:
        """Described concepts of every rule that may apply, with the rules naming each.

        Collected before classification, so Jev is asked about them in the same request.
        Registry manifests carry them in their selectors; other shapes in annotations.
        """
        found: dict[str, tuple[DescribedConcept, list[str]]] = {}
        for item in getattr(self, "constraint_manifest", None) or []:
            for payload in (item.get("normalized") or {}).get("concepts") or []:
                concept = concept_from_payload(payload)
                if concept is not None:
                    found.setdefault(concept.id, (concept, []))[1].append(str(item.get("name")))
        for shape, _, node in self._shapes_graph.triples((None, AEGIS.describedConcept, None)):
            for concept in concepts_from_graph(_concept_subgraph(self._shapes_graph, shape, node)):
                name = str(self._shapes_graph.value(shape, SH.name) or shape)
                rules = found.setdefault(concept.id, (concept, []))[1]
                if name not in rules:
                    rules.append(name)
        return found

    async def validate_action_with_selection(
        self,
        classified: ClassifiedAction,
        concepts: dict[str, ConceptJudgement] | None = None,
    ) -> tuple[GovernanceDecision, dict]:
        """Like :meth:`validate_action`, also returning this request's constraint selection."""
        await self.load()
        data_graph = self._build_action_graph(classified, concepts)
        selection: dict = {}
        async with self._validation_lock:
            if hasattr(self, "select_constraints"):
                selection = await self.select_constraints(classified, data_graph, "input")
            conforms, results_graph = await self._run_shacl(data_graph)
            # Rules see one value of a field at a time, so a call touching several files
            # or pushing several branches is also checked for each other value.
            facts = infer_code_facts(
                classified.action_types, classified.context.tool_args, self.extractor_spec()
            )
            for key, values in facts.values.items():
                for value in values[1:]:
                    value_conforms, value_results = await self._run_shacl(
                        _with_field_value(data_graph, getattr(AEGIS, key), value)
                    )
                    if not value_conforms:
                        conforms = False
                        results_graph += value_results
            undetermined = self._undetermined_rules(classified, facts.unknown, results_graph)
            counted, uncounted = await self._apply_limits(classified, data_graph, results_graph)
            undetermined = sorted({*undetermined, *uncounted})
            conforms = not any(results_graph.subjects(RDF.type, SH.ValidationResult))

        violations, violated_shapes, rule_actions = self._collect_validation_results(
            conforms,
            results_graph,
        )
        violations = list(dict.fromkeys(violations))
        decision = self._decide(conforms, violations, rule_actions)
        conforms, violations, violated_shapes, decision = self._settle_reviews(
            classified, results_graph, conforms, violations, violated_shapes, decision
        )
        # A person who approved the call saw it whole, which settles what Aegis couldn't.
        if (
            undetermined
            and decision != DecisionVerdict.DENY
            and not classified.context.has_human_approval
        ):
            conforms, decision = False, DecisionVerdict.ESCALATE
            for shape, message in undetermined:
                violations.append(message)
                if shape not in violated_shapes:
                    violated_shapes.append(shape)
        if decision == DecisionVerdict.ALLOW:
            for key, value, window_seconds in counted:
                await self.counters.add(key, value, window_seconds)

        return (
            GovernanceDecision(
                action=classified,
                allowed=conforms,
                violations=violations,
                violated_shapes=violated_shapes,
                decision=decision,
            ),
            selection,
        )

    async def validate_result(
        self,
        classified: ClassifiedAction,
        result_classification: ResultClassification,
        result_metadata: dict | None = None,
    ) -> GovernanceDecision:
        """Validate a tool result against output-specific SHACL shapes.

        Builds the same base action graph as :meth:`validate_action` then
        layers the result-classification boolean triples on top so that
        output-eval shapes (``ResultCredentialLeakShape``, etc.) fire.
        """
        decision, _selection = await self.validate_result_with_selection(
            classified, result_classification, result_metadata
        )
        return decision

    async def validate_result_with_selection(
        self,
        classified: ClassifiedAction,
        result_classification: ResultClassification,
        result_metadata: dict | None = None,
    ) -> tuple[GovernanceDecision, dict]:
        """Like :meth:`validate_result`, also returning this request's constraint selection."""
        await self.load()
        data_graph = self._build_action_graph(classified)

        node = next(data_graph.subjects(RDF.type, AEGIS.Action))

        data_graph.add(
            (
                node,
                AEGIS.resultContainsPII,
                Literal(result_classification.contains_pii, datatype=XSD.boolean),
            )
        )
        data_graph.add(
            (
                node,
                AEGIS.resultContainsPHI,
                Literal(result_classification.contains_phi, datatype=XSD.boolean),
            )
        )
        data_graph.add(
            (
                node,
                AEGIS.resultContainsCredentials,
                Literal(result_classification.contains_credentials, datatype=XSD.boolean),
            )
        )
        row_count = _infer_row_count(result_metadata or {})
        if row_count is not None:
            data_graph.set((node, AEGIS.rowCount, Literal(row_count, datatype=XSD.integer)))

        selection: dict = {}
        async with self._validation_lock:
            if hasattr(self, "select_constraints"):
                selection = await self.select_constraints(classified, data_graph, "output")
            conforms, results_graph = await self._run_shacl(data_graph)

        violations, violated_shapes, rule_actions = self._collect_validation_results(
            conforms,
            results_graph,
        )
        decision = self._decide(conforms, violations, rule_actions)
        conforms, violations, violated_shapes, decision = self._settle_reviews(
            classified, results_graph, conforms, violations, violated_shapes, decision
        )

        return (
            GovernanceDecision(
                action=classified,
                allowed=conforms,
                violations=violations,
                violated_shapes=violated_shapes,
                decision=decision,
                evaluation_phase=EvaluationPhase.OUTPUT,
                result_classification=result_classification,
            ),
            selection,
        )

    def _collect_validation_results(
        self,
        conforms: bool,
        results_graph: Graph,
    ) -> tuple[list[str], list[str], list[DecisionVerdict]]:
        violations: list[str] = []
        violated_shapes: list[str] = []
        rule_actions: list[DecisionVerdict] = []

        if conforms:
            return violations, violated_shapes, rule_actions

        for result in results_graph.subjects(RDF.type, SH.ValidationResult):
            source_shape = results_graph.value(result, SH.sourceShape)
            msg = self._violation_message(results_graph, result, source_shape)
            shape = str(source_shape or "")

            violations.append(msg)
            if shape and shape not in violated_shapes:
                violated_shapes.append(shape)

            action = self._rule_action_for_shape(source_shape)
            if action is not None and action not in rule_actions:
                rule_actions.append(action)

        return violations, violated_shapes, rule_actions

    def _settle_reviews(
        self, classified, results_graph, conforms, violations, violated_shapes, decision
    ):
        """A block among the reviews wins, so confirming can't make the call allowed; and
        a call a person approved satisfies every rule that only asked for review."""
        if decision == DecisionVerdict.ESCALATE and not self._only_reviews(results_graph):
            decision = DecisionVerdict.DENY
        if decision == DecisionVerdict.ESCALATE and classified.context.has_human_approval:
            return True, [], [], DecisionVerdict.ALLOW
        return conforms, violations, violated_shapes, decision

    def _only_reviews(self, results_graph: Graph) -> bool:
        """True when every violation comes from a rule that asks for review (escalate)."""
        results = list(results_graph.subjects(RDF.type, SH.ValidationResult))
        return bool(results) and all(
            self._rule_action_for_shape(results_graph.value(result, SH.sourceShape))
            == DecisionVerdict.ESCALATE
            or "human approval"
            in self._violation_message(
                results_graph, result, results_graph.value(result, SH.sourceShape)
            ).lower()
            for result in results
        )

    def _undetermined_rules(
        self, classified: ClassifiedAction, unknown: set[str], results_graph: Graph
    ) -> list[tuple[str, str]]:
        """Rules that apply to this call but check a field whose value can't be told.

        SHACL reads a missing value as "doesn't match", so a rule blocking pushes to
        main would let through a push whose branch is unknown. Those rules are held for
        a person to confirm instead, with a message naming the field.
        """
        if not unknown:
            return []
        fired = {str(s) for s in results_graph.objects(None, SH.sourceShape)}
        types = [resolve_prefixed_iri(t) for t in classified.action_types]
        predicates = {getattr(AEGIS, key): key for key in unknown}
        found = []
        for shape in set(self._shapes_graph.subjects(SH.targetClass, None)):
            if str(shape) in fired or not isinstance(shape, URIRef):
                continue
            targets = self._shapes_graph.objects(shape, SH.targetClass)
            if not any(self._is_type_or_subclass(t, c) for c in targets for t in types):
                continue
            missing = [
                predicates[p] for p in _checked_paths(self._shapes_graph, shape) if p in predicates
            ]
            if not missing:
                continue
            name = str(self._shapes_graph.value(shape, SH.name) or _local(shape))
            fields = " or ".join(_field_label(key) for key in sorted(set(missing)))
            found.append(
                (
                    str(shape),
                    f'Rule "{name}" checks the {fields} of this call, which Aegis could not '
                    "determine, so a person has to confirm it.",
                )
            )
        return sorted(found)

    def _violation_message(self, results_graph: Graph, result, source_shape) -> str:
        """The rule's own words: its message, else its description, else its name.

        Shapes built with ``sh:not`` (the secret-file rule) carry no ``sh:message``, and
        pyshacl's default then dumps the whole action node, which assistants show people.
        """
        if results_graph.value(result, AEGIS.limitReached) is not None:
            return str(results_graph.value(result, SH.resultMessage))
        if source_shape is not None:
            for predicate in (SH.message, SH.description, SH.name):
                value = self._shapes_graph.value(source_shape, predicate)
                if value is not None and str(value).strip():
                    if predicate == SH.message:
                        break  # pyshacl already put it in the result message
                    return str(value)
        return str(results_graph.value(result, SH.resultMessage) or "Unknown violation")

    async def _apply_limits(
        self, classified: ClassifiedAction, data_graph: Graph, results_graph: Graph
    ) -> tuple[list[tuple[str, float, int]], list[tuple[str, str]]]:
        """Settle the rules with a limit that this call matches.

        SHACL reports such a rule whenever a call matches its conditions; that alone is
        not a violation. Each report is taken out, and put back as one when earlier calls
        used up the rule's limit, with the rule's own effect. Returns what the call adds
        to each counter if it goes ahead, and the rules whose total can't be added to
        because the call's value is unknown (held for a person).
        """
        counted: list[tuple[str, float, int]] = []
        uncounted: list[tuple[str, str]] = []
        shapes = {
            shape
            for shape in results_graph.objects(None, SH.sourceShape)
            if self._shapes_graph.value(shape, AEGIS.rateLimit) is not None
        }
        report = next(results_graph.subjects(RDF.type, SH.ValidationReport), None)
        action = next(data_graph.subjects(RDF.type, AEGIS.Action), None)
        for shape in sorted(shapes, key=str):
            for result in list(results_graph.subjects(SH.sourceShape, shape)):
                results_graph.remove((result, None, None))
                results_graph.remove((None, SH.result, result))
            limit = _limit(self._shapes_graph, self._shapes_graph.value(shape, AEGIS.rateLimit))
            name = str(self._shapes_graph.value(shape, SH.name) or _local(shape))
            value = 1.0
            if limit.total_of is not None:
                found = data_graph.value(action, limit.total_of)
                if found is None:
                    label = _field_label(_local(limit.total_of))
                    uncounted.append(
                        (
                            str(shape),
                            f'Rule "{name}" adds up the {label} of each call, which Aegis '
                            "could not determine, so a person has to confirm it.",
                        )
                    )
                    continue
                value = float(found.toPython())
            key = f"{_stable(shape)}:{limit.scope}:{_subject(classified, limit.scope)}"
            used = await self.counters.total(key, limit.window_seconds)
            if used + value <= limit.amount:
                counted.append((key, value, limit.window_seconds))
                continue
            result = BNode()
            results_graph.add((result, RDF.type, SH.ValidationResult))
            results_graph.add((result, SH.sourceShape, shape))
            results_graph.add((result, AEGIS.limitReached, Literal(True)))
            reason = self._shapes_graph.value(shape, SH.message)
            results_graph.add(
                (result, SH.resultMessage, Literal(f"{reason or name}: {limit.describe()}"))
            )
            if report is not None:
                results_graph.add((report, SH.result, result))
        return counted, uncounted

    def _is_type_or_subclass(self, action_type: URIRef, target_class: URIRef) -> bool:
        if action_type == target_class:
            return True

        pending = [action_type]
        seen: set[URIRef] = set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)

            for parent in self._ontology_graph.objects(current, RDFS.subClassOf):
                if parent == target_class:
                    return True
                if isinstance(parent, URIRef):
                    pending.append(parent)
        return False

    def _rule_action_for_shape(self, source_shape: object | None) -> DecisionVerdict | None:
        if source_shape is None:
            return None
        action = self._shapes_graph.value(source_shape, AEGIS.ruleAction)
        if action is None:
            return None
        if str(action) == DecisionVerdict.DENY:
            return DecisionVerdict.DENY
        if str(action) == DecisionVerdict.ESCALATE:
            return DecisionVerdict.ESCALATE
        return None

    @staticmethod
    def _decide(
        conforms: bool,
        violations: list[str],
        rule_actions: list[DecisionVerdict] | None = None,
    ) -> DecisionVerdict:
        if conforms:
            return DecisionVerdict.ALLOW
        rule_actions = rule_actions or []
        if DecisionVerdict.DENY in rule_actions:
            return DecisionVerdict.DENY
        if DecisionVerdict.ESCALATE in rule_actions:
            return DecisionVerdict.ESCALATE
        if any("human approval" in v.lower() for v in violations):
            return DecisionVerdict.ESCALATE
        return DecisionVerdict.DENY


def _concept_subgraph(graph: Graph, shape, node) -> Graph:
    subgraph = Graph()
    subgraph.add((shape, AEGIS.describedConcept, node))
    subgraph += graph.triples((node, None, None))
    return subgraph


def _with_field_value(data_graph: Graph, predicate: URIRef, value: str) -> Graph:
    """A copy of the action graph whose ``predicate`` holds ``value`` instead."""
    graph = Graph()
    graph.bind("aegis", AEGIS)
    for triple in data_graph:
        if triple[1] != predicate:
            graph.add(triple)
    for node in data_graph.subjects(predicate, None):
        graph.add((node, predicate, Literal(value, datatype=XSD.string)))
    return graph


# Structure a shape's conditions are nested in; not sh:targetClass or a rule's metadata.
_SHAPE_LINKS = (SH["not"], SH["and"], SH["or"], SH.xone, SH.node, SH.property, RDF.first, RDF.rest)


def _checked_paths(shapes: Graph, shape) -> set:
    """Every ``sh:path`` a shape checks, through its nested and named inner shapes."""
    paths, seen, pending = set(), set(), [shape]
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        paths.update(shapes.objects(node, SH.path))
        for link in _SHAPE_LINKS:
            pending.extend(shapes.objects(node, link))
    return paths


_FIELD_NAMES = {v.split(":", 1)[-1]: k for k, v in DSL_PROPERTY_MAP.items()}


def _field_label(key: str) -> str:
    return _FIELD_NAMES.get(key, key)


@dataclass(frozen=True)
class _Limit:
    amount: float
    window_seconds: int
    window_value: int
    window_unit: str
    scope: str
    total_of: URIRef | None

    def describe(self) -> str:
        unit = self.window_unit + ("" if self.window_value == 1 else "s")
        what = (
            f"a total {_field_label(_local(self.total_of))} of {self.amount:g}"
            if self.total_of is not None
            else f"{self.amount:g} calls"
        )
        per = {"user": " per person", "organization": " for the organization"}
        return (
            f"the limit of {what} per {self.window_value} {unit}"
            f"{per.get(self.scope, ' per agent')} is used up."
        )


def _limit(shapes: Graph, node) -> _Limit:
    def number(predicate):
        value = shapes.value(node, predicate)
        return value.toPython() if value is not None else None

    total_of = shapes.value(node, AEGIS.limitTotalOf)
    return _Limit(
        amount=float(number(AEGIS.limitCount)),
        window_seconds=int(number(AEGIS.windowSeconds)),
        window_value=int(number(AEGIS.windowValue) or 1),
        window_unit=str(number(AEGIS.windowUnit) or "second"),
        scope=str(number(AEGIS.limitScope) or "agent"),
        total_of=total_of if isinstance(total_of, URIRef) else None,
    )


def _stable(shape) -> str:
    """A rule's identity across its versions, so editing it keeps its counters."""
    return re.sub(r":v[0-9]+:", ":", str(shape))


def _subject(classified: ClassifiedAction, scope: str) -> str:
    if scope == "organization":
        return "*"
    if scope == "user":
        return classified.context.user_id or "(nobody signed in)"
    return classified.context.agent_name


def _local(uri) -> str:
    return re.split(r"[#/:]", str(uri))[-1]


def _infer_row_count(values: dict | None) -> int | None:
    if not values:
        return None
    for key in _ROW_COUNT_KEYS:
        count = _coerce_row_count(values.get(key))
        if count is not None:
            return count
    return None


def _tool_args_text(values: dict | None) -> str:
    if not values:
        return ""
    try:
        return json.dumps(values, sort_keys=True, default=str, separators=(", ", ": "))
    except TypeError:
        return str(values)


def _coerce_row_count(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer():
        return int(value) if value >= 0 else None
    if isinstance(value, str):
        stripped = value.strip().replace(",", "")
        if stripped.isdigit():
            return int(stripped)
    return None
