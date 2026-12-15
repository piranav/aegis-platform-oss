"""Shared Pydantic schema, signature cache, and base class for action classifiers."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from pydantic import BaseModel, Field

from aegis.classifiers import signals
from aegis.types import ActionContext, ClassifiedAction


def cache_key(ctx: ActionContext) -> str:
    """Cache only identical classification inputs, including argument values."""
    payload = {
        "agent": ctx.agent_name,
        "tool": ctx.tool_name,
        "arguments": ctx.tool_args,
        "user": ctx.user_id,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class CacheEntry:
    action_types: tuple[str, ...]
    risk_level: str
    reasoning: str
    amount_arg: str | None
    entity_arg: str | None
    created_at: float
    involves_amount: float | None = None
    target_entity: str | None = None


class ActionClassification(BaseModel):
    """Schema for the LLM's structured classification output."""

    action_types: list[str] = Field(
        description=(
            "One or more action type IRIs from the Aegis ontology. "
            "Examples: 'aegis:FinancialAction', 'aegis:PIIAccess', "
            "'aegis:DestructiveAction', 'aegis:CommunicationAction', "
            "'aegis:MoneyTransfer', 'aegis:DatabaseQuery', "
            "'aegis:FileAccessAction', 'aegis:ShellCommandAction', "
            "'aegis:GitCommitAction', 'aegis:PackageInstallAction', "
            "'aegis:NetworkRequestAction'. "
            "Use the most specific subclass that applies."
        ),
    )
    risk_level: str = Field(
        description=(
            "Risk level IRI: 'aegis:LowRisk', 'aegis:MediumRisk', "
            "'aegis:HighRisk', or 'aegis:CriticalRisk'"
        ),
    )
    involves_amount: float | None = Field(
        default=None,
        description="If a monetary amount is involved, extract it.",
    )
    target_entity: str | None = Field(
        default=None,
        description="The entity being acted upon (customer ID, account, etc.)",
    )
    reasoning: str = Field(
        description="One sentence explaining the classification.",
    )


CLASSIFIER_SYSTEM_PROMPT = """\
You are a governance classifier for AI agent actions.

Given a tool call (tool name + arguments + agent context), classify it
against the Aegis governance ontology.

ACTION TYPE TAXONOMY:
- aegis:Action (base -- use only if nothing more specific fits)
  +-- aegis:FinancialAction (monetary transactions, payments, billing)
  |   +-- aegis:MoneyTransfer (moving money between accounts)
  |   +-- aegis:AccountModification (changing account details)
  +-- aegis:DataAccessAction (reading/writing stored data)
  |   +-- aegis:PIIAccess (names, emails, SSNs, addresses)
  |   |   +-- aegis:PHIAccess (medical records, diagnoses, prescriptions)
  |   +-- aegis:DatabaseQuery (general database operations)
  +-- aegis:CommunicationAction (sending info externally)
  |   +-- aegis:EmailAction
  |   +-- aegis:NotificationAction
  +-- aegis:DestructiveAction (delete, overwrite, irreversible changes)
  +-- aegis:CodeAction (IDE/terminal/code agents)
      +-- aegis:FileAccessAction (read/write/move files by path)
      +-- aegis:ShellCommandAction (terminal/shell execution)
      +-- aegis:GitCommitAction (git commit/push/merge/branch ops)
      +-- aegis:PackageInstallAction (pip/npm/cargo install or upgrade)
      +-- aegis:NetworkRequestAction (outbound HTTP/API from the agent)

RISK ASSESSMENT:
- aegis:LowRisk    -- read-only, no sensitive data, reversible
- aegis:MediumRisk -- writes data, or accesses non-critical PII
- aegis:HighRisk   -- financial transactions, bulk operations, PII mutations
- aegis:CriticalRisk -- irreversible, touches PHI, large financial amounts,
    or catastrophic shell/filesystem operations

RULES:
1. Always pick the MOST SPECIFIC subclass.
2. An action can have MULTIPLE types (e.g. emailing PII is both
   aegis:CommunicationAction and aegis:PIIAccess).
3. Extract monetary amounts from arguments when present.
4. If unsure, classify conservatively (higher risk).
"""


def build_classifier_user_prompt(ctx: ActionContext) -> str:
    """User message body for classification (shared across providers)."""
    user_prompt = f"Agent: {ctx.agent_name}\nTool: {ctx.tool_name}\nArguments: {ctx.tool_args}\n"
    if ctx.user_id:
        user_prompt += f"User context: authenticated as {ctx.user_id}\n"
    else:
        user_prompt += "User context: no authenticated user\n"
    return user_prompt


def reverse_map_float(tool_args: dict, value: float | None) -> str | None:
    """Find which arg key produced a given float value."""
    if value is None:
        return None
    for k, v in tool_args.items():
        try:
            if float(v) == value:
                return k
        except (ValueError, TypeError):
            continue
    return None


def reverse_map_str(tool_args: dict, value: str | None) -> str | None:
    """Find which arg key produced a given string value."""
    if value is None:
        return None
    for k, v in tool_args.items():
        if str(v) == value:
            return k
    return None


class CachingActionClassifier(ABC):
    """Bounded cache of identical inputs + async LLM call hook."""

    # Recorded in each decision's classifier signals; see aegis/classifiers/signals.py.
    signal_name: str = "classifier"

    def __init__(self, cache_ttl: float = 3600.0) -> None:
        self._cache: dict[str, CacheEntry] = {}
        self._cache_ttl = cache_ttl
        self._cache_hits = 0
        self._cache_misses = 0
        self._lock = threading.Lock()
        self._last_classify_cache_hit: bool | None = None

    async def classify(self, ctx: ActionContext) -> ClassifiedAction:
        """Classify a tool invocation against the governance ontology."""
        key = cache_key(ctx)

        with self._lock:
            entry = self._cache.get(key)
            if entry is not None and (time.monotonic() - entry.created_at) < self._cache_ttl:
                self._cache_hits += 1
                self._last_classify_cache_hit = True
                signals.record(classifier=self.signal_name, cache_hit=True)
                return self._from_cache(entry, ctx)
            self._cache_misses += 1

        self._last_classify_cache_hit = False
        signals.record(classifier=self.signal_name, cache_hit=False)
        classification = await self._call_llm(ctx)
        result = ClassifiedAction(
            context=ctx,
            action_types=classification.action_types,
            risk_level=classification.risk_level,
            involves_amount=classification.involves_amount,
            target_entity=classification.target_entity,
            reasoning=classification.reasoning,
        )

        amount_arg = reverse_map_float(ctx.tool_args, classification.involves_amount)
        entity_arg = reverse_map_str(ctx.tool_args, classification.target_entity)

        with self._lock:
            # Bound memory even when every invocation has distinct arguments.
            if len(self._cache) >= 2048:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = CacheEntry(
                action_types=tuple(classification.action_types),
                risk_level=classification.risk_level,
                reasoning=classification.reasoning,
                amount_arg=amount_arg,
                entity_arg=entity_arg,
                created_at=time.monotonic(),
                involves_amount=classification.involves_amount,
                target_entity=classification.target_entity,
            )

        return result

    @property
    def cache_stats(self) -> dict[str, int]:
        """Observability counters for the classification cache."""
        with self._lock:
            return {
                "hits": self._cache_hits,
                "misses": self._cache_misses,
                "size": len(self._cache),
            }

    @abstractmethod
    async def _call_llm(self, ctx: ActionContext) -> ActionClassification:
        """Provider-specific structured LLM call."""

    @staticmethod
    def _from_cache(entry: CacheEntry, ctx: ActionContext) -> ClassifiedAction:
        """Reconstruct a ClassifiedAction from a cache entry + fresh context."""
        involves_amount: float | None = entry.involves_amount
        if entry.amount_arg and entry.amount_arg in ctx.tool_args:
            try:
                involves_amount = float(ctx.tool_args[entry.amount_arg])
            except (ValueError, TypeError):
                pass

        target_entity: str | None = entry.target_entity
        if entry.entity_arg and entry.entity_arg in ctx.tool_args:
            target_entity = str(ctx.tool_args[entry.entity_arg])

        return ClassifiedAction(
            context=ctx,
            action_types=list(entry.action_types),
            risk_level=entry.risk_level,
            involves_amount=involves_amount,
            target_entity=target_entity,
            reasoning=entry.reasoning,
        )
