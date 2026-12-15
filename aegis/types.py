"""Shared SDK wire models and private governance-pipeline context."""

from aegis_sdk.types import (
    ActionContext,
    ClassifiedAction,
    DecisionVerdict,
    EvaluationPhase,
    GovernanceDecision,
    ResultClassification,
)
from pydantic import BaseModel, Field

__all__ = [
    "ActionContext",
    "ClassifiedAction",
    "DecisionVerdict",
    "EvaluationPhase",
    "GovernanceDecision",
    "ResultClassification",
    "ToolResultContext",
]


class ToolResultContext(BaseModel):
    """Context from a completed tool execution."""

    action_context: ActionContext
    result: str
    result_metadata: dict = Field(default_factory=dict)
