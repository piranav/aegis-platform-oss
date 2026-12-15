"""Screening tool results for sensitive data before an agent sees them.

Screening is layered. A deterministic layer (``detectors``) always runs: exact
patterns for credentials and structured identifiers, with checksums where the format
has one. It needs no network and no key, so a result is never left unscreened. An
optional semantic layer (an LLM, or TypeSafe's Jev) adds judgments patterns cannot
make, such as whether prose describes a patient's condition. ``LayeredResultClassifier``
combines them; every layer implements the same ``classify_result`` interface.
"""

from aegis.result_screening.classifiers import (
    DeterministicResultClassifier,
    LayeredResultClassifier,
    ResultClassifier,
)
from aegis.result_screening.detectors import Finding, scan

__all__ = [
    "DeterministicResultClassifier",
    "Finding",
    "LayeredResultClassifier",
    "ResultClassifier",
    "scan",
]
