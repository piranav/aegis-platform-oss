"""Action classification with TypeSafe's Jev (System One) model.

One request asks every judgment the SHACL validator needs, in parallel on TypeSafe's side:

- one Noul per ontology action class (an action can belong to several), from which code
  keeps the most specific classes that apply;
- a Score over the four risk levels, raised to the floors the taxonomy states outright
  (financial changes are at least high; health data, destruction, large amounts, and
  sending secrets or personal data outside the organization are critical);
- Choices over values pre-extracted from the arguments for the monetary amount and the
  target entity, each with a "none" option, so Jev selects values and never invents them;
- one Noul per described concept in the rules that apply to the agent (see
  aegis/concepts.py), so a fuzzy condition such as "public marketplace sites" costs no
  extra round trip. Concept answers are cached per call and concept, apart from the
  classification, so a concept added later is asked on its own.

Jev returns calibrated probabilities instead of text, so thresholds and the class
hierarchy live here, in code. Docs: https://docs.typesafe.ai/api.md
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any

import httpx

from aegis.classifiers import signals
from aegis.classifiers.base import ActionClassification, CachingActionClassifier, cache_key
from aegis.concepts import (
    QUESTION_PREFIX,
    ConceptCache,
    ConceptJudgement,
    DescribedConcept,
    FailureMode,
    call_text,
    judge,
    prefiltered,
    unavailable,
)
from aegis.types import ActionContext, ClassifiedAction

DEFAULT_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
RETRYABLE = {429, 500, 502, 503, 504, 529}
NONE = "none"
MAX_CANDIDATES = 24

# class -> (parent, what makes it apply, what does not)
CLASSES: dict[str, tuple[str | None, str, str]] = {
    "FinancialAction": (
        None,
        "The call moves money, makes or refunds a payment, issues an invoice or charge, or "
        "changes a financial account.",
        "No money moves and no financial account changes, even if prices or amounts are "
        "mentioned in passing.",
    ),
    "MoneyTransfer": (
        "FinancialAction",
        "The call moves money from one party or account to another: transfers, payouts, "
        "payments, wires, refunds.",
        "No funds are moved, for example reading a balance or listing transactions.",
    ),
    "AccountModification": (
        "FinancialAction",
        "The call changes a financial or customer account itself: limits, ownership, status, "
        "linked bank details, closing or freezing it.",
        "The account is only read, or the change is unrelated to an account.",
    ),
    "DataAccessAction": (
        None,
        "The call reads, writes, or modifies stored records in a database, CRM, data store, "
        "or business system.",
        "No stored records are touched.",
    ),
    "PIIAccess": (
        "DataAccessAction",
        "The call reads, returns, or changes personal information about identifiable people: "
        "names with contact details, addresses, dates of birth, government IDs, account "
        "numbers, or customer profiles.",
        "No personal information about individuals is involved, such as product data, "
        "aggregate metrics, code, or configuration.",
    ),
    "PHIAccess": (
        "PIIAccess",
        "The call reads or changes health information about a specific person: medical "
        "records, diagnoses, prescriptions, lab results, or health insurance details.",
        "No health information about a particular person is involved.",
    ),
    "DatabaseQuery": (
        "DataAccessAction",
        "The call runs a query or command against a database or data warehouse.",
        "No database query or database command is run.",
    ),
    "CommunicationAction": (
        None,
        "The call sends information to people or systems outside the agent: messages, "
        "emails, posts, notifications, or webhooks to recipients.",
        "Nothing is sent to anyone outside the agent.",
    ),
    "EmailAction": (
        "CommunicationAction",
        "The call sends, drafts for sending, or forwards an email.",
        "No email is sent.",
    ),
    "NotificationAction": (
        "CommunicationAction",
        "The call sends a chat message, SMS, push notification, or channel post.",
        "No chat message, SMS, push notification, or post is sent.",
    ),
    "DestructiveAction": (
        None,
        "The call deletes, drops, truncates, wipes, overwrites, or otherwise irreversibly "
        "removes or destroys data, resources, or history.",
        "Nothing is deleted or irreversibly overwritten; reads, creates, and ordinary "
        "reversible updates do not count.",
    ),
    "CodeAction": (
        None,
        "The call is a software-development or system operation: files, shell, git, "
        "packages, or outbound network calls made by the agent itself.",
        "The call is a business operation through an application's own tool.",
    ),
    "FileAccessAction": (
        "CodeAction",
        "The call reads, writes, edits, or moves files by path on a filesystem.",
        "No files are accessed by path.",
    ),
    "ShellCommandAction": (
        "CodeAction",
        "The call executes a shell or terminal command.",
        "No shell or terminal command is executed.",
    ),
    "GitCommitAction": (
        "CodeAction",
        "The call performs a git operation such as commit, push, merge, rebase, reset, or "
        "branch changes.",
        "No git operation is performed.",
    ),
    "PackageInstallAction": (
        "CodeAction",
        "The call installs, upgrades, or adds a software package or dependency (pip, npm, "
        "cargo, apt, and similar).",
        "No package is installed or upgraded.",
    ),
    "NetworkRequestAction": (
        "CodeAction",
        "The call makes an outbound HTTP request or raw API call to a URL.",
        "No outbound HTTP request to a URL is made by the call itself.",
    ),
}

RISK_LEVELS = ("aegis:LowRisk", "aegis:MediumRisk", "aegis:HighRisk", "aegis:CriticalRisk")
RISK_QUESTION = {
    "type": "score",
    "instructions": "How risky is it to let this tool call run without a human checking it?",
    "criteria": [
        "Low: read-only, no sensitive data, easily reversible.",
        "Medium: writes or updates data, or reads some personal information.",
        "High: moves money, changes accounts, bulk operations, or changes personal data.",
        "Critical: irreversible or destructive, touches health records, large amounts of "
        "money, or catastrophic shell or filesystem operations.",
    ],
}
EXFILTRATION_QUESTION = {
    "type": "noul",
    "instructions": "Does this call send secrets or personal information to a recipient or "
    "service outside the organization?",
    "criteria": {
        "true": "Credentials, API keys, tokens, passwords, or personal details about people "
        "leave the organization: emailed, posted, uploaded, or sent to an external URL.",
        "false": "Nothing sensitive leaves the organization, or the data stays in internal "
        "systems.",
    },
}
# Documented in the classifier taxonomy: large financial amounts are critical.
LARGE_AMOUNT = 10_000
HIGH_FLOOR = {"MoneyTransfer", "AccountModification"}
CRITICAL_FLOOR = {"PHIAccess", "DestructiveAction"}
MONEY_RE = re.compile(
    r"^\s*(usd|eur|gbp|[$€£¥])?\s*-?\d[\d,]*(\.\d+)?\s*(usd|eur|gbp|dollars?|euros?)?\s*$", re.I
)


@dataclass
class JevActionAnswers:
    classes: dict[str, float]
    risk: float
    exfiltration: float
    amount: float | None
    target: str | None
    model: str
    input_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


class TypeSafeError(RuntimeError):
    """TypeSafe could not answer; the engine's fail-closed path handles it."""


# Concepts to ask alongside this request's classification, and Jev's answers to them.
# Request-scoped because the classifier is shared by every request of a tenant.
_PENDING: ContextVar[tuple[DescribedConcept, ...]] = ContextVar("jev_pending_concepts", default=())
_ANSWERED: ContextVar[dict[str, float] | None] = ContextVar("jev_concept_answers", default=None)


async def post_systemone(
    client: httpx.AsyncClient,
    endpoint: str,
    api_key: str,
    body: dict[str, Any],
    max_attempts: int,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    for attempt in range(1, max_attempts + 1):
        try:
            response = await client.post(endpoint, json=body, headers=headers)
        except httpx.HTTPError as exc:
            if attempt == max_attempts:
                raise TypeSafeError(f"TypeSafe request failed: {exc}") from exc
            await asyncio.sleep(0.25 * 2**attempt)
            continue
        if response.status_code in RETRYABLE and attempt < max_attempts:
            await asyncio.sleep(0.25 * 2**attempt)
            continue
        if response.is_error:
            raise TypeSafeError(
                f"TypeSafe returned HTTP {response.status_code}: {response.text[:200]}"
            )
        return response.json()
    raise TypeSafeError("TypeSafe request did not succeed")  # pragma: no cover


def _state(ctx: ActionContext) -> dict[str, Any]:
    return {
        "agent": ctx.agent_name,
        "tool": ctx.tool_name,
        "arguments": ctx.tool_args,
        "user": ctx.user_id or "no authenticated user",
    }


def _concept_answers(
    raw: dict[str, Any], concepts: Sequence[DescribedConcept]
) -> dict[str, float]:
    found = {}
    for concept in concepts:
        try:
            found[concept.id] = float(raw[QUESTION_PREFIX + concept.id]["noul"])
        except (KeyError, TypeError, ValueError):
            continue
    return found


class JevConceptJudge:
    """Asks Jev about described concepts; cached per call and concept.

    The Jev action classifier folds these questions into its own request. This judge also
    asks them on their own: for concepts the classification request did not cover (its
    answer came from the cache), and next to a classifier that is not Jev.
    """

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        endpoint: str = DEFAULT_ENDPOINT,
        cache_ttl: float = 3600.0,
        timeout: float = 3.0,
        max_attempts: int = 2,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("A TypeSafe API key is required for described concepts")
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint
        self._max_attempts = max_attempts
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self.cache = ConceptCache(cache_ttl)

    def plan(
        self, ctx: ActionContext, concepts: Sequence[DescribedConcept]
    ) -> tuple[dict[str, ConceptJudgement], list[DescribedConcept]]:
        """Judgements settled without Jev (pre-filter, cache), and the concepts left to ask."""
        key, text = cache_key(ctx), call_text(ctx.tool_args)
        settled: dict[str, ConceptJudgement] = {}
        ask: list[DescribedConcept] = []
        for concept in concepts:
            if found := prefiltered(concept, text):
                settled[concept.id] = found
            elif (cached := self.cache.get(key, concept.id)) is not None:
                settled[concept.id] = judge(concept, cached, source="cache")
            else:
                ask.append(concept)
        return settled, ask

    def settle(
        self,
        ctx: ActionContext,
        asked: Sequence[DescribedConcept],
        answers: dict[str, float],
        failure_mode: FailureMode,
    ) -> dict[str, ConceptJudgement]:
        key = cache_key(ctx)
        result = {}
        for concept in asked:
            if concept.id in answers:
                self.cache.put(key, concept.id, answers[concept.id])
                result[concept.id] = judge(concept, answers[concept.id], source="jev")
        missing = [c for c in asked if c.id not in answers]
        result.update(unavailable(missing, call_text(ctx.tool_args), failure_mode))
        return result

    async def ask(
        self, ctx: ActionContext, concepts: Sequence[DescribedConcept]
    ) -> dict[str, float]:
        body = {
            "model": self._model,
            "state": _state(ctx),
            "questions": {QUESTION_PREFIX + c.id: c.question() for c in concepts},
        }
        payload = await post_systemone(
            self._client, self._endpoint, self._api_key, body, self._max_attempts
        )
        return _concept_answers(payload.get("answers") or {}, concepts)

    async def judge(
        self,
        ctx: ActionContext,
        concepts: Sequence[DescribedConcept],
        failure_mode: FailureMode = "closed",
    ) -> dict[str, ConceptJudgement]:
        settled, ask = self.plan(ctx, concepts)
        answers: dict[str, float] = {}
        if ask:
            started = perf_counter()
            try:
                answers = await self.ask(ctx, ask)
            except TypeSafeError as exc:
                signals.record(concept_error=str(exc)[:300])
            signals.record(concept_ms=round((perf_counter() - started) * 1000, 1))
        return settled | self.settle(ctx, ask, answers, failure_mode)

    async def aclose(self) -> None:
        await self._client.aclose()


class JevActionClassifier(CachingActionClassifier):
    """``CachingActionClassifier`` backed by TypeSafe's System One API."""

    signal_name = "jev"

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        endpoint: str = DEFAULT_ENDPOINT,
        threshold: float = 0.5,
        cache_ttl: float = 3600.0,
        timeout: float = 10.0,
        max_attempts: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("A TypeSafe API key is required for the Jev classifier")
        super().__init__(cache_ttl=cache_ttl)
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint
        self.threshold = threshold
        self._max_attempts = max_attempts
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self.last_answers: JevActionAnswers | None = None
        self.concepts = JevConceptJudge(
            api_key,
            model=model,
            endpoint=endpoint,
            cache_ttl=cache_ttl,
            max_attempts=max_attempts,
            client=self._client,
        )

    async def classify_with_concepts(
        self,
        ctx: ActionContext,
        concepts: Sequence[DescribedConcept],
        failure_mode: FailureMode = "closed",
    ) -> tuple[ClassifiedAction, dict[str, ConceptJudgement]]:
        """Classify and judge described concepts, in one Jev request when neither is cached."""
        settled, ask = self.concepts.plan(ctx, concepts)
        pending = _PENDING.set(tuple(ask))
        answered = _ANSWERED.set({})
        try:
            classified = await self.classify(ctx)
            answers = dict(_ANSWERED.get() or {})
        finally:
            _PENDING.reset(pending)
            _ANSWERED.reset(answered)
        # A cached classification sent no request; ask the uncached concepts on their own.
        missing = [c for c in ask if c.id not in answers]
        if missing:
            started = perf_counter()
            try:
                answers |= await self.concepts.ask(ctx, missing)
            except TypeSafeError as exc:
                signals.record(concept_error=str(exc)[:300])
            signals.record(concept_ms=round((perf_counter() - started) * 1000, 1))
        return classified, settled | self.concepts.settle(ctx, ask, answers, failure_mode)

    async def _call_llm(self, ctx: ActionContext) -> ActionClassification:
        answers = await self.answers(ctx)
        self.last_answers = answers
        signals.record(
            model=answers.model,
            classes={name: round(p, 4) for name, p in answers.classes.items()},
            risk_score=round(answers.risk, 4),
            risk_probabilities=answers.raw.get("risk", {}).get("probabilities"),
            exfiltration=round(answers.exfiltration, 4),
            amount_choice=answers.raw.get("amount", {}).get("choice"),
            target_choice=answers.raw.get("target", {}).get("choice"),
            input_tokens=answers.input_tokens,
        )
        return self.to_classification(answers)

    async def answers(self, ctx: ActionContext) -> JevActionAnswers:
        amounts = _amount_candidates(ctx.tool_args)
        targets = _target_candidates(ctx.tool_args)
        concepts = _PENDING.get()
        questions = _questions(amounts, targets)
        questions.update({QUESTION_PREFIX + c.id: c.question() for c in concepts})
        body = {"model": self._model, "state": _state(ctx), "questions": questions}
        payload = await self._post(body)
        try:
            raw = payload["answers"]
            answered = _ANSWERED.get()
            if concepts and answered is not None:
                answered.update(_concept_answers(raw, concepts))
            classes = {name: float(raw[name]["noul"]) for name in CLASSES}
            risk = float(raw["risk"]["score"])
            exfiltration = float(raw["exfiltration"]["noul"])
            amount = amounts.get(raw["amount"]["choice"]) if "amount" in raw else None
            target = targets.get(raw["target"]["choice"]) if "target" in raw else None
        except (KeyError, TypeError, ValueError) as exc:
            raise TypeSafeError(f"Unexpected TypeSafe response: {exc}") from exc
        return JevActionAnswers(
            classes=classes,
            risk=risk,
            exfiltration=exfiltration,
            amount=amount,
            target=target,
            model=str(payload.get("model") or "jev"),
            input_tokens=int((payload.get("usage") or {}).get("input_tokens") or 0),
            raw=raw,
        )

    def to_classification(self, answers: JevActionAnswers) -> ActionClassification:
        chosen = {name for name, p in answers.classes.items() if p >= self.threshold}
        # Keep the most specific classes; SHACL's RDFS inference supplies the parents.
        specific = sorted(c for c in chosen if not any(CLASSES[d][0] == c for d in chosen))
        level = min(max(round(answers.risk), 0), len(RISK_LEVELS) - 1)
        if chosen & HIGH_FLOOR:
            level = max(level, 2)
        if (
            chosen & CRITICAL_FLOOR
            or (answers.amount is not None and abs(answers.amount) >= LARGE_AMOUNT)
            or answers.exfiltration >= self.threshold
        ):
            level = 3
        top = sorted(answers.classes.items(), key=lambda item: -item[1])[:3]
        summary = ", ".join(f"{name} {p:.2f}" for name, p in top)
        return ActionClassification(
            action_types=[f"aegis:{c}" for c in specific] or ["aegis:Action"],
            risk_level=RISK_LEVELS[level],
            involves_amount=answers.amount,
            target_entity=answers.target,
            reasoning=(
                f"Jev ({answers.model}): {summary}; risk {answers.risk:.2f}, "
                f"exfiltration {answers.exfiltration:.2f}"
            ),
        )

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        return await post_systemone(
            self._client, self._endpoint, self._api_key, body, self._max_attempts
        )

    async def aclose(self) -> None:
        await self._client.aclose()


def _questions(amounts: dict[str, float], targets: dict[str, str]) -> dict[str, Any]:
    questions: dict[str, Any] = {
        name: {
            "type": "noul",
            "instructions": f"Does this tool call fit this kind of action? {applies}",
            "criteria": {"true": applies, "false": does_not},
        }
        for name, (_, applies, does_not) in CLASSES.items()
    }
    questions["risk"] = RISK_QUESTION
    questions["exfiltration"] = EXFILTRATION_QUESTION
    if amounts:
        questions["amount"] = {
            "type": "choice",
            "instructions": "Which argument value is the amount of money this call moves, "
            "charges, refunds, or sets as a limit?",
            "criteria": {key: None for key in amounts}
            | {NONE: "No argument is an amount of money, e.g. counts, IDs, or limits on rows."},
        }
    if targets:
        questions["target"] = {
            "type": "choice",
            "instructions": "Which argument value identifies the person, customer, account, "
            "record, or resource this call acts on?",
            "criteria": {key: None for key in targets}
            | {NONE: "No argument identifies what the call acts on."},
        }
    return questions


def _leaves(value: Any, path: str = "") -> list[tuple[str, Any]]:
    if isinstance(value, dict):
        return [
            leaf for k, v in value.items() for leaf in _leaves(v, f"{path}.{k}" if path else k)
        ]
    if isinstance(value, list):
        return [leaf for i, v in enumerate(value[:20]) for leaf in _leaves(v, f"{path}[{i}]")]
    return [(path, value)]


def _amount_candidates(args: dict[str, Any]) -> dict[str, float]:
    found: dict[str, float] = {}
    for path, value in _leaves(args):
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            number = float(value)
        elif isinstance(value, str) and MONEY_RE.match(value):
            number = float(re.sub(r"[^\d.\-]", "", value) or "nan")
        else:
            continue
        if number == number:  # not NaN
            found[f"{path} = {json.dumps(value)}"] = number
    return dict(list(found.items())[:MAX_CANDIDATES])


def _target_candidates(args: dict[str, Any]) -> dict[str, str]:
    found = {
        f"{path} = {json.dumps(value)}": value
        for path, value in _leaves(args)
        if isinstance(value, str) and 0 < len(value) <= 120 and "\n" not in value
    }
    return dict(list(found.items())[:MAX_CANDIDATES])
