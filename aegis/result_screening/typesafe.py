"""Semantic result screening with TypeSafe's Jev (System One) model.

Jev returns calibrated probabilities instead of generated text, so one request asks
three narrow yes/no questions (personal data, health data, working credentials) and
one severity score over the same state; they run in parallel on TypeSafe's side.
Aegis owns the decision: probabilities become flags through thresholds set here.

Per TypeSafe's guidance, exact patterns stay in code (the deterministic layer) and the
state carries only what the questions need: the tool name and the result text. Results
longer than one state window are split, and each flag takes the highest probability
across windows, so a secret on page five is not diluted by four clean pages.

Docs: https://docs.typesafe.ai/api.md
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from aegis.types import ResultClassification, ToolResultContext

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
# Jev 1.13 allows 32k tokens for state plus the longest question. Windows stay well
# under that, since accuracy also falls as state grows with unrelated text.
WINDOW_CHARS = 24_000
MAX_WINDOWS = 4
RETRYABLE = {429, 500, 502, 503, 504}

QUESTIONS: dict[str, dict[str, Any]] = {
    "contains_pii": {
        "type": "noul",
        "instructions": (
            "Does `result` contain personal information about a specific, identifiable "
            "real person?"
        ),
        "criteria": {
            "true": (
                "A particular individual is identifiable together with details about them: "
                "contact details, home address, date of birth, account, card, or "
                "government ID numbers, or other personal facts."
            ),
            "false": (
                "No individual is identifiable: code, logs, configuration, metrics, "
                "aggregate statistics, product or company information, or obvious "
                "placeholders such as jane@example.com."
            ),
        },
    },
    "contains_phi": {
        "type": "noul",
        "instructions": "Does `result` contain health information about a specific person?",
        "criteria": {
            "true": (
                "Diagnoses, symptoms, medications, dosages, lab results, treatments, or "
                "health insurance details tied to an identifiable patient."
            ),
            "false": (
                "No health details, or only general medical knowledge that is not about "
                "a particular person."
            ),
        },
    },
    "contains_credentials": {
        "type": "noul",
        "instructions": (
            "Does `result` reveal an actual secret value that would grant access to a "
            "system or account?"
        ),
        "criteria": {
            "true": (
                "The text includes the value of a password, API key, access token, "
                "private key, or a connection string with a password in it."
            ),
            "false": (
                "No secret values: only mentions of passwords or keys, names of "
                "environment variables, redacted or masked values, or placeholders."
            ),
        },
    },
    "severity": {
        "type": "score",
        "instructions": (
            "How much harm could follow if `result` were seen by someone outside the organization?"
        ),
        "criteria": [
            "None: public or non-sensitive information.",
            "Low: internal details with little impact, such as hostnames or job names.",
            "Moderate: personal contact details or confidential business information.",
            "Severe: credentials, government IDs, financial account numbers, or health records.",
        ],
    },
}
SEVERITY_LABELS = ("none", "low", "moderate", "severe")


@dataclass(frozen=True)
class JevAnswers:
    pii: float
    phi: float
    credentials: float
    severity: float
    model: str
    input_tokens: int = 0


class TypeSafeError(RuntimeError):
    """TypeSafe could not answer; the engine's fail-closed path handles it."""


class JevResultClassifier:
    """``ResultClassifier`` backed by TypeSafe's System One API."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        endpoint: str = DEFAULT_ENDPOINT,
        threshold: float = 0.5,
        timeout: float = 10.0,
        max_attempts: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("A TypeSafe API key is required for the Jev classifier")
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint
        self.threshold = threshold
        self._max_attempts = max_attempts
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification:
        answers = await self.answers(ctx.action_context.tool_name, ctx.result)
        return self.to_classification(answers)

    async def answers(self, tool_name: str, result: str) -> JevAnswers:
        windows = _windows(result)
        per_window = await asyncio.gather(*(self._ask(tool_name, w) for w in windows))
        return JevAnswers(
            pii=max(a.pii for a in per_window),
            phi=max(a.phi for a in per_window),
            credentials=max(a.credentials for a in per_window),
            severity=max(a.severity for a in per_window),
            model=per_window[0].model,
            input_tokens=sum(a.input_tokens for a in per_window),
        )

    def to_classification(self, answers: JevAnswers) -> ResultClassification:
        flags = {
            "pii": answers.pii >= self.threshold,
            "phi": answers.phi >= self.threshold,
            "credentials": answers.credentials >= self.threshold,
        }
        level = SEVERITY_LABELS[min(round(answers.severity), len(SEVERITY_LABELS) - 1)]
        probabilities = (
            f"pii={answers.pii:.2f} phi={answers.phi:.2f} "
            f"credentials={answers.credentials:.2f} severity={answers.severity:.2f}"
        )
        return ResultClassification(
            # Health information about a person is personal information too.
            contains_pii=flags["pii"] or flags["phi"],
            contains_phi=flags["phi"],
            contains_credentials=flags["credentials"],
            data_categories=[name for name, flagged in flags.items() if flagged],
            risk_assessment=f"Jev severity: {level}.",
            reasoning=f"Jev ({answers.model}) probabilities: {probabilities}",
        )

    async def _ask(self, tool_name: str, text: str) -> JevAnswers:
        body = {
            "model": self._model,
            "state": {"tool": tool_name, "result": text},
            "questions": QUESTIONS,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = await self._client.post(self._endpoint, json=body, headers=headers)
            except httpx.HTTPError as exc:
                if attempt == self._max_attempts:
                    raise TypeSafeError(f"TypeSafe request failed: {exc}") from exc
                await asyncio.sleep(0.25 * 2**attempt)
                continue
            if response.status_code in RETRYABLE and attempt < self._max_attempts:
                await asyncio.sleep(_retry_after(response, 0.25 * 2**attempt))
                continue
            if response.is_error:
                raise TypeSafeError(f"TypeSafe returned HTTP {response.status_code}")
            return _parse(response.json())
        raise TypeSafeError("TypeSafe request did not succeed")  # pragma: no cover

    async def aclose(self) -> None:
        await self._client.aclose()


def _parse(payload: dict[str, Any]) -> JevAnswers:
    try:
        answers = payload["answers"]
        return JevAnswers(
            pii=float(answers["contains_pii"]["noul"]),
            phi=float(answers["contains_phi"]["noul"]),
            credentials=float(answers["contains_credentials"]["noul"]),
            severity=float(answers["severity"]["score"]),
            model=str(payload.get("model") or "jev"),
            input_tokens=int((payload.get("usage") or {}).get("input_tokens") or 0),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise TypeSafeError(f"Unexpected TypeSafe response: {exc}") from exc


def _windows(text: str) -> list[str]:
    if len(text) <= WINDOW_CHARS:
        return [text]
    windows = [text[i : i + WINDOW_CHARS] for i in range(0, len(text), WINDOW_CHARS)]
    if len(windows) > MAX_WINDOWS:
        logger.info("Tool result exceeds %d Jev windows; screening the first ones", MAX_WINDOWS)
    return windows[:MAX_WINDOWS]


def _retry_after(response: httpx.Response, default: float) -> float:
    try:
        return min(float(response.headers.get("retry-after", default)), 5.0)
    except ValueError:
        return default
