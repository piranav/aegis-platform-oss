"""Result classifiers: the deterministic layer and the layered combinator."""

from __future__ import annotations

from collections import Counter
from typing import Protocol

from aegis.result_screening.detectors import Finding, Sensitivity, scan
from aegis.types import ResultClassification, ToolResultContext

# Regulated identifiers that unlock accounts are treated as credentials as well as PII,
# matching how the output policies already treat SSNs.
CREDENTIAL_LIKE_PII = frozenset({"ssn"})


class ResultClassifier(Protocol):
    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification: ...


class DeterministicResultClassifier:
    """Exact detectors only: no network, no key, never unavailable."""

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification:
        return classification_from_findings(scan(ctx.result))


def classification_from_findings(findings: list[Finding]) -> ResultClassification:
    categories = sorted({finding.category for finding in findings})
    credentials = any(
        finding.sensitivity is Sensitivity.CREDENTIAL or finding.category in CREDENTIAL_LIKE_PII
        for finding in findings
    )
    pii = any(finding.sensitivity is Sensitivity.PII for finding in findings)
    if not findings:
        return ResultClassification(
            risk_assessment="No credential or structured identifier patterns found.",
            reasoning="Deterministic detectors: no matches.",
        )
    counts = Counter(finding.category for finding in findings)
    summary = ", ".join(f"{category} x{count}" for category, count in sorted(counts.items()))
    examples = "; ".join(f"{f.category} {f.preview}" for f in findings[:5])
    return ResultClassification(
        contains_pii=pii,
        contains_credentials=credentials,
        data_categories=categories,
        risk_assessment=f"Deterministic detectors matched: {summary}.",
        reasoning=f"Matched (masked): {examples}" + (" …" if len(findings) > 5 else ""),
    )


class LayeredResultClassifier:
    """Run the deterministic layer, then the semantic layer if one is configured.

    Results combine by union: a flag set by either layer stays set. A semantic layer
    failure propagates, so a deployment that configured one keeps failing closed rather
    than silently screening with patterns alone. A deployment without one screens with
    patterns alone by design.
    """

    def __init__(
        self,
        deterministic: ResultClassifier | None = None,
        semantic: ResultClassifier | None = None,
    ) -> None:
        self.deterministic = deterministic or DeterministicResultClassifier()
        self.semantic = semantic

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification:
        exact = await self.deterministic.classify_result(ctx)
        if self.semantic is None:
            return exact
        return merge(exact, await self.semantic.classify_result(ctx))


def merge(first: ResultClassification, second: ResultClassification) -> ResultClassification:
    categories = list(dict.fromkeys([*first.data_categories, *second.data_categories]))
    return ResultClassification(
        contains_pii=first.contains_pii or second.contains_pii,
        contains_phi=first.contains_phi or second.contains_phi,
        contains_credentials=first.contains_credentials or second.contains_credentials,
        data_categories=categories,
        risk_assessment=" ".join(filter(None, [first.risk_assessment, second.risk_assessment])),
        reasoning=" | ".join(filter(None, [first.reasoning, second.reasoning])),
    )
