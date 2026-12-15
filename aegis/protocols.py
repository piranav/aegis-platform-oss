"""Protocol interfaces for pluggable governance components.

The PolicyEngine depends on these protocols (structural typing) rather than
concrete classes, enabling drop-in replacement of the classifier or validator
without modifying engine code.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from aegis.types import (
    ActionContext,
    ClassifiedAction,
    GovernanceDecision,
    ResultClassification,
    ToolResultContext,
)


@runtime_checkable
class ClassifierProtocol(Protocol):
    """Classifies a raw tool invocation into ontology concepts."""

    async def classify(self, ctx: ActionContext) -> ClassifiedAction: ...


@runtime_checkable
class ValidatorProtocol(Protocol):
    """Validates a classified action against governance constraints."""

    async def validate_action(self, classified: ClassifiedAction) -> GovernanceDecision: ...


@runtime_checkable
class OutputClassifierProtocol(Protocol):
    """Classifies tool result content for sensitive data exposure."""

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification: ...
