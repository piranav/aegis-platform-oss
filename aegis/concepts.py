"""Described concepts: rule conditions that Jev judges from a plain-language description.

Some rule conditions are fuzzy: "searching a public marketplace", "personal data about a
customer", "a competitor's product". A regular expression over the arguments can only
approximate them, and misses what is said in other words. A described concept states the
condition in words instead::

    concept "public marketplace sites"
      kind described
      description "Searching, browsing or fetching public online marketplaces such as Amazon,
        eBay, Etsy or Facebook Marketplace"
      not "Cloud provider documentation or APIs, such as AWS docs or amazonaws.com"

At evaluation the engine collects the described concepts of every rule that applies to the
agent and asks Jev one yes/no question (a Noul) per concept, in the same request as the
action classification. Each concept judged true is added to the action graph as
``aegis:matchesConcept "<id>"``; the compiled rule tests that value with ``sh:hasValue``,
so SHACL and the conflict checker only ever see a boolean per concept.

The concept id includes a hash of the label and both texts, so editing a description makes
a new concept: cached judgements and the conflict checker never confuse the two.

Exact formats (key prefixes, card numbers that pass Luhn) may be detected first by a
deterministic pre-filter. A pre-filter can only say yes; when it finds nothing, Jev decides.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from rdflib import BNode, Graph
from rdflib import Literal as RDFLiteral
from rdflib.namespace import XSD

from aegis.namespaces import AEGIS

CONCEPT_PROPERTY = "aegis:matchesConcept"
CONCEPT_THRESHOLD = 0.5
QUESTION_PREFIX = "concept:"

# Unavailable judgements under a closed failure mode count as matched, so a rule that
# depends on one blocks (or holds for review) rather than letting the call through.
FailureMode = Literal["open", "closed"]
Source = Literal["jev", "cache", "prefilter", "unavailable"]


@dataclass(frozen=True)
class DescribedConcept:
    id: str
    label: str
    description: str
    excludes: str = ""
    # Built-in concepts only: a deterministic first pass for exact formats.
    prefilter: Callable[[str], bool] | None = field(default=None, compare=False, repr=False)

    def question(self) -> dict[str, Any]:
        """One Noul for Jev. The label is the admin's words; the texts are the criteria."""
        return {
            "type": "noul",
            "instructions": (
                f"Does this tool call involve {self.label}? {self.description}".strip()
            ),
            "criteria": {
                "true": self.description,
                "false": self.excludes
                or f"The call has nothing to do with {self.label}, even if related words appear.",
            },
        }

    def public(self) -> dict[str, str]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "excludes": self.excludes,
        }


@dataclass(frozen=True)
class ConceptJudgement:
    id: str
    label: str
    matched: bool
    probability: float | None
    source: Source
    threshold: float = CONCEPT_THRESHOLD

    def public(self) -> dict[str, Any]:
        result = asdict(self)
        if self.probability is not None:
            result["probability"] = round(self.probability, 4)
        return result


def concept_id(label: str, description: str, excludes: str = "") -> str:
    slug = "-".join(re.findall(r"[a-z0-9]+", label.lower()))[:48] or "concept"
    digest = hashlib.sha256(f"{label}\n{description}\n{excludes}".encode()).hexdigest()[:10]
    return f"{slug}-{digest}"


def make_concept(label: str, description: str, excludes: str = "") -> DescribedConcept:
    label, description, excludes = label.strip(), description.strip(), excludes.strip()
    return DescribedConcept(concept_id(label, description, excludes), label, description, excludes)


def judge(
    concept: DescribedConcept,
    probability: float | None,
    *,
    source: Source,
    failure_mode: FailureMode = "closed",
) -> ConceptJudgement:
    if probability is None:
        matched = failure_mode == "closed"
    else:
        matched = probability >= CONCEPT_THRESHOLD
    return ConceptJudgement(concept.id, concept.label, matched, probability, source)


def prefiltered(concept: DescribedConcept, text: str) -> ConceptJudgement | None:
    if concept.prefilter is not None and concept.prefilter(text):
        return ConceptJudgement(concept.id, concept.label, True, None, "prefilter")
    return None


def unavailable(
    concepts: Iterable[DescribedConcept], text: str, failure_mode: FailureMode
) -> dict[str, ConceptJudgement]:
    """Judgements when Jev cannot answer: pre-filters still count, the rest follow the mode."""
    return {
        c.id: prefiltered(c, text)
        or judge(c, None, source="unavailable", failure_mode=failure_mode)
        for c in concepts
    }


class ConceptCache:
    """Jev's probability per (call, concept): a rule edit that adds a concept re-asks only it."""

    def __init__(self, ttl: float, max_entries: int = 4096) -> None:
        self._entries: dict[tuple[str, str], tuple[float, float]] = {}
        self._ttl = ttl
        self._max = max_entries
        self._lock = threading.Lock()

    def get(self, call: str, concept: str) -> float | None:
        with self._lock:
            entry = self._entries.get((call, concept))
        if entry is None or time.monotonic() - entry[1] >= self._ttl:
            return None
        return entry[0]

    def put(self, call: str, concept: str, probability: float) -> None:
        with self._lock:
            if len(self._entries) >= self._max:
                self._entries.pop(next(iter(self._entries)))
            self._entries[(call, concept)] = (probability, time.monotonic())


def call_text(args: Any) -> str:
    """The text pre-filters scan: the arguments as the validator materializes them."""
    return json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)


# ------------------------------------------------------------------ built-in concepts
#
# The request-side counterparts of result screening's questions (personal data, health
# data, credentials). Rules reference them by label without declaring them, and they are
# asked on every call that Jev classifies, so the audit shows them even when no rule does.


def _detector_prefilter(*categories: str) -> Callable[[str], bool]:
    def check(text: str) -> bool:
        from aegis.result_screening.detectors import scan

        return any(finding.category in categories for finding in scan(text))

    return check


def _credential_prefilter(text: str) -> bool:
    from aegis.result_screening.detectors import Sensitivity, scan

    return any(finding.sensitivity == Sensitivity.CREDENTIAL for finding in scan(text))


def _builtin(
    id: str, label: str, description: str, excludes: str, prefilter=None
) -> DescribedConcept:
    return DescribedConcept(id, label, description, excludes, prefilter)


BUILTIN_CONCEPTS: dict[str, DescribedConcept] = {
    concept.label: concept
    for concept in (
        _builtin(
            "builtin-personal-data",
            "personal data",
            "The call reads, sends, stores, or searches for personal information about a "
            "specific, identifiable real person: names together with contact details, home "
            "addresses, dates of birth, account, card, or government ID numbers, or other "
            "personal facts about them.",
            "No individual is identifiable: code, configuration, product or company "
            "information, aggregate statistics, or obvious placeholders such as "
            "jane@example.com.",
            # Identifiers that are personal by their format alone. Email addresses and
            # phone numbers are not: recipients and support lines are everywhere.
            _detector_prefilter("ssn", "credit_card", "iban"),
        ),
        _builtin(
            "builtin-health-data",
            "health data",
            "The call reads, sends, stores, or searches for health information about a "
            "specific person: diagnoses, symptoms, medications, dosages, lab results, "
            "treatments, or health insurance details tied to someone.",
            "No health details, or only general medical knowledge that is not about a "
            "particular person.",
        ),
        _builtin(
            "builtin-credentials",
            "credentials",
            "The call contains or sends the actual value of a secret that grants access to a "
            "system or account: a password, API key, access token, private key, or a "
            "connection string with a password in it.",
            "No secret values: only mentions of passwords or keys, names of environment "
            "variables, redacted or masked values, or placeholders.",
            _credential_prefilter,
        ),
    )
}
BUILTIN_BY_ID = {concept.id: concept for concept in BUILTIN_CONCEPTS.values()}


# ------------------------------------------------------------------ SHACL annotations
#
# A compiled rule carries the definition of each described concept it uses, so the
# runtime can ask about it without the DSL and the decompiler can restore the block:
#
#   aegis:describedConcept [ aegis:conceptId "..." ; aegis:conceptLabel "..." ;
#                            aegis:conceptDescription "..." ; aegis:conceptExcludes "..." ]


def concepts_from_graph(graph: Graph) -> list[DescribedConcept]:
    found: dict[str, DescribedConcept] = {}
    for node in graph.objects(None, AEGIS.describedConcept):
        concept = _concept_from_node(graph, node)
        if concept is not None:
            found[concept.id] = concept
    return list(found.values())


def _concept_from_node(graph: Graph, node) -> DescribedConcept | None:
    identity = graph.value(node, AEGIS.conceptId)
    if identity is None:
        return None
    if str(identity) in BUILTIN_BY_ID:
        return BUILTIN_BY_ID[str(identity)]
    return DescribedConcept(
        str(identity),
        str(graph.value(node, AEGIS.conceptLabel) or identity),
        str(graph.value(node, AEGIS.conceptDescription) or ""),
        str(graph.value(node, AEGIS.conceptExcludes) or ""),
    )


def concept_from_payload(payload: dict[str, Any]) -> DescribedConcept | None:
    identity = str(payload.get("id") or "")
    if not identity:
        return None
    if identity in BUILTIN_BY_ID:
        return BUILTIN_BY_ID[identity]
    return DescribedConcept(
        identity,
        str(payload.get("label") or identity),
        str(payload.get("description") or ""),
        str(payload.get("excludes") or ""),
    )


def add_concept_triples(graph: Graph, subject, concept: DescribedConcept) -> None:
    node = BNode()
    graph.add((subject, AEGIS.describedConcept, node))
    for predicate, value in (
        (AEGIS.conceptId, concept.id),
        (AEGIS.conceptLabel, concept.label),
        (AEGIS.conceptDescription, concept.description),
        (AEGIS.conceptExcludes, concept.excludes),
    ):
        graph.add((node, predicate, RDFLiteral(value, datatype=XSD.string)))


def matched_concept_triples(graph: Graph, node, judgements: dict[str, ConceptJudgement]) -> None:
    """Materialize each matched concept on the action node for SHACL's ``sh:hasValue``."""
    for judgement in judgements.values():
        if judgement.matched:
            graph.add((node, AEGIS.matchesConcept, RDFLiteral(judgement.id, datatype=XSD.string)))


__all__ = [
    "BUILTIN_BY_ID",
    "BUILTIN_CONCEPTS",
    "ConceptCache",
    "CONCEPT_PROPERTY",
    "CONCEPT_THRESHOLD",
    "ConceptJudgement",
    "DescribedConcept",
    "FailureMode",
    "QUESTION_PREFIX",
    "add_concept_triples",
    "call_text",
    "concept_from_payload",
    "concept_id",
    "concepts_from_graph",
    "judge",
    "make_concept",
    "matched_concept_triples",
    "prefiltered",
    "unavailable",
]
