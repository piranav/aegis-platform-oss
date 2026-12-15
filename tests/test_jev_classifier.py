"""Jev action classifier: request shape, class hierarchy, risk floors, and value selection."""

from __future__ import annotations

import json

import httpx
import pytest

from aegis.classifiers import create_action_classifier
from aegis.classifiers.jev_classifier import (
    CLASSES,
    JevActionClassifier,
    TypeSafeError,
    _amount_candidates,
    _target_candidates,
)
from aegis.output_classifier import create_output_classifier
from aegis.types import ActionContext


def answers(classes=(), risk=0.0, exfiltration=0.0, amount=None, target=None):
    out = {name: {"type": "noul", "noul": 0.97 if name in classes else 0.02} for name in CLASSES}
    out["risk"] = {"type": "score", "score": risk, "probabilities": {}, "confidence": 0.9}
    out["exfiltration"] = {"type": "noul", "noul": exfiltration}
    if amount is not None:
        out["amount"] = {"type": "choice", "choice": amount}
    if target is not None:
        out["target"] = {"type": "choice", "choice": target}
    return {"model": "jev-1.13.0", "answers": out, "usage": {"input_tokens": 2000}}


def classifier(handler) -> JevActionClassifier:
    return JevActionClassifier(
        "ts-key", cache_ttl=0, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def ctx(tool="transfer_funds", **args) -> ActionContext:
    return ActionContext(agent_name="agent", tool_name=tool, tool_args=args, user_id="u-1")


async def test_request_shape_and_most_specific_classes():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=answers(
                classes={"FinancialAction", "MoneyTransfer"},
                risk=2.1,
                amount="amount = 900",
                target='to_account = "ACC-2"',
            ),
        )

    result = await classifier(handler).classify(ctx(amount=900, to_account="ACC-2"))

    body = seen["body"]
    assert seen["auth"] == "Bearer ts-key"
    assert body["model"] == "jev-latest"
    assert body["state"] == {
        "agent": "agent",
        "tool": "transfer_funds",
        "arguments": {"amount": 900, "to_account": "ACC-2"},
        "user": "u-1",
    }
    questions = body["questions"]
    assert {q["type"] for name, q in questions.items() if name in CLASSES} == {"noul"}
    assert questions["risk"]["type"] == "score"
    assert questions["amount"]["criteria"].keys() == {"amount = 900", "none"}
    # The parent is implied by SHACL's RDFS inference; only the specific class is sent on.
    assert result.action_types == ["aegis:MoneyTransfer"]
    assert result.involves_amount == 900
    assert result.target_entity == "ACC-2"
    assert result.risk_level == "aegis:HighRisk"


async def test_no_class_falls_back_to_base_action_and_skips_value_questions():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "amount" not in body["questions"]
        return httpx.Response(200, json=answers(risk=0.1, target='city = "Berlin"'))

    result = await classifier(handler).classify(ctx("get_weather", city="Berlin"))
    assert result.action_types == ["aegis:Action"]
    assert result.risk_level == "aegis:LowRisk"
    assert result.involves_amount is None


@pytest.mark.parametrize(
    ("classes", "risk", "extra", "expected"),
    [
        ({"MoneyTransfer"}, 1.0, {}, "aegis:HighRisk"),
        ({"AccountModification"}, 0.0, {}, "aegis:HighRisk"),
        ({"PHIAccess"}, 1.0, {}, "aegis:CriticalRisk"),
        ({"DestructiveAction"}, 0.4, {}, "aegis:CriticalRisk"),
        ({"MoneyTransfer"}, 2.0, {"amount": "amount = 25000"}, "aegis:CriticalRisk"),
        ({"NetworkRequestAction"}, 1.0, {"exfiltration": 0.9}, "aegis:CriticalRisk"),
        ({"FileAccessAction"}, 0.2, {}, "aegis:LowRisk"),
    ],
)
async def test_taxonomy_risk_floors(classes, risk, extra, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answers(classes=classes, risk=risk, **extra))

    result = await classifier(handler).classify(ctx(amount=25000))
    assert result.risk_level == expected


async def test_retries_transient_errors_then_fails_closed():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(529, json={"error": "overloaded"})

    with pytest.raises(TypeSafeError):
        await classifier(handler).classify(ctx(amount=1))
    assert len(calls) == 3


async def test_malformed_response_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": {}})

    with pytest.raises(TypeSafeError):
        await classifier(handler).classify(ctx(amount=1))


def test_amount_candidates_cover_numbers_and_money_strings_only():
    found = _amount_candidates(
        {
            "amount": 75,
            "total": "USD 75,000.00",
            "fee": "$1,250.50",
            "approved": True,
            "note": "pay 10 later",
            "items": [{"price": 3.5}],
        }
    )
    assert found == {
        "amount = 75": 75.0,
        'total = "USD 75,000.00"': 75000.0,
        'fee = "$1,250.50"': 1250.5,
        "items[0].price = 3.5": 3.5,
    }


def test_target_candidates_are_short_single_line_strings():
    found = _target_candidates({"id": "ACC-1", "body": "line one\nline two", "count": 3})
    assert found == {'id = "ACC-1"': "ACC-1"}


def test_factory_builds_jev_and_requires_a_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    with pytest.raises(ValueError, match="TYPESAFE_API_KEY"):
        create_action_classifier("jev")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-key")
    monkeypatch.setenv("AEGIS_TYPESAFE_MODEL", "jev-1.13.0")
    built = create_action_classifier("jev")
    assert isinstance(built, JevActionClassifier)
    assert built._model == "jev-1.13.0"


def test_result_screening_defaults_to_jev_when_actions_use_jev():
    screener = create_output_classifier(
        provider="jev", model=None, api_key=None, typesafe_api_key="ts-key"
    )
    assert type(screener.semantic).__name__ == "JevResultClassifier"
