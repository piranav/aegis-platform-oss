"""Compiler for the Aegis human-readable policy DSL."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Any
from typing import Literal as TypingLiteral

from rdflib import Graph, Namespace, URIRef
from rdflib import Literal as RDFLiteral
from rdflib.namespace import OWL, RDF

from aegis.concepts import (
    BUILTIN_CONCEPTS,
    CONCEPT_PROPERTY,
    DescribedConcept,
    concepts_from_graph,
    make_concept,
)
from aegis.namespaces import AEGIS, to_prefixed

SH = Namespace("http://www.w3.org/ns/shacl#")
RDF_NS = Namespace("http://www.w3.org/1999/02/22-rdf-syntax-ns#")

DSL_PROPERTY_MAP: dict[str, str] = {
    "amount": "aegis:involvesAmount",
    "agent": "aegis:performedBy",
    "user_context": "aegis:hasUserContext",
    "human_approval": "aegis:requiresHumanApproval",
    "risk_level": "aegis:hasRiskLevel",
    "tool_name": "aegis:toolName",
    "tool_args_text": "aegis:toolArgsText",
    "target_entity": "aegis:targetEntity",
    "timestamp": "aegis:timestamp",
    "path": "aegis:targetPath",
    "target_branch": "aegis:targetBranch",
    "command": "aegis:commandString",
    "recipients": "aegis:recipientCount",
    "row_count": "aegis:rowCount",
    "result_contains_pii": "aegis:resultContainsPII",
    "result_contains_phi": "aegis:resultContainsPHI",
    "result_contains_credentials": "aegis:resultContainsCredentials",
    "result_data_categories": "aegis:resultDataCategories",
    "result_risk_assessment": "aegis:resultRiskAssessment",
    # Written by described concepts only, never in a where clause; see aegis/concepts.py.
    "described_concept": CONCEPT_PROPERTY,
}
RESERVED_PROPERTIES = {"described_concept"}
# Properties the runtime writes itself: from the request, the classifier, approval, or a
# tool's result. Every other property must be read by an extractor (aegis.extractors), or
# publication refuses it: a rule on a property nothing writes could never match.
RUNTIME_PROPERTIES = {
    "amount",
    "agent",
    "user_context",
    "human_approval",
    "risk_level",
    "tool_name",
    "tool_args_text",
    "target_entity",
    "timestamp",
    "command",
    "result_contains_pii",
    "result_contains_phi",
    "result_contains_credentials",
    "result_data_categories",
    "result_risk_assessment",
    "described_concept",
}


def materialized_properties() -> set[str]:
    """DSL properties some call can carry a value for."""
    from aegis.extractors import FIELDS

    return RUNTIME_PROPERTIES | set(FIELDS)


ScalarValue = str | int | float | bool
WhereValue = ScalarValue | list[ScalarValue]
WhereOp = TypingLiteral[">", "=", "matches", "in"]
ThenAction = TypingLiteral["deny", "escalate"]
WindowUnit = TypingLiteral["second", "minute", "hour", "day"]
LimitScope = TypingLiteral["agent", "user", "organization"]
ConceptKind = TypingLiteral[
    "tool",
    "agent",
    "operation",
    "target_entity",
    "path",
    "command",
    "data_category",
    "tool_args_text",
    "described",
]
CONCEPT_KINDS = {
    "tool",
    "agent",
    "operation",
    "target_entity",
    "path",
    "command",
    "data_category",
    "tool_args_text",
    "described",
}

WINDOW_SECONDS: dict[WindowUnit, int] = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
}


class DSLParseError(ValueError):
    """Raised when Aegis DSL text is malformed or unsupported."""


@dataclass(frozen=True)
class WhereClause:
    prop: str
    op: WhereOp
    value: WhereValue


@dataclass(frozen=True)
class RateLimitClause:
    """``limit 5 per 1 hour``: at most 5 calls matching the rule per hour. ``by user`` or
    ``by organization`` counts per person or for everyone instead of per agent; a numeric
    field before ``per`` (``limit 50000 amount per 1 day``) adds that field up instead
    of counting calls."""

    limit: int | float
    window_value: int
    window_unit: WindowUnit
    scope: LimitScope = "agent"
    total_of: str | None = None

    @property
    def window_seconds(self) -> int:
        return self.window_value * WINDOW_SECONDS[self.window_unit]


@dataclass(frozen=True)
class ConceptAST:
    label: str
    kind: ConceptKind
    matches: list[WhereClause] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    # kind described: what Jev is asked about, and what does not count.
    description: str = ""
    excludes: str = ""

    @property
    def described(self) -> DescribedConcept | None:
        if self.kind != "described":
            return None
        builtin = BUILTIN_CONCEPTS.get(self.label)
        if builtin is not None and (builtin.description, builtin.excludes) == (
            self.description,
            self.excludes,
        ):
            return builtin
        return make_concept(self.label, self.description, self.excludes)


def described_concept_ast(concept: DescribedConcept) -> ConceptAST:
    return ConceptAST(
        label=concept.label,
        kind="described",
        matches=[WhereClause("described_concept", "=", concept.id)],
        description=concept.description,
        excludes=concept.excludes,
    )


@dataclass
class PolicyAST:
    name: str
    when: list[str] = field(default_factory=list)
    where: list[WhereClause] = field(default_factory=list)
    concept_refs: list[str] = field(default_factory=list)
    concepts: dict[str, ConceptAST] = field(default_factory=dict)
    require: list[str] = field(default_factory=list)
    rate_limit: RateLimitClause | None = None
    then: ThenAction | None = None
    reason: str | None = None
    dsl_text: str = ""

    @property
    def shape_name(self) -> str:
        return f"aegis:{_pascal_case(self.name)}Shape"


@dataclass(frozen=True)
class _Line:
    number: int
    keyword: str
    body: str


def parse_dsl(dsl: str, tenant_concepts: list[dict[str, Any]] | None = None) -> list[PolicyAST]:
    """Parse one or more strict-v1 Aegis DSL policy blocks."""
    # Canonical declaration, with the original spelling retained for SDK compatibility.
    dsl = re.sub(r"(?m)^(\s*)constraint(?=\s+\")", r"\1policy", dsl)
    lines = _tokenize_lines(dsl)
    if not lines:
        return []

    parser = _Parser(lines, dsl, tenant_concepts=tenant_concepts or [])
    return parser.parse()


def compile_dsl(dsl: str, tenant_concepts: list[dict[str, Any]] | None = None) -> str:
    """Compile Aegis DSL into SHACL Turtle."""
    return compile_policies(parse_dsl(dsl, tenant_concepts=tenant_concepts))


def compile_policies(policies: list[PolicyAST]) -> str:
    """Compile parsed policies into one combined Turtle document."""
    if not policies:
        return _prefixes()

    blocks = [_emit_policy(policy) for policy in policies]
    return _prefixes() + "\n" + "\n\n".join(blocks) + "\n"


def decompile_shacl(turtle: str) -> str:
    """Decompile generated Aegis SHACL shapes back into strict-v1 DSL."""
    graph = Graph()
    graph.parse(data=turtle, format="turtle")

    policies: list[PolicyAST] = []
    for shape in sorted(graph.subjects(RDF.type, SH.NodeShape), key=str):
        if not graph.value(shape, SH.targetClass):
            continue
        policies.append(_shape_to_policy(graph, shape))

    return "\n\n".join(_policy_to_dsl(policy) for policy in policies)


class _Parser:
    def __init__(
        self,
        lines: list[_Line],
        source: str,
        *,
        tenant_concepts: list[dict[str, Any]],
    ):
        self.lines = lines
        self.source = source
        self.index = 0
        # Built-in described concepts can be referenced without a concept block.
        self.concepts = {
            label: described_concept_ast(concept) for label, concept in BUILTIN_CONCEPTS.items()
        }
        self.concepts.update(_concepts_from_tenant_payloads(tenant_concepts))

    def parse(self) -> list[PolicyAST]:
        policies: list[PolicyAST] = []
        while self.index < len(self.lines):
            keyword = self.lines[self.index].keyword
            if keyword == "concept":
                concept = self._concept()
                self.concepts[concept.label] = concept
            elif keyword == "policy":
                policies.append(self._policy())
            else:
                raise DSLParseError(
                    f"Line {self.lines[self.index].number}: expected 'concept' or 'policy'"
                )
        return policies

    def _concept(self) -> ConceptAST:
        line = self._consume("concept")
        label, rest = _leading_quoted(line.body, line.number)
        kind: str | None = None
        matches: list[WhereClause] = []
        aliases: list[str] = []
        description = ""
        excludes: list[str] = []
        if rest:
            # One-line form: concept "Label" kind described "Description"
            keyword, _, body = rest.partition(" ")
            if keyword != "kind":
                raise DSLParseError(f"Line {line.number}: expected 'kind' after concept label")
            kind, description = _parse_kind(body.strip(), line.number)

        while self.index < len(self.lines) and self.lines[self.index].keyword not in {
            "concept",
            "policy",
        }:
            item = self.lines[self.index]
            self.index += 1
            if item.keyword == "kind":
                kind, inline = _parse_kind(item.body, item.number)
                description = inline or description
            elif item.keyword == "description":
                description = _parse_quoted(item.body, item.number)
            elif item.keyword == "not":
                excludes.append(_parse_quoted(item.body, item.number))
            elif item.keyword == "match":
                matches.append(_parse_where(item.body, item.number))
            elif item.keyword == "alias":
                aliases.append(_parse_quoted(item.body, item.number))
            else:
                raise DSLParseError(
                    f"Line {item.number}: unknown concept keyword '{item.keyword}'"
                )

        if kind is None:
            raise DSLParseError(f"Line {line.number}: concept requires a 'kind' clause")
        if kind == "described":
            if matches:
                raise DSLParseError(
                    f"Line {line.number}: a described concept is judged from its description; "
                    "remove its 'match' lines"
                )
            if not description.strip():
                raise DSLParseError(f"Line {line.number}: a described concept needs a description")
            concept = make_concept(label, description, " ".join(excludes))
            return ConceptAST(
                label=label,
                kind="described",
                matches=[WhereClause("described_concept", "=", concept.id)],
                aliases=aliases,
                description=concept.description,
                excludes=concept.excludes,
            )
        if description or excludes:
            raise DSLParseError(
                f"Line {line.number}: 'description' and 'not' need 'kind described'"
            )
        if not matches:
            raise DSLParseError(f"Line {line.number}: concept requires at least one 'match'")
        return ConceptAST(
            label=label,
            kind=kind,  # type: ignore[arg-type]
            matches=matches,
            aliases=aliases,
        )

    def _policy(self) -> PolicyAST:
        line = self._consume("policy")
        policy = PolicyAST(name=_parse_quoted(line.body, line.number))
        start = line.number

        while self.index < len(self.lines) and self.lines[self.index].keyword != "policy":
            line = self.lines[self.index]
            self.index += 1

            if line.keyword == "when":
                action_class = _parse_name(line.body, line.number)
                if action_class not in _known_class_names():
                    raise DSLParseError(
                        f"Line {line.number}: unknown ontology class '{action_class}'"
                    )
                policy.when.append(action_class)
            elif line.keyword == "where":
                concept_ref = _parse_concept_ref(line.body, line.number)
                if concept_ref is not None:
                    if concept_ref not in self.concepts:
                        raise DSLParseError(
                            f"Line {line.number}: unresolved concept '{concept_ref}'"
                        )
                    policy.concept_refs.append(concept_ref)
                else:
                    policy.where.append(_parse_where(line.body, line.number))
            elif line.keyword == "require":
                policy.require.append(_parse_property(line.body, line.number))
            elif line.keyword == "limit":
                if policy.rate_limit is not None:
                    raise DSLParseError(f"Line {line.number}: policy can only define one limit")
                policy.rate_limit = _parse_rate_limit(line.body, line.number)
            elif line.keyword == "then":
                policy.then = _parse_then(line.body, line.number)
            elif line.keyword == "reason":
                policy.reason = _parse_quoted(line.body, line.number)
            elif line.keyword == "to":
                raise DSLParseError(
                    f"Line {line.number}: '{line.keyword}' is not supported in strict v1"
                )
            else:
                raise DSLParseError(f"Line {line.number}: unknown keyword '{line.keyword}'")

        if not policy.when:
            raise DSLParseError(f"Line {start}: policy requires at least one 'when' clause")
        if policy.rate_limit and policy.require:
            raise DSLParseError(
                f"Line {start}: a rule with a limit can't also require; write the "
                "requirement as its own rule"
            )
        if policy.rate_limit and not policy.then:
            policy.then = "deny"  # what a limit has always done when the rule doesn't say
        policy.concepts = dict(self.concepts)
        policy.dsl_text = _slice_policy_text(self.source, start, self._last_line_number())
        return policy

    def _consume(self, keyword: str) -> _Line:
        if self.index >= len(self.lines) or self.lines[self.index].keyword != keyword:
            got = self.lines[self.index].keyword if self.index < len(self.lines) else "EOF"
            raise DSLParseError(f"Expected '{keyword}', got '{got}'")
        line = self.lines[self.index]
        self.index += 1
        return line

    def _last_line_number(self) -> int:
        if self.index >= len(self.lines):
            return len(self.source.splitlines())
        return self.lines[self.index].number - 1


def _tokenize_lines(dsl: str) -> list[_Line]:
    lines: list[_Line] = []
    for number, raw in enumerate(dsl.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        keyword, _, body = stripped.partition(" ")
        if not body:
            raise DSLParseError(f"Line {number}: missing body for '{keyword}'")
        lines.append(_Line(number=number, keyword=keyword, body=body.strip()))
    return lines


def _leading_quoted(text: str, line_number: int) -> tuple[str, str]:
    """A quoted string at the start of ``text`` and whatever follows it."""
    match = re.match(r'"((?:[^"\\]|\\.)*)"', text)
    if not match:
        raise DSLParseError(f"Line {line_number}: expected quoted string")
    return _parse_quoted(match.group(0), line_number), text[match.end() :].strip()


def _parse_kind(text: str, line_number: int) -> tuple[str, str]:
    """``kind <name>``, or ``kind described "<description>"`` on one line."""
    name, _, rest = text.partition(" ")
    if name not in CONCEPT_KINDS:
        raise DSLParseError(f"Line {line_number}: unknown concept kind '{name}'")
    rest = rest.strip()
    if rest and name != "described":
        raise DSLParseError(f"Line {line_number}: only 'kind described' takes a description")
    return name, _parse_quoted(rest, line_number) if rest else ""


def _parse_quoted(text: str, line_number: int) -> str:
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        raise DSLParseError(f"Line {line_number}: expected quoted string")
    return bytes(text[1:-1], "utf-8").decode("unicode_escape")


def _parse_name(text: str, line_number: int) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise DSLParseError(f"Line {line_number}: expected ontology class name")
    return text


def _parse_property(text: str, line_number: int) -> str:
    prop = _parse_name(text, line_number)
    if prop not in DSL_PROPERTY_MAP or prop in RESERVED_PROPERTIES:
        raise DSLParseError(f"Line {line_number}: unknown DSL property '{prop}'")
    return prop


def _parse_where(text: str, line_number: int) -> WhereClause:
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s+(matches)\s+(.+)", text)
    if match:
        prop = _parse_property(match.group(1), line_number)
        pattern = _parse_quoted(match.group(3), line_number)
        try:
            re.compile(pattern)
        except re.error as exc:
            raise DSLParseError(f"Line {line_number}: invalid regex pattern") from exc
        return WhereClause(prop, "matches", pattern)

    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s+(in)\s+(.+)", text)
    if match:
        prop = _parse_property(match.group(1), line_number)
        return WhereClause(prop, "in", _parse_list(match.group(3), line_number))

    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s*([>=])\s*(.+)", text)
    if not match:
        raise DSLParseError(f"Line {line_number}: expected where clause")

    prop = _parse_property(match.group(1), line_number)
    op = match.group(2)
    if op == ">":
        return WhereClause(prop, ">", _parse_number(match.group(3), line_number))
    return WhereClause(prop, "=", _parse_value(match.group(3), line_number))


def _parse_list(text: str, line_number: int) -> list[ScalarValue]:
    try:
        value = json.loads(text.strip())
    except json.JSONDecodeError as exc:
        raise DSLParseError(f'Line {line_number}: expected JSON array like ["A", "B"]') from exc
    if not isinstance(value, list) or not value:
        raise DSLParseError(f"Line {line_number}: in operator requires a non-empty array")
    if not all(isinstance(item, (str, int, float, bool)) for item in value):
        raise DSLParseError(f"Line {line_number}: in operator only supports scalar values")
    return value


def _parse_concept_ref(text: str, line_number: int) -> str | None:
    match = re.fullmatch(r"concept\s+(.+)", text)
    if not match:
        return None
    return _parse_quoted(match.group(1), line_number)


def _parse_then(text: str, line_number: int) -> ThenAction:
    if text not in {"deny", "escalate"}:
        raise DSLParseError(f"Line {line_number}: then must be 'deny' or 'escalate'")
    return text  # type: ignore[return-value]


def numeric_properties() -> set[str]:
    """DSL properties holding a number a limit can add up."""
    from aegis.extractors import FIELDS

    return {"amount"} | {name for name, f in FIELDS.items() if f.kind != "text"}


def _parse_rate_limit(text: str, line_number: int) -> RateLimitClause:
    match = re.fullmatch(
        r"(\d+(?:\.\d+)?)\s+(?:([a-z_]+)\s+)?per\s+(\d+)\s+"
        r"(second|seconds|minute|minutes|hour|hours|day|days)"
        r"(?:\s+by\s+(agent|user|organization))?",
        text,
    )
    if not match:
        raise DSLParseError(
            f"Line {line_number}: expected limit clause like 'limit 10 per 1 hour', "
            "'limit 10 per 1 hour by user' or 'limit 50000 amount per 1 day'"
        )

    total_of = match.group(2)
    if total_of is not None and total_of not in numeric_properties():
        raise DSLParseError(
            f"Line {line_number}: a limit can only add up a number: "
            + ", ".join(sorted(numeric_properties()))
        )
    limit = _parse_number(match.group(1), line_number)
    if total_of is None and not isinstance(limit, int):
        raise DSLParseError(f"Line {line_number}: a count limit must be a whole number")
    window_value = int(match.group(3))
    window_unit = match.group(4).removesuffix("s")
    if limit <= 0:
        raise DSLParseError(f"Line {line_number}: rate limit must be positive")
    if window_value <= 0:
        raise DSLParseError(f"Line {line_number}: rate limit window must be positive")
    return RateLimitClause(
        limit=limit,
        window_value=window_value,
        window_unit=window_unit,  # type: ignore[arg-type]
        scope=match.group(5) or "agent",  # type: ignore[arg-type]
        total_of=total_of,
    )


def _parse_number(text: str, line_number: int) -> int | float:
    try:
        decimal = Decimal(text.strip())
    except Exception as exc:  # pragma: no cover - Decimal exception type is noisy.
        raise DSLParseError(f"Line {line_number}: expected numeric value") from exc
    if decimal == decimal.to_integral_value():
        return int(decimal)
    return float(decimal)


def _parse_value(text: str, line_number: int) -> str | int | float | bool:
    text = text.strip()
    if text.startswith('"') or text.endswith('"'):
        return _parse_quoted(text, line_number)
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return _parse_number(text, line_number)
    return text


def _emit_policy(policy: PolicyAST) -> str:
    triples: list[str] = [f"{policy.shape_name} a sh:NodeShape"]
    triples.extend(f"    sh:targetClass aegis:{cls}" for cls in policy.when)
    triples.append(f'    sh:name "{_escape(policy.name)}"')
    if policy.reason:
        triples.append(f'    sh:message "{_escape(policy.reason)}"')
    if policy.then:
        triples.append(f'    aegis:ruleAction "{policy.then}"')
    if policy.rate_limit:
        triples.append(_emit_rate_limit(policy.rate_limit))
    triples.extend(_emit_described_concept(concept) for concept in _described_concepts(policy))
    trigger_clauses = _policy_trigger_clauses(policy)
    if policy.then and trigger_clauses:
        triples.append(_emit_forbidden_conjunction(trigger_clauses))
    elif policy.then:
        triples.append(_emit_unconditional_trigger())
    else:
        for clause in trigger_clauses:
            triples.append(_emit_property_shape(policy, _emit_where_constraint_body(clause)))
    for prop in policy.require:
        triples.append(_emit_property_shape(policy, _emit_require_body(prop)))
    return " ;\n".join(triples) + " ."


def _described_concepts(policy: PolicyAST) -> list[DescribedConcept]:
    found: dict[str, DescribedConcept] = {}
    for label in policy.concept_refs:
        concept = policy.concepts.get(label)
        described = concept.described if concept else None
        if described is not None:
            found[described.id] = described
    return list(found.values())


def _emit_described_concept(concept: DescribedConcept) -> str:
    return (
        "    aegis:describedConcept [\n"
        f'        aegis:conceptId "{_escape(concept.id)}" ;\n'
        f'        aegis:conceptLabel "{_escape(concept.label)}" ;\n'
        f'        aegis:conceptDescription "{_escape(concept.description)}" ;\n'
        f'        aegis:conceptExcludes "{_escape(concept.excludes)}"\n'
        "    ]"
    )


def _emit_rate_limit(rate_limit: RateLimitClause) -> str:
    total = (
        f"        aegis:limitTotalOf {DSL_PROPERTY_MAP[rate_limit.total_of]} ;\n"
        if rate_limit.total_of
        else ""
    )
    return (
        "    aegis:rateLimit [\n"
        f"        aegis:limitCount {rate_limit.limit} ;\n"
        f"        aegis:windowSeconds {rate_limit.window_seconds} ;\n"
        f"        aegis:windowValue {rate_limit.window_value} ;\n"
        f'        aegis:limitScope "{rate_limit.scope}" ;\n'
        f"{total}"
        f'        aegis:windowUnit "{rate_limit.window_unit}"\n'
        "    ]"
    )


def _emit_property_shape(policy: PolicyAST, body: list[str]) -> str:
    parts = ["    sh:property ["]
    body = list(body)
    if body and not body[-1].endswith(";") and (policy.reason or policy.then):
        body[-1] = f"{body[-1]} ;"
    parts.extend(f"        {line}" for line in body)
    if policy.reason:
        suffix = " ;" if policy.then else ""
        parts.append(f'        sh:message "{_escape(policy.reason)}"{suffix}')
    if policy.then:
        parts.append(f'        aegis:ruleAction "{policy.then}"')
    parts.append("    ]")
    return "\n".join(parts)


def _emit_where_constraint_body(clause: WhereClause) -> list[str]:
    prop = DSL_PROPERTY_MAP[clause.prop]
    if clause.op == ">":
        return [f"sh:path {prop} ;", f"sh:maxInclusive {clause.value}"]
    if clause.op == "matches":
        return [f"sh:path {prop} ;", f'sh:pattern "{_escape(str(clause.value))}"']
    if clause.op == "in":
        return [f"sh:path {prop} ;", f"sh:in {_turtle_list(_ensure_list(clause.value))}"]
    return [f"sh:path {prop} ;", f"sh:hasValue {_turtle_value(clause.value)}"]


def _emit_where_match_body(clause: WhereClause) -> list[str]:
    prop = DSL_PROPERTY_MAP[clause.prop]
    if clause.op == ">":
        return [f"sh:path {prop} ;", "sh:minCount 1 ;", f"sh:minExclusive {clause.value}"]
    if clause.op == "matches":
        return [
            f"sh:path {prop} ;",
            "sh:minCount 1 ;",
            f'sh:pattern "{_escape(str(clause.value))}"',
        ]
    if clause.op == "in":
        return [
            f"sh:path {prop} ;",
            "sh:minCount 1 ;",
            f"sh:in {_turtle_list(_ensure_list(clause.value))}",
        ]
    return [
        f"sh:path {prop} ;",
        "sh:minCount 1 ;",
        f"sh:hasValue {_turtle_value(clause.value)}",
    ]


def _emit_forbidden_conjunction(clauses: list[WhereClause]) -> str:
    members = "\n".join(_emit_conjunction_member(clause) for clause in clauses)
    return f"    sh:not [\n        sh:and (\n{members}\n        )\n    ]"


def _emit_conjunction_member(clause: WhereClause) -> str:
    body = "\n".join(f"                    {line}" for line in _emit_where_match_body(clause))
    return (
        f"            [\n                sh:property [\n{body}\n                ]\n            ]"
    )


def _emit_unconditional_trigger() -> str:
    return (
        "    sh:not [\n"
        "        sh:property [\n"
        "            sh:path rdf:type ;\n"
        "            sh:minCount 1\n"
        "        ]\n"
        "    ]"
    )


def _policy_trigger_clauses(policy: PolicyAST) -> list[WhereClause]:
    clauses = list(policy.where)
    for label in policy.concept_refs:
        concept = policy.concepts.get(label)
        if concept is None:
            raise DSLParseError(f"Unresolved concept {label!r}")
        clauses.extend(concept.matches)
    return clauses


def _emit_require_body(prop: str) -> list[str]:
    return [f"sh:path {DSL_PROPERTY_MAP[prop]} ;", "sh:hasValue true ;", "sh:minCount 1"]


def _shape_to_policy(graph: Graph, shape: URIRef) -> PolicyAST:
    name = graph.value(shape, SH.name)
    policy = PolicyAST(name=str(name) if name else _policy_name_from_shape(shape))
    policy.when = [_local_name(cls) for cls in graph.objects(shape, SH.targetClass)]
    action = graph.value(shape, AEGIS.ruleAction)
    if str(action) in {"deny", "escalate"}:
        policy.then = str(action)  # type: ignore[assignment]
    message = graph.value(shape, SH.message)
    if message:
        policy.reason = str(message)

    rate_limit_node = graph.value(shape, AEGIS.rateLimit)
    if rate_limit_node is not None:
        policy.rate_limit = _rate_limit_from_shape(graph, rate_limit_node)
    shape_graph = Graph()
    for triple in graph.triples((shape, AEGIS.describedConcept, None)):
        shape_graph.add(triple)
        shape_graph += graph.triples((triple[2], None, None))
    described = {c.id: c for c in concepts_from_graph(shape_graph)}

    not_node = graph.value(shape, SH["not"])
    and_node = graph.value(not_node, SH["and"]) if not_node is not None else None
    if and_node is not None:
        for member in graph.items(and_node):
            for prop_shape in graph.objects(member, SH.property):
                clause = _where_clause_from_property_shape(graph, prop_shape, match_shape=True)
                if clause is not None:
                    policy.where.append(clause)

    for prop_shape in graph.objects(shape, SH.property):
        min_count = graph.value(prop_shape, SH.minCount)
        has_value = graph.value(prop_shape, SH.hasValue)
        if has_value is not None and min_count:
            prop = _dsl_property_for_path(graph.value(prop_shape, SH.path))
            if _literal_value(has_value) is True:
                policy.require.append(prop)
            continue
        clause = _where_clause_from_property_shape(graph, prop_shape, match_shape=False)
        if clause is not None:
            policy.where.append(clause)
    # Described concepts come back as concept blocks, not as raw where clauses.
    for clause in [c for c in policy.where if c.prop == "described_concept"]:
        concept = described.get(str(clause.value))
        if concept is None:
            raise DSLParseError(f"Cannot decompile undefined described concept {clause.value!r}")
        policy.where.remove(clause)
        policy.concepts[concept.label] = described_concept_ast(concept)
        policy.concept_refs.append(concept.label)
    return policy


def _where_clause_from_property_shape(
    graph: Graph,
    prop_shape: object,
    *,
    match_shape: bool,
) -> WhereClause | None:
    path = graph.value(prop_shape, SH.path)
    if path is None:
        return None
    prop = _dsl_property_for_path(path)
    max_inclusive = graph.value(prop_shape, SH.maxInclusive)
    max_exclusive = graph.value(prop_shape, SH.maxExclusive)
    min_exclusive = graph.value(prop_shape, SH.minExclusive)
    pattern = graph.value(prop_shape, SH.pattern)
    has_value = graph.value(prop_shape, SH.hasValue)
    in_node = graph.value(prop_shape, SH["in"])

    if min_exclusive is not None and match_shape:
        return WhereClause(prop, ">", _literal_value(min_exclusive))
    if max_inclusive is not None:
        return WhereClause(prop, ">", _literal_value(max_inclusive))
    if max_exclusive is not None:
        return WhereClause(prop, ">", _literal_value(max_exclusive))
    if pattern is not None:
        return WhereClause(prop, "matches", str(pattern))
    if in_node is not None:
        return WhereClause(prop, "in", [_literal_value(item) for item in graph.items(in_node)])
    if has_value is not None:
        return WhereClause(prop, "=", _literal_value(has_value))
    return None


def _concept_to_dsl(concept: ConceptAST) -> str:
    lines = [f'concept "{_escape(concept.label)}"', "  kind described"]
    lines.append(f'  description "{_escape(concept.description)}"')
    if concept.excludes:
        lines.append(f'  not "{_escape(concept.excludes)}"')
    return "\n".join(lines)


def _policy_to_dsl(policy: PolicyAST) -> str:
    lines: list[str] = []
    for label in policy.concept_refs:
        concept = policy.concepts[label]
        builtin = BUILTIN_CONCEPTS.get(label)
        if concept.kind == "described" and not (
            builtin and builtin.description == concept.description
        ):
            lines.extend([_concept_to_dsl(concept), ""])
    lines.append(f'policy "{_escape(policy.name)}"')
    lines.extend(f"  when {cls}" for cls in policy.when)
    for clause in policy.where:
        if clause.op == "matches":
            lines.append(f'  where {clause.prop} matches "{_escape(str(clause.value))}"')
        elif clause.op == ">":
            lines.append(f"  where {clause.prop} > {clause.value}")
        elif clause.op == "in":
            lines.append(f"  where {clause.prop} in {_dsl_list(_ensure_list(clause.value))}")
        else:
            lines.append(f"  where {clause.prop} = {_dsl_value(clause.value)}")
    lines.extend(f'  where concept "{_escape(label)}"' for label in policy.concept_refs)
    lines.extend(f"  require {prop}" for prop in policy.require)
    if policy.rate_limit:
        limit = policy.rate_limit
        total = f" {limit.total_of}" if limit.total_of else ""
        scope = f" by {limit.scope}" if limit.scope != "agent" else ""
        lines.append(
            f"  limit {limit.limit}{total} per {limit.window_value} {limit.window_unit}{scope}"
        )
    if policy.then:
        lines.append(f"  then {policy.then}")
    if policy.reason:
        lines.append(f'  reason "{_escape(policy.reason)}"')
    return "\n".join(lines)


def _rate_limit_from_shape(graph: Graph, rate_limit_node: object) -> RateLimitClause:
    limit = graph.value(rate_limit_node, AEGIS.limitCount)
    window_value = graph.value(rate_limit_node, AEGIS.windowValue)
    window_unit = graph.value(rate_limit_node, AEGIS.windowUnit)
    if limit is None or window_value is None or window_unit is None:
        raise DSLParseError("Cannot decompile incomplete rate limit annotation")

    unit = str(window_unit)
    if unit not in WINDOW_SECONDS:
        raise DSLParseError(f"Cannot decompile unsupported rate limit unit {unit!r}")
    total_of = graph.value(rate_limit_node, AEGIS.limitTotalOf)
    scope = graph.value(rate_limit_node, AEGIS.limitScope)
    count = _literal_value(limit)
    return RateLimitClause(
        limit=int(count) if float(count).is_integer() else float(count),
        window_value=int(_literal_value(window_value)),
        window_unit=unit,  # type: ignore[arg-type]
        scope=str(scope) if scope else "agent",  # type: ignore[arg-type]
        total_of=_dsl_property_for_path(total_of) if isinstance(total_of, URIRef) else None,
    )


def _dsl_property_for_path(path: URIRef) -> str:
    prefixed = to_prefixed(path)
    for dsl_name, iri in DSL_PROPERTY_MAP.items():
        if iri == prefixed:
            return dsl_name
    raise DSLParseError(f"Cannot decompile unsupported SHACL path {prefixed!r}")


def _literal_value(value: object) -> ScalarValue:
    if isinstance(value, RDFLiteral):
        return value.toPython()
    if isinstance(value, URIRef):
        return to_prefixed(value)
    return str(value)


def _turtle_value(value: WhereValue) -> str:
    if isinstance(value, list):
        raise DSLParseError("List values must be emitted with sh:in")
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str) and value.startswith("aegis:"):
        return value
    return f'"{_escape(str(value))}"'


def _turtle_list(values: list[ScalarValue]) -> str:
    return "( " + " ".join(_turtle_value(value) for value in values) + " )"


def _dsl_value(value: WhereValue) -> str:
    if isinstance(value, list):
        return _dsl_list(value)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_:.-]*", value):
        return value
    return f'"{_escape(str(value))}"'


def _dsl_list(values: list[ScalarValue]) -> str:
    return json.dumps(values, ensure_ascii=False)


def _ensure_list(value: WhereValue) -> list[ScalarValue]:
    if not isinstance(value, list):
        raise DSLParseError("in operator requires a list value")
    return value


def _prefixes() -> str:
    return (
        "\n".join(
            (
                "@prefix aegis:  <http://aegis.dev/ontology#> .",
                "@prefix rdf:    <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
                "@prefix sh:     <http://www.w3.org/ns/shacl#> .",
                "@prefix xsd:    <http://www.w3.org/2001/XMLSchema#> .",
            )
        )
        + "\n"
    )


def _pascal_case(text: str) -> str:
    parts = re.findall(r"[A-Za-z0-9]+", text)
    if not parts:
        raise DSLParseError(f"Cannot create shape name from policy name {text!r}")
    return "".join(part[:1].upper() + part[1:] for part in parts)


def _policy_name_from_shape(shape: URIRef) -> str:
    local = _local_name(shape)
    if local.endswith("Shape"):
        local = local[:-5]
    return re.sub(r"(?<!^)([A-Z])", r"-\1", local).lower()


def _local_name(uri: object) -> str:
    text = to_prefixed(uri) if isinstance(uri, URIRef) else str(uri)
    if ":" in text:
        text = text.split(":", 1)[1]
    if "#" in text:
        text = text.rsplit("#", 1)[1]
    return text


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _slice_policy_text(source: str, start: int, end: int) -> str:
    selected = source.splitlines()[start - 1 : end]
    output = StringIO()
    for line in selected:
        if line.strip():
            output.write(line.rstrip())
            output.write("\n")
    return output.getvalue().rstrip()


def _concepts_from_tenant_payloads(payloads: list[dict[str, Any]]) -> dict[str, ConceptAST]:
    concepts: dict[str, ConceptAST] = {}
    for payload in payloads:
        label = str(payload.get("label") or "").strip()
        kind = str(payload.get("kind") or "").strip()
        if not label or kind not in CONCEPT_KINDS:
            continue
        if kind == "described":
            # Stored as one binding holding the texts; see aegis/api/rules_service.py.
            texts = next((b for b in payload.get("bindings") or [] if isinstance(b, dict)), {})
            description = str(texts.get("description") or "").strip()
            if description:
                concept = described_concept_ast(
                    make_concept(label, description, str(texts.get("excludes") or ""))
                )
                concepts[label] = ConceptAST(
                    label=concept.label,
                    kind="described",
                    matches=concept.matches,
                    aliases=[str(a) for a in payload.get("aliases") or [] if isinstance(a, str)],
                    description=concept.description,
                    excludes=concept.excludes,
                )
            continue
        matches: list[WhereClause] = []
        for binding in payload.get("bindings") or []:
            if not isinstance(binding, dict):
                continue
            prop = str(binding.get("property") or "").strip()
            operator = str(binding.get("operator") or "equals").strip()
            value = binding.get("value")
            if prop not in DSL_PROPERTY_MAP or value is None:
                continue
            if operator == "matches":
                pattern = str(value)
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise DSLParseError(
                        f"Tenant concept {label!r} has invalid regex pattern"
                    ) from exc
                matches.append(WhereClause(prop, "matches", pattern))
            elif operator == "in":
                if not isinstance(value, list) or not value:
                    raise DSLParseError(f"Tenant concept {label!r} has invalid in-list binding")
                if not all(isinstance(item, (str, int, float, bool)) for item in value):
                    raise DSLParseError(f"Tenant concept {label!r} has non-scalar in-list binding")
                matches.append(WhereClause(prop, "in", value))
            elif operator in {"equals", "="}:
                matches.append(WhereClause(prop, "=", str(value)))
            else:
                raise DSLParseError(
                    f"Tenant concept {label!r} uses unsupported operator {operator!r}"
                )
        if matches:
            concepts[label] = ConceptAST(
                label=label,
                kind=kind,  # type: ignore[arg-type]
                matches=matches,
                aliases=[
                    str(alias) for alias in payload.get("aliases") or [] if isinstance(alias, str)
                ],
            )
    return concepts


def concepts_from_dsl(dsl: str) -> list[ConceptAST]:
    parser = _Parser(_tokenize_lines(dsl), dsl, tenant_concepts=[])
    parser.parse()
    builtins = {label: described_concept_ast(c) for label, c in BUILTIN_CONCEPTS.items()}
    return [c for label, c in parser.concepts.items() if c != builtins.get(label)]


def _known_class_names() -> set[str]:
    ontology_path = Path(__file__).parent / "ontology" / "governance.ttl"
    graph = Graph()
    graph.parse(ontology_path, format="turtle")
    return {
        str(subject).removeprefix(str(AEGIS))
        for subject in graph.subjects(RDF.type, OWL.Class)
        if str(subject).startswith(str(AEGIS))
    }
