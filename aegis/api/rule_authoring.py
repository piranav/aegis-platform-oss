"""Rule authoring helpers for the AEGIS conversational agent.

This module is intentionally model-agnostic. SDK agents can call these helpers
as function tools, and tests/local development can call the same helpers
directly without making an LLM request.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr, field_validator
from rdflib import BNode, Graph, URIRef
from rdflib.namespace import OWL, RDF, RDFS

from aegis.compiler import CONCEPT_KINDS, DSL_PROPERTY_MAP, RESERVED_PROPERTIES
from aegis.concepts import BUILTIN_CONCEPTS
from aegis.namespaces import AEGIS, to_prefixed

SH_NODE_SHAPE = URIRef("http://www.w3.org/ns/shacl#NodeShape")
SH_TARGET_CLASS = URIRef("http://www.w3.org/ns/shacl#targetClass")
SH_PATH = URIRef("http://www.w3.org/ns/shacl#path")

MATERIALIZED_PROPERTY_MAP: dict[str, str] = {
    name: iri for name, iri in DSL_PROPERTY_MAP.items() if name not in RESERVED_PROPERTIES
}


class ConceptBinding(BaseModel):
    property: Literal[
        "amount",
        "agent",
        "user_context",
        "human_approval",
        "risk_level",
        "tool_name",
        "tool_args_text",
        "target_entity",
        "timestamp",
        "path",
        "target_branch",
        "command",
        "recipients",
        "row_count",
        "result_contains_pii",
        "result_contains_phi",
        "result_contains_credentials",
        "result_data_categories",
        "result_risk_assessment",
    ]
    operator: Literal["equals", "matches", "in", ">"] = "equals"
    value: str | int | float | bool | list[str | int | float | bool]


class ConceptProposal(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    kind: Literal[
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
    bindings: list[ConceptBinding] = Field(default_factory=list)
    # kind described: what Jev is asked, and what does not count.
    description: str | None = Field(default=None, max_length=1000)
    excludes: str | None = Field(default=None, max_length=1000)
    aliases: list[str] = Field(default_factory=list)
    positive_examples: list[str] = Field(default_factory=list)
    negative_examples: list[str] = Field(default_factory=list)
    source_prompt: str | None = Field(default=None, max_length=1000)
    status: Literal["pending", "approved", "rejected", "archived"] = "pending"

    @field_validator("status", mode="before")
    @classmethod
    def _draft_status_is_platform_owned(cls, _value: object) -> str:
        return "pending"

    def stored_bindings(self) -> list[dict[str, Any]]:
        """A described concept keeps its texts as its one binding (see the compiler)."""
        if self.kind == "described":
            return [{"description": self.description or "", "excludes": self.excludes or ""}]
        return [binding.model_dump() for binding in self.bindings]


class RuleExample(BaseModel):
    scenario: str = Field(min_length=1, max_length=300)
    outcome: Literal["blocked", "needs_review", "allowed"]


class RuleDraftArtifact(BaseModel):
    name: str
    summary: str
    dsl_source: str
    # Plain-language explanation for people reviewing and later reading the rule.
    description: str = Field(default="", max_length=1200)
    category: str = "custom"
    examples: list[RuleExample] = Field(default_factory=list, max_length=6)
    # How the verified rule combines with existing ones; filled by the platform, not the model.
    _overlaps: list[dict] = PrivateAttr(default_factory=list)
    concept_proposals: list[ConceptProposal] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    clarification_question: str | None = None


@dataclass(frozen=True)
class RuleAuthoringMetadata:
    ontology_classes: list[dict[str, str | None]]
    properties: list[dict[str, str]]
    grammar: dict[str, Any]
    aliases: dict[str, list[str]]
    examples: list[dict[str, str]]
    tenant_concepts: list[dict[str, Any]]

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "ontology_classes": self.ontology_classes,
            "properties": self.properties,
            "grammar": self.grammar,
            "aliases": self.aliases,
            "examples": self.examples,
            "tenant_concepts": self.tenant_concepts,
        }


def get_rule_authoring_metadata(
    ontology_path: Path | None = None,
) -> RuleAuthoringMetadata:
    """Build the rule vocabulary from ontology and compiler surfaces."""

    ontology_path = ontology_path or Path(__file__).parents[1] / "ontology" / "governance.ttl"
    graph = Graph()
    graph.parse(ontology_path, format="turtle")

    classes: list[dict[str, str | None]] = []
    for subject in sorted(graph.subjects(RDF.type, OWL.Class), key=str):
        if not str(subject).startswith(str(AEGIS)):
            continue
        label = graph.value(subject, RDFS.label)
        comment = graph.value(subject, RDFS.comment)
        parent = graph.value(subject, RDFS.subClassOf)
        classes.append(
            {
                "iri": to_prefixed(subject),
                "name": str(subject).removeprefix(str(AEGIS)),
                "label": str(label) if label is not None else None,
                "parent": to_prefixed(parent) if parent is not None else None,
                "description": str(comment) if comment is not None else None,
            }
        )

    properties: list[dict[str, str]] = []
    for dsl_name, iri in sorted(MATERIALIZED_PROPERTY_MAP.items()):
        properties.append(
            {
                "name": dsl_name,
                "iri": iri,
                "source": "dsl" if dsl_name in DSL_PROPERTY_MAP else "runtime",
            }
        )

    return RuleAuthoringMetadata(
        ontology_classes=classes,
        properties=properties,
        grammar={
            "keywords": [
                "concept",
                "kind",
                "description",
                "not",
                "match",
                "alias",
                "policy",
                "when",
                "where",
                "require",
                "limit",
                "then",
                "reason",
            ],
            "supported_operators": [">", "=", "matches", "in"],
            "supported_actions": ["deny", "escalate"],
            "concept_proposal_kinds": sorted(CONCEPT_KINDS),
            "syntax": (
                'concept "Fuzzy label"\n'
                "  kind described\n"
                '  description "Plain words for what counts, with typical examples"\n'
                '  not "Optional: near-misses that do not count"\n\n'
                'concept "Exact label"\n'
                "  kind tool|agent|operation|target_entity|path|command|tool_args_text\n"
                '  match tool_name = "Example"\n'
                '  match tool_name in ["Tool A", "Tool B"]\n'
                '  alias "optional alias"\n\n'
                'policy "rule-name"\n'
                "  when Action\n"
                '  where concept "Fuzzy label"\n'
                '  where tool_name in ["Tool A", "Tool B"]\n'
                "  then deny\n"
                '  reason "Human-readable explanation"'
            ),
            "concept_note": (
                "Default to kind described for any condition a person would judge by "
                "meaning: kinds of sites or services (marketplaces, social media, "
                "competitors), topics, intents (deleting data, sharing outside the "
                "company), and categories of data (personal, health, financial, secrets). "
                "Write the description as one or two plain sentences with typical examples, "
                "and use not for near-misses the rule must allow (for example AWS docs for "
                "a marketplace concept that names Amazon). Jev judges each described concept "
                "from the call's tool and arguments. Use match with = or in for exact names "
                "(tools, agents, paths, commands, branches), numbers for amounts and counts, "
                "and tool_args_text matches only for exact formats such as an ID prefix; "
                "never for a fuzzy category. Built-in described concepts can be used "
                'without a concept block: where concept "personal data", '
                'where concept "health data", where concept "credentials".'
            ),
            "builtin_concepts": {
                label: concept.description for label, concept in BUILTIN_CONCEPTS.items()
            },
            "authoring_note": (
                "Author constraint DSL using the controlled vocabulary. Aegis compiles it to "
                "SHACL and Z3, rejects incompatible effects and equivalent duplicates, and "
                "persists approved artifacts. Renaming a conflicting constraint does not fix "
                "its semantics; explain the conflict instead. "
                "Unsupported expressions remain drafts."
            ),
            "limit_note": (
                "A limit lets calls that match the rule through until earlier ones used it "
                "up, then applies the rule's then. It counts only calls that went ahead "
                "(allowed, or approved by a person), per agent by default: "
                "limit 5 per 1 hour, limit 5 per 1 hour by user (per person), "
                "limit 5 per 1 hour by organization (everyone together). To add up a number "
                "instead of counting calls, name it: limit 50000 amount per 1 day by user "
                "(amount, recipients or row_count). Units: second, minute, hour, day. "
                "A rule with a limit can't also use require."
            ),
            "regex_note": (
                "`matches` patterns are verified exactly with Z3 and must use the restricted "
                "regex profile: literals, ., character classes with explicit ranges, \\s \\d "
                "\\w, groups, alternation, repetition (max 1000), a leading (?i) for "
                "case-insensitive matching, and ^ or $ anchors anywhere outside a repetition. "
                "Not supported: \\b, lookarounds, backreferences, scoped flags such as "
                "(?i:...), and anchors inside a repetition. Matching is a substring search."
            ),
            "description_note": (
                "Fill description with two or three plain sentences for non-technical "
                "readers: what the rule checks, what happens (blocked or sent for review), and "
                "what it does not cover. Give 2 to 4 examples, each a concrete agent action "
                "and its outcome (blocked, needs_review or allowed), including at least one "
                "allowed near-miss. Describe only what dsl_source enforces. Set category to the "
                "best matching rule_groups key, or custom."
            ),
            "tbox_note": (
                "Do not mint ontology classes or properties. Propose tenant concepts bound "
                "to existing properties instead."
            ),
        },
        aliases={
            "deny": ["deny", "block", "prevent", "reject", "stop", "forbid"],
            "escalate": ["escalate", "review", "approval", "human review", "manager approval"],
            "approval": ["approval", "human approval", "manual approval", "oversight"],
            "auth": ["authenticated", "signed in", "user context", "known user"],
            "financial": ["transfer", "payment", "wire", "refund", "invoice", "money"],
            "pii": ["customer", "email", "ssn", "personal data", "pii"],
            "described": [
                "sites",
                "marketplace",
                "competitor",
                "social media",
                "topic",
                "personal data",
                "health data",
                "secrets",
            ],
            "code": ["shell", "terminal", "command", "git", "branch", "file"],
        },
        examples=[
            {
                "label": "Public marketplace sites",
                "dsl": (
                    'concept "public marketplace sites"\n'
                    "  kind described\n"
                    '  description "Searching, browsing or fetching public online '
                    "marketplaces such as Amazon, eBay, Etsy or Facebook Marketplace, "
                    'including price comparisons for products sold there"\n'
                    '  not "Cloud provider documentation or APIs, such as AWS docs or '
                    "amazonaws.com, and the company's own store\"\n\n"
                    'policy "block-public-marketplace-requests"\n'
                    "  when NetworkRequestAction\n"
                    '  where concept "public marketplace sites"\n'
                    "  then deny\n"
                    '  reason "Agents may not search or browse public marketplaces."'
                ),
            },
            {
                "label": "Personal data in messages",
                "dsl": (
                    'policy "review-personal-data-in-messages"\n'
                    "  when CommunicationAction\n"
                    '  where concept "personal data"\n'
                    "  then escalate\n"
                    '  reason "Messages that share personal data need review."'
                ),
            },
            {
                "label": "Restricted tools deletion",
                "dsl": (
                    'concept "restricted deletion tools"\n'
                    "  kind tool\n"
                    '  match tool_name in ["Customer Agent", "Finance bott"]\n'
                    '  alias "tools blocked from deletion"\n\n'
                    'concept "data deletion operation"\n'
                    "  kind described\n"
                    '  description "The call deletes, removes, purges, erases, drops or '
                    'truncates records, files or other data"\n'
                    '  not "Reading, listing, or searching for data, or deleting a draft '
                    'the agent itself just created"\n\n'
                    'policy "block-restricted-tools-deletion"\n'
                    "  when Action\n"
                    '  where concept "restricted deletion tools"\n'
                    '  where concept "data deletion operation"\n'
                    "  then deny\n"
                    '  reason "Restricted tools cannot perform deletion operations."'
                ),
            },
            {
                "label": "Financial threshold",
                "dsl": (
                    'policy "high-value-transfer"\n'
                    "  when FinancialAction\n"
                    "  where amount > 50000\n"
                    "  then escalate\n"
                    '  reason "Transactions over threshold need manager approval"'
                ),
            },
            {
                "label": "Credential file protection",
                "dsl": (
                    'policy "protect-secrets"\n'
                    "  when FileAccessAction\n"
                    '  where path matches "\\\\.env|\\\\.ssh/|secrets/|credentials/"\n'
                    "  then deny\n"
                    '  reason "Agents cannot access credential files"'
                ),
            },
        ],
        tenant_concepts=[],
    )


def graph_rule_fingerprints(graph: Graph) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    fingerprints: set[tuple[tuple[str, ...], str, tuple[str, ...]]] = set()
    for shape in graph.subjects(RDF.type, SH_NODE_SHAPE):
        if isinstance(shape, BNode):
            continue
        targets = tuple(sorted(str(value) for value in graph.objects(shape, SH_TARGET_CLASS)))
        action = str(graph.value(shape, AEGIS.ruleAction) or "")
        paths = tuple(sorted(str(value) for value in _shape_paths(graph, shape)))
        if targets and action and paths:
            fingerprints.add((targets, action, paths))
    return fingerprints


def _shape_paths(graph: Graph, shape: URIRef) -> set[URIRef]:
    paths: set[URIRef] = set()
    pending = [shape]
    seen: set[object] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        for predicate, obj in graph.predicate_objects(node):
            if predicate == SH_PATH and isinstance(obj, URIRef):
                paths.add(obj)
            if isinstance(obj, BNode):
                pending.append(obj)
    return paths
