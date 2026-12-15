"""Canonical constraint semantics shared by publication, preflight and selection.

The normalized form is extracted from the authoritative compiled shapes so that
legacy DSL requirements and explicit effect triggers retain their exact meaning.
Unsupported constructs are never silently approximated by the publication gate.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from threading import Lock
from time import monotonic

import z3
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD

from aegis.concepts import concepts_from_graph
from aegis.kernel.types import KernelError
from aegis.namespaces import AEGIS

SH = Namespace("http://www.w3.org/ns/shacl#")
SCHEMA_VERSION = 1
ONTOLOGY_PATH = Path(__file__).parents[1] / "ontology" / "governance.ttl"
_SOLVER_LOCK = Lock()


def serialized_solver(function):
    @wraps(function)
    def run(*args, **kwargs):
        if not _SOLVER_LOCK.acquire(timeout=10):
            raise ConstraintVerificationError(
                "verification_inconclusive", "Solver is busy", status=503
            )
        try:
            return function(*args, **kwargs)
        finally:
            _SOLVER_LOCK.release()

    return run


class ConstraintVerificationError(KernelError):
    def __init__(self, code, message, *, status=409, **details):
        super().__init__(status, message)
        self.diagnostic = {"code": code, "message": message, "retryable": status == 503, **details}


def unsupported(message):
    raise ConstraintVerificationError("unsupported_expression", message, status=422)


def vocabulary():
    graph = Graph().parse(ONTOLOGY_PATH, format="turtle")
    return graph, hashlib.sha256(ONTOLOGY_PATH.read_bytes()).hexdigest()


def normalize(graph: Graph) -> dict:
    """Lossless normalized expressions for the supported SHACL profile."""
    annotations = {
        RDF.type,
        SH.name,
        SH.description,
        SH.message,
        SH.severity,
        SH.targetClass,
        SH.targetSubjectsOf,
        AEGIS.ruleAction,
        AEGIS.describedConcept,
    }
    scalar = {
        SH.path,
        SH.datatype,
        SH.minCount,
        SH.maxCount,
        SH.hasValue,
        SH.minInclusive,
        SH.maxInclusive,
        SH.minExclusive,
        SH.maxExclusive,
        SH.pattern,
        SH.flags,
        AEGIS.limitCount,
        AEGIS.windowSeconds,
        AEGIS.windowValue,
        AEGIS.windowUnit,
        AEGIS.limitScope,
        AEGIS.limitTotalOf,
    }

    def value(term):
        if isinstance(term, Literal):
            python = term.toPython()
            return {
                "value": str(term) if not isinstance(python, (str, int, float, bool)) else python,
                "datatype": str(term.datatype or XSD.string),
            }
        return {"value": str(term), "datatype": "iri"}

    def node(subject, stack=()):
        if subject in stack:
            unsupported("Recursive shapes cannot be verified for activation")
        result = {}
        for pred, obj in graph.predicate_objects(subject):
            key = str(pred).removeprefix(str(SH)).removeprefix(str(AEGIS))
            if pred in {SH.property, SH.node, SH["not"], AEGIS.rateLimit}:
                result.setdefault(key, []).append(node(obj, (*stack, subject)))
            elif pred in {SH["and"], SH["or"], SH.xone}:
                result[key] = [node(member, (*stack, subject)) for member in graph.items(obj)]
            elif pred == SH["in"]:
                result[key] = [value(member) for member in graph.items(obj)]
            elif pred in scalar:
                result[key] = value(obj)
            elif pred in annotations:
                continue
            else:
                unsupported(f"Unsupported SHACL predicate: {pred}")
        result["effect"] = str(graph.value(subject, AEGIS.ruleAction) or "")
        result["message"] = str(graph.value(subject, SH.message) or "")
        return result

    roots = []
    for subject in sorted(graph.subjects(RDF.type, SH.NodeShape), key=str):
        classes = sorted(str(c) for c in graph.objects(subject, SH.targetClass))
        properties = sorted(str(p) for p in graph.objects(subject, SH.targetSubjectsOf))
        if not classes and not properties:
            continue
        roots.append(
            {
                "shape": str(subject),
                "classes": classes,
                "subjects_of": properties,
                "expression": node(subject),
            }
        )
    if not roots:
        unsupported("Constraint has no supported targets")
    _, digest = vocabulary()
    ir = {"schema_version": SCHEMA_VERSION, "vocabulary_version": digest, "roots": roots}
    concepts = sorted((c.public() for c in concepts_from_graph(graph)), key=lambda c: c["id"])
    if concepts:
        # What Jev is asked at runtime; the expressions only test each concept's id.
        ir["concepts"] = concepts
    return ir


def semantic_fingerprint(ir):
    def clean(value):
        if isinstance(value, dict):
            result = {
                k: clean(v)
                for k, v in sorted(value.items())
                if k not in {"shape", "message", "vocabulary_version", "platform", "legacy_shape"}
            }
            if "message" in value and not value.get("effect"):
                result["fallback_effect"] = (
                    "escalate" if "human approval" in value["message"].lower() else "deny"
                )
            return result
        if isinstance(value, list):
            return sorted((clean(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
        return value

    return hashlib.sha256(json.dumps(clean(ir), sort_keys=True).encode()).hexdigest()


def selector_metadata(ir):
    def conjunction(values):
        return False if False in values else None if None in values else True

    def no_output_conformance(expr):
        terms = []
        if "rateLimit" in expr:
            return None
        if "path" in expr:
            if "#result" not in expr["path"]["value"]:
                return None
            terms.append(not ("hasValue" in expr or expr.get("minCount", {}).get("value", 0) > 0))
        terms.extend(no_output_conformance(child) for child in expr.get("property", []))
        terms.extend(no_output_conformance(child) for child in expr.get("node", []))
        terms.extend(no_output_conformance(child) for child in expr.get("and", []))
        for child in expr.get("not", []):
            value = no_output_conformance(child)
            terms.append(None if value is None else not value)
        if "or" in expr or "xone" in expr:
            return None
        return conjunction(terms)

    selectors = {
        "roots": [
            {
                "classes": root["classes"],
                "subjects_of": root["subjects_of"],
                "phases": ["output"]
                if no_output_conformance(root["expression"]) is True
                else ["input", "output"],
            }
            for root in ir["roots"]
        ]
    }
    if ir.get("concepts"):
        # The runtime collects these from eligible rules before classifying the call.
        selectors["concepts"] = ir["concepts"]
    if ir.get("extractors"):
        # Where this rule's fields are read from a call; see aegis/extractors.py.
        selectors["extractors"] = ir["extractors"]
    return selectors


@dataclass(frozen=True)
class ConstraintArtifact:
    id: str
    name: str
    version: int
    ir: dict
    turtle: str = ""

    def reference(self):
        return {"id": self.id, "name": self.name, "version": self.version}


class FormulaContext:
    def __init__(self):
        self.ontology, _ = vocabulary()
        self.fields = {}
        self.field_types = {}
        self.counters = {}
        self.concepts = {}
        self.types = {
            str(cls): z3.Bool(f"type:{cls}") for cls in self.ontology.subjects(RDF.type, OWL.Class)
        }
        self.axioms = []
        for child, parent in self.ontology.subject_objects(RDFS.subClassOf):
            if str(child) in self.types and str(parent) in self.types:
                self.axioms.append(z3.Implies(self.types[str(child)], self.types[str(parent)]))
        self.axioms.append(self.types[str(AEGIS.Action)])
        self.phase = z3.Bool("output_phase")

    def related(self, left_ir, right_ir):
        """Whether two constraints target the same kind of action, or one contains the other."""

        def lineage(cls):
            return {str(c) for c in self.ontology.transitive_objects(URIRef(cls), RDFS.subClassOf)}

        left = {c for root in left_ir["roots"] for c in root["classes"]}
        right = {c for root in right_ir["roots"] for c in root["classes"]}
        return any(a in lineage(b) or b in lineage(a) for a in left for b in right)

    def field(self, path):
        if path not in self.fields:
            from aegis.compiler import DSL_PROPERTY_MAP, materialized_properties

            if path not in {
                str(AEGIS[DSL_PROPERTY_MAP[name].split(":", 1)[1]])
                for name in materialized_properties()
            }:
                unsupported(f"Property is not materialized by the runtime: {path}")
            datatype = self.ontology.value(URIRef(path), RDFS.range)
            if path == str(RDF.type):
                unsupported("Direct rdf:type property checks require a supported target")
            boolean_names = {
                "hasUserContext",
                "requiresHumanApproval",
                "resultContainsPII",
                "resultContainsPHI",
                "resultContainsCredentials",
            }
            integer_names = {"rowCount", "recipientCount"}
            local = path.rsplit("#", 1)[-1]
            if datatype == XSD.boolean or local in boolean_names:
                val = z3.Bool(f"value:{path}")
            elif (
                datatype in {XSD.integer, XSD.int, XSD.nonNegativeInteger}
                or local in integer_names
            ):
                val = z3.Int(f"value:{path}")
            elif datatype in {XSD.decimal, XSD.double, XSD.float}:
                val = z3.Real(f"value:{path}")
            else:
                val = z3.String(f"value:{path}")
            present = z3.Bool(f"present:{path}")
            self.fields[path] = (present, val)
            self.field_types[path] = (
                str(XSD.boolean)
                if z3.is_bool(val)
                else str(XSD.integer)
                if val.sort() == z3.IntSort()
                else str(XSD.decimal)
                if val.sort() == z3.RealSort()
                else "iri"
                if datatype and not str(datatype).startswith(str(XSD))
                else str(datatype or XSD.string)
            )
            for domain in self.ontology.objects(URIRef(path), RDFS.domain):
                if str(domain) in self.types:
                    self.axioms.append(z3.Implies(present, self.types[str(domain)]))
            if local in {
                "performedBy",
                "toolName",
                "toolArgsText",
                "timestamp",
                "hasRiskLevel",
                "hasUserContext",
                "requiresHumanApproval",
            }:
                self.axioms.append(present)
            if local in {"resultContainsPII", "resultContainsPHI", "resultContainsCredentials"}:
                self.axioms.append(present == self.phase)
            if local in {"resultDataCategories", "resultRiskAssessment"}:
                self.axioms.append(z3.Not(present))
        return self.fields[path]

    def target(self, root):
        terms = []
        for cls in root["classes"]:
            if cls not in self.types:
                unsupported(f"Unknown action class: {cls}")
            ancestors, pending = set(), [URIRef(cls)]
            while pending:
                parent = pending.pop()
                if parent in ancestors:
                    continue
                ancestors.add(parent)
                pending.extend(self.ontology.objects(parent, RDFS.subClassOf))
            if AEGIS.Action not in ancestors:
                unsupported(f"Constraint target must be an action category: {cls}")
            terms.append(self.types[cls])
        terms.extend(self.field(p)[0] for p in root["subjects_of"])
        return z3.Or(*terms)

    def literal(self, item, val):
        raw = item["value"]
        if z3.is_bool(val):
            if not isinstance(raw, bool):
                unsupported("Boolean property requires a boolean literal")
            return z3.BoolVal(raw)
        if z3.is_arith(val):
            if isinstance(raw, bool):
                unsupported("Numeric property requires a numeric literal")
            try:
                return z3.RealVal(str(raw)) if val.is_real() else z3.IntVal(str(raw))
            except z3.Z3Exception:
                unsupported("Numeric property requires a numeric literal")
        return z3.StringVal(str(raw))

    def same_term(self, path, item, val):
        # SHACL hasValue/in use RDF term equality, not numeric value coercion.
        actual = self.field_types[path]
        if actual != item["datatype"]:
            return z3.BoolVal(False)
        if val.sort() == z3.RealSort():
            unsupported(
                "Numeric RDF term equality requires lexical verification; use numeric bounds"
            )
        if actual == str(XSD.dateTime):
            unsupported("Datetime RDF term equality is outside the verified profile")
        return val == self.literal(item, val)

    def concept(self, expr):
        """A described concept is opaque: one boolean per concept id, judged by Jev."""
        if set(expr) - {"path", "minCount", "hasValue", "effect", "message"}:
            unsupported("A described concept can only be tested for a match")
        if "hasValue" not in expr:
            unsupported("A described concept test needs the concept id")
        identity = str(expr["hasValue"]["value"])
        if identity not in self.concepts:
            self.concepts[identity] = z3.Bool(f"concept:{identity}")
            # Concepts are judged with the request; result checks never see a match.
            self.axioms.append(z3.Implies(self.concepts[identity], z3.Not(self.phase)))
        return self.concepts[identity]

    def conforms(self, expr):
        terms = []
        if "path" in expr:
            if expr["path"]["value"] == str(AEGIS.matchesConcept):
                return self.concept(expr)
            if expr["path"]["value"] == str(RDF.type):
                # Every concrete request graph contains at least aegis:Action.
                if set(expr) - {"path", "minCount", "effect", "message"}:
                    unsupported("Only rdf:type existence checks are supported")
                return z3.BoolVal(expr.get("minCount", {}).get("value", 0) <= 1)
            present, val = self.field(expr["path"]["value"])
            if "datatype" in expr:
                path = URIRef(expr["path"]["value"])
                actual = self.ontology.value(path, RDFS.range)
                if actual is None:
                    unsupported(f"Unknown datatype for property: {path}")
                if str(actual) != expr["datatype"]["value"]:
                    terms.append(z3.Not(present))
            for count, relation in (
                ("minCount", lambda n: z3.If(present, 1, 0) >= n),
                ("maxCount", lambda n: z3.If(present, 1, 0) <= n),
            ):
                if count in expr:
                    terms.append(relation(expr[count]["value"]))
            if "hasValue" in expr:
                terms.append(
                    z3.And(present, self.same_term(expr["path"]["value"], expr["hasValue"], val))
                )
            if "in" in expr:
                terms.append(
                    z3.Implies(
                        present,
                        z3.Or(
                            *[self.same_term(expr["path"]["value"], i, val) for i in expr["in"]]
                        ),
                    )
                )
            for key, op in (
                ("minInclusive", lambda a, b: a >= b),
                ("maxInclusive", lambda a, b: a <= b),
                ("minExclusive", lambda a, b: a > b),
                ("maxExclusive", lambda a, b: a < b),
            ):
                if key in expr:
                    if not z3.is_arith(val):
                        unsupported(f"{key} requires numeric property")
                    terms.append(z3.Implies(present, op(val, self.literal(expr[key], val))))
            if "pattern" in expr:
                if self.field_types[expr["path"]["value"]] == str(XSD.dateTime):
                    unsupported("Datetime patterns require a calendar model before activation")
                from aegis.kernel.constraint_regex import regex_formula

                terms.append(
                    z3.Implies(
                        present,
                        regex_formula(
                            val,
                            str(expr["pattern"]["value"]),
                            str(expr.get("flags", {}).get("value", "")),
                        ),
                    )
                )
        terms.extend(self.conforms(child) for child in expr.get("property", []))
        terms.extend(self.conforms(child) for child in expr.get("node", []))
        terms.extend(z3.Not(self.conforms(child)) for child in expr.get("not", []))
        if "and" in expr:
            terms.append(z3.And(*[self.conforms(c) for c in expr["and"]]))
        if "or" in expr:
            terms.append(z3.Or(*[self.conforms(c) for c in expr["or"]]))
        if "xone" in expr:
            terms.append(z3.PbEq([(self.conforms(c), 1) for c in expr["xone"]], 1))
        # A rule's limit is checked by the runtime against its counter (see outcomes).
        return z3.And(*terms)

    def outcomes(self, ir):
        effects = {"deny": [], "escalate": []}
        fallback_denials = []
        for root in ir["roots"]:
            expr = root["expression"]
            target = self.target(root)
            # A rule with a limit takes effect on a call that matches its conditions once
            # earlier calls used up the limit. The counter is runtime context, keyed by
            # the rule's identity, so whether it is reached is free here.
            limited = z3.BoolVal(True)
            if expr.get("rateLimit"):
                reached = z3.Bool(f"limit-reached:{root['shape']}")
                self.counters[root["shape"]] = reached
                limited = z3.And(z3.Not(self.phase), reached)
            # A property violation is reported at its property shape; logical
            # constraints are reported at the owning shape by SHACL.
            units = list(expr.get("property", []))
            own = {k: v for k, v in expr.items() if k != "property"}
            if any(k not in {"effect", "message"} for k in own):
                units.append(own)
            for unit in units:
                explicit = unit.get("effect")
                effect = explicit or (
                    "escalate" if "human approval" in unit.get("message", "").lower() else "deny"
                )
                if effect not in effects:
                    unsupported(f"Unknown effect: {effect}")
                violation = z3.And(target, limited, z3.Not(self.conforms(unit)))
                if effect == "deny" and not explicit:
                    fallback_denials.append(violation)
                else:
                    effects[effect].append(violation)
        escalation = z3.Or(*effects["escalate"])
        denial = z3.Or(
            z3.Or(*effects["deny"]), z3.And(z3.Or(*fallback_denials), z3.Not(escalation))
        )
        return {"deny": denial, "escalate": z3.And(escalation, z3.Not(z3.Or(*effects["deny"])))}

    def witness(self, model):
        concepts = {
            identity: z3.is_true(model.eval(term, model_completion=True))
            for identity, term in self.concepts.items()
        }
        result = {
            "action_types": [
                name
                for name, term in self.types.items()
                if z3.is_true(model.eval(term, model_completion=True))
            ],
            "phase": "output" if z3.is_true(model.eval(self.phase)) else "input",
        }
        result["properties"] = {
            path: str(model.eval(val, model_completion=True))
            for path, (present, val) in self.fields.items()
            if z3.is_true(model.eval(present, model_completion=True))
        }
        if concepts:
            result["concepts"] = concepts
        if self.counters:
            result["limits_reached"] = {
                name: str(model.eval(term, model_completion=True))
                for name, term in self.counters.items()
            }
        return result


@serialized_solver
def check_registry(proposed: ConstraintArtifact, existing: list[ConstraintArtifact]) -> list[dict]:
    """Reject unverifiable, duplicate or unsatisfiable constraints; return effect overlaps.

    Each overlap names an existing constraint whose opposite effect (deny vs escalate)
    applies to some request the proposed constraint also matches. Deny decides those.
    """
    start = monotonic()

    def bounded_check(solver):
        remaining = 10 - (monotonic() - start)
        if remaining <= 0:
            raise ConstraintVerificationError(
                "verification_inconclusive", "Constraint validation timed out", status=503
            )
        solver.set(timeout=min(2000, max(1, int(remaining * 1000))))
        return solver.check()

    _, current_vocabulary = vocabulary()
    for artifact in [proposed, *existing]:
        if artifact.ir.get("vocabulary_version") != current_vocabulary:
            raise ConstraintVerificationError(
                "vocabulary_version_mismatch",
                "Recompile this constraint against the current reference vocabulary "
                "before activation",
                status=422,
                proposed=artifact.reference(),
            )
        if artifact.ir.get("schema_version") != SCHEMA_VERSION:
            unsupported("Constraint representation version requires recompilation")
    ctx = FormulaContext()
    overlaps = []
    proposed_effects = ctx.outcomes(proposed.ir)
    # Even a first constraint must be fully translatable.
    for other in existing:
        if other.id == proposed.id:
            continue
        other_effects = ctx.outcomes(other.ir)
        if semantic_fingerprint(proposed.ir) == semantic_fingerprint(other.ir):
            raise ConstraintVerificationError(
                "equivalent_constraint",
                f"'{other.name}' already provides the same behavior; "
                "assign that constraint instead",
                proposed=proposed.reference(),
                existing=other.reference(),
            )
        solver = z3.Solver()
        remaining = 10 - (monotonic() - start)
        if remaining <= 0:
            raise ConstraintVerificationError(
                "verification_inconclusive", "Constraint validation timed out", status=503
            )
        solver.set(timeout=min(2000, max(1, int(remaining * 1000))))
        solver.add(*ctx.axioms)
        # Deny takes precedence over escalate at evaluation time, so a request both rules
        # match has one outcome. Overlaps are reported for the author, not rejected.
        for proposed_effect, existing_effect in (("deny", "escalate"), ("escalate", "deny")):
            solver.push()
            solver.add(proposed_effects[proposed_effect], other_effects[existing_effect])
            if bounded_check(solver) == z3.sat:
                overlaps.append(
                    {
                        "existing": other.reference(),
                        "proposed_effect": proposed_effect,
                        "existing_effect": existing_effect,
                        "outcome": "deny",
                        "related": ctx.related(proposed.ir, other.ir),
                        "witness": ctx.witness(solver.model()),
                    }
                )
            solver.pop()
        solver.add(z3.Or(*[proposed_effects[k] != other_effects[k] for k in proposed_effects]))
        verdict = bounded_check(solver)
        if verdict == z3.unsat:
            raise ConstraintVerificationError(
                "equivalent_constraint",
                f"'{other.name}' already provides "
                "the same behavior; assign that constraint instead",
                proposed=proposed.reference(),
                existing=other.reference(),
            )
        if verdict == z3.unknown:
            raise ConstraintVerificationError(
                "verification_inconclusive", solver.reason_unknown(), status=503
            )
    # Validation-only shapes express requirements, not explicit rejection triggers.
    # Check jointly, including conflicts involving more than two requirements.
    requirement_groups = []
    for artifact in [proposed, *[a for a in existing if a.id != proposed.id]]:
        for root in artifact.ir["roots"]:
            expr = root["expression"]
            if expr.get("effect") or any(p.get("effect") for p in expr.get("property", [])):
                continue
            requirement_groups.append((artifact, ctx.target(root), ctx.conforms(expr)))
    if requirement_groups:
        solver = z3.Solver()
        solver.set(timeout=2000)
        solver.add(*ctx.axioms)
        solver.add(*[target for _, target, _ in requirement_groups])
        scope_verdict = bounded_check(solver)
        if scope_verdict == z3.sat:
            references = {}
            for index, (artifact, _, requirement) in enumerate(requirement_groups):
                label = z3.Bool(f"requirement:{index}")
                references[str(label)] = artifact.reference()
                solver.assert_and_track(requirement, label)
            verdict = bounded_check(solver)
            if verdict == z3.unsat:
                core = [references[str(label)] for label in solver.unsat_core()]
                if any(item["id"] == proposed.id for item in core):
                    raise ConstraintVerificationError(
                        "incompatible_requirements",
                        "Mandatory requirements cannot be satisfied together "
                        "in an overlapping context",
                        proposed=proposed.reference(),
                        conflicting=core,
                    )
            elif verdict == z3.unknown:
                raise ConstraintVerificationError(
                    "verification_inconclusive", solver.reason_unknown(), status=503
                )
        elif scope_verdict == z3.unknown:
            raise ConstraintVerificationError(
                "verification_inconclusive", solver.reason_unknown(), status=503
            )
    return overlaps


def builtin_artifacts():
    paths = [Path(__file__).parents[1] / "ontology" / "shapes.ttl"]
    paths += sorted((Path(__file__).parents[2] / "policies").rglob("*.ttl"))
    result = []
    for path in paths:
        graph = Graph().parse(path, format="turtle")
        for subject in graph.subjects(RDF.type, SH.NodeShape):
            if not (
                graph.value(subject, SH.targetClass) or graph.value(subject, SH.targetSubjectsOf)
            ):
                continue
            subgraph = shape_closure(graph, [subject])
            result.append(
                ConstraintArtifact(
                    str(subject),
                    str(graph.value(subject, SH.name) or subject),
                    1,
                    normalize(subgraph),
                    subgraph.serialize(format="turtle"),
                )
            )
    return result


def shape_closure(graph, roots):
    """Include referenced helper shapes and RDF lists without their global targets."""
    result, visited = Graph(), set()
    pending = list(roots)
    while pending:
        subject = pending.pop()
        if subject in visited:
            continue
        visited.add(subject)
        for triple in graph.triples((subject, None, None)):
            result.add(triple)
            obj = triple[2]
            if not isinstance(obj, Literal) and any(graph.triples((obj, None, None))):
                pending.append(obj)
    return result
