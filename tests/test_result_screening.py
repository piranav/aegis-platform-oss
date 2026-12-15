"""Tool-result screening: deterministic detectors, layering, factory, and the Jev client."""

from __future__ import annotations

import json

import httpx
import pytest

from aegis.output_classifier import OutputClassifier, create_output_classifier
from aegis.result_screening import (
    DeterministicResultClassifier,
    LayeredResultClassifier,
    scan,
)
from aegis.result_screening.detectors import mask
from aegis.result_screening.typesafe import (
    MAX_WINDOWS,
    WINDOW_CHARS,
    JevResultClassifier,
    TypeSafeError,
)
from aegis.types import ActionContext, ResultClassification, ToolResultContext
from tests.fixtures.result_screening_cases import CARD, CASES, GITHUB_TOKEN, IBAN, ORDER_ID


def ctx(result: str, tool: str = "files.read") -> ToolResultContext:
    return ToolResultContext(
        action_context=ActionContext(agent_name="a", tool_name=tool, tool_args={}), result=result
    )


# --------------------------------------------------------------------------- detectors


@pytest.mark.parametrize(
    ("text", "category"),
    [
        (f"token={GITHUB_TOKEN}", "github_token"),
        ("postgres://app:S3cure!pass2026@db.internal:5432/prod", "connection_string_password"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private_key"),
        ("SSN 512-73-9041", "ssn"),
        (f"card {CARD}", "credit_card"),
        (f"IBAN {IBAN}", "iban"),
        ("mail priya.raman@harbourline.co", "email"),
        ("call +1 415 830 2291", "phone"),
    ],
)
def test_detectors_find_structured_secrets_and_identifiers(text, category):
    assert [f.category for f in scan(text)] == [category]


@pytest.mark.parametrize(
    "text",
    [
        "SSN 000-12-3456 and 900-12-3456",  # never-issued areas
        f"order {ORDER_ID}",  # fails the card checksum
        "password: ********\napi_key: <redacted>\ntoken: ${TOKEN}",
        'api_key = os.environ["OPENAI_API_KEY"]',
        "export OPENAI_API_KEY=your-api-key-here",
        "AKIAIOSFODNN7EXAMPLE",
        "contact jane@example.com or ops@service.test",
        "postgres://app:${DB_PASSWORD}@db:5432/prod",
    ],
)
def test_detectors_ignore_placeholders_references_and_invalid_numbers(text):
    assert scan(text) == []


def test_findings_are_masked_and_do_not_overlap():
    findings = scan(f"https://x-access-token:{GITHUB_TOKEN}@github.com/acme/api.git")
    assert [f.category for f in findings] == ["github_token"]
    assert GITHUB_TOKEN not in findings[0].preview
    assert mask("abc") == "•••"


async def test_deterministic_classifier_maps_findings_to_policy_flags():
    result = await DeterministicResultClassifier().classify_result(
        ctx("Employee SSN 512-73-9041, email m.delaney@harbourline.co")
    )
    assert (result.contains_pii, result.contains_credentials, result.contains_phi) == (
        True,
        True,  # SSNs are credential-like under the output policies
        False,
    )
    assert result.data_categories == ["email", "ssn"]
    assert "512-73-9041" not in result.reasoning


def test_detectors_are_precise_on_the_benchmark_set():
    """Structured detection must not raise credential false alarms on the traps."""

    for case in CASES:
        found = {f.category for f in scan(case.result)}
        if not case.credentials:
            credential_hits = found - {"email", "phone", "credit_card", "iban"}
            assert not credential_hits, (case.id, credential_hits)


# ---------------------------------------------------------------------------- layering


class Fixed:
    def __init__(self, classification=None, error=None):
        self.classification, self.error, self.calls = classification, error, 0

    async def classify_result(self, _ctx):
        self.calls += 1
        if self.error:
            raise self.error
        return self.classification


async def test_layered_unions_flags_and_keeps_both_explanations():
    semantic = Fixed(
        ResultClassification(contains_phi=True, data_categories=["diagnosis"], reasoning="llm")
    )
    result = await LayeredResultClassifier(semantic=semantic).classify_result(
        ctx("SSN 512-73-9041. Diagnosis: asthma")
    )
    assert (result.contains_pii, result.contains_phi, result.contains_credentials) == (
        True,
        True,
        True,
    )
    assert result.data_categories == ["ssn", "diagnosis"]
    assert "llm" in result.reasoning


async def test_semantic_failure_propagates_so_the_engine_fails_closed():
    layered = LayeredResultClassifier(semantic=Fixed(error=RuntimeError("down")))
    with pytest.raises(RuntimeError):
        await layered.classify_result(ctx("hello"))


def test_factory_picks_layers_from_settings():
    offline = create_output_classifier(provider="pattern", model=None, api_key=None)
    assert isinstance(offline, LayeredResultClassifier) and offline.semantic is None

    llm = create_output_classifier(provider="openai", model=None, api_key="sk-test")
    assert isinstance(llm.semantic, OutputClassifier)

    jev = create_output_classifier(
        provider="pattern", model=None, api_key=None, semantic="typesafe", typesafe_api_key="k"
    )
    assert isinstance(jev.semantic, JevResultClassifier)
    with pytest.raises(ValueError):
        create_output_classifier(provider="pattern", model=None, api_key=None, semantic="typesafe")


# ----------------------------------------------------------------------------- Jev


def jev_response(pii=0.1, phi=0.05, credentials=0.02, severity=0.4, tokens=500):
    return {
        "model": "jev-1.13.0",
        "answers": {
            "contains_pii": {"type": "noul", "noul": pii},
            "contains_phi": {"type": "noul", "noul": phi},
            "contains_credentials": {"type": "noul", "noul": credentials},
            "severity": {"type": "score", "score": severity, "confidence": 0.8},
        },
        "usage": {"input_tokens": tokens, "output_tokens": 20},
    }


def jev_client(handler) -> JevResultClassifier:
    return JevResultClassifier(
        "ts-key", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def test_jev_request_shape_and_threshold_mapping():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=jev_response(pii=0.91, phi=0.72, severity=2.6))

    result = await jev_client(handler).classify_result(ctx("Patient note ...", tool="ehr.get"))

    body = json.loads(seen[0].content)
    assert seen[0].url == "https://api.typesafe.ai/v1/systemone"
    assert seen[0].headers["authorization"] == "Bearer ts-key"
    assert body["model"] == "jev-latest"
    assert body["state"] == {"tool": "ehr.get", "result": "Patient note ..."}
    assert {q["type"] for q in body["questions"].values()} == {"noul", "score"}
    assert (result.contains_pii, result.contains_phi, result.contains_credentials) == (
        True,
        True,
        False,
    )
    assert result.risk_assessment == "Jev severity: severe."
    assert "pii=0.91" in result.reasoning and "jev-1.13.0" in result.reasoning


async def test_jev_splits_long_results_and_takes_the_highest_probability():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["state"]["result"])
        secret = "BEGIN" in calls[-1]
        return httpx.Response(200, json=jev_response(credentials=0.97 if secret else 0.01))

    long_text = "x" * (WINDOW_CHARS * 2) + "-----BEGIN PRIVATE KEY-----" + "y" * WINDOW_CHARS * 10
    answers = await jev_client(handler).answers("files.read", long_text)
    assert len(calls) == MAX_WINDOWS
    assert answers.credentials == 0.97
    assert answers.input_tokens == 500 * MAX_WINDOWS


async def test_jev_retries_transient_errors_then_raises():
    statuses = iter([429, 200])

    def flaky(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return httpx.Response(status, json=jev_response() if status == 200 else {})

    assert (await jev_client(flaky).answers("t", "text")).pii == 0.1

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "bad key"})

    with pytest.raises(TypeSafeError, match="401"):
        await jev_client(broken).answers("t", "text")

    def malformed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": {}})

    with pytest.raises(TypeSafeError, match="Unexpected"):
        await jev_client(malformed).answers("t", "text")
