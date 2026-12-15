"""Classifier fallback, OpenAI reasoning settings, and per-request classifier signals."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from aegis.classifiers import create_action_classifier, signals
from aegis.classifiers.base import ActionClassification
from aegis.classifiers.fallback import FallbackActionClassifier
from aegis.classifiers.jev_classifier import CLASSES, JevActionClassifier
from aegis.classifiers.openai_classifier import OpenAIActionClassifier
from aegis.engine import PolicyEngine
from aegis.types import ActionContext, ClassifiedAction


def ctx(tool="read_file", **args) -> ActionContext:
    return ActionContext(agent_name="agent", tool_name=tool, tool_args=args, user_id="u-1")


def jev_answers(top: str, risk: float = 0.2) -> dict:
    answers = {name: {"type": "noul", "noul": 0.95 if name == top else 0.03} for name in CLASSES}
    answers["risk"] = {"type": "score", "score": risk, "probabilities": {"0": 1.0}}
    answers["exfiltration"] = {"type": "noul", "noul": 0.01}
    return {"model": "jev-1.13.0", "answers": answers, "usage": {"input_tokens": 1900}}


class Failing:
    async def classify(self, ctx):
        signals.record(classifier="jev")
        raise RuntimeError("TypeSafe returned HTTP 529")


class Fixed:
    def __init__(self, types):
        self.types = types

    async def classify(self, ctx):
        signals.record(classifier="openai", model="gpt-6-luna")
        return ClassifiedAction(context=ctx, action_types=self.types, risk_level="aegis:LowRisk")


class FakeResponses:
    def __init__(self):
        self.kwargs = None

    async def parse(self, **kwargs):
        self.kwargs = kwargs
        parsed = ActionClassification(
            action_types=["aegis:FileAccessAction"], risk_level="aegis:LowRisk", reasoning="r"
        )
        usage = SimpleNamespace(input_tokens=300, output_tokens=40)
        return SimpleNamespace(output_parsed=parsed, usage=usage)


class RecordingSink:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)


async def test_fallback_classifies_when_primary_fails_and_records_why():
    signals.reset()
    result = await FallbackActionClassifier(Failing(), Fixed(["aegis:Action"])).classify(ctx())
    assert result.action_types == ["aegis:Action"]
    recorded = signals.current()
    assert recorded["fallback_from"] == "jev"
    assert "529" in recorded["fallback_error"]
    assert recorded["classifier"] == "openai"


async def test_fallback_propagates_when_both_fail():
    with pytest.raises(RuntimeError):
        await FallbackActionClassifier(Failing(), Failing()).classify(ctx())


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-6-luna", {"effort": "none"}),
        ("gpt-5.4-nano", {"effort": "none"}),
        ("gpt-4.1-nano", None),
    ],
)
async def test_openai_sends_reasoning_effort_only_to_reasoning_models(model, expected):
    fake = FakeResponses()
    classifier = OpenAIActionClassifier(
        model=model, cache_ttl=0, client=SimpleNamespace(responses=fake)
    )
    await classifier.classify(ctx(path="a.py"))
    assert fake.kwargs.get("reasoning") == expected
    assert fake.kwargs["model"] == model


def test_factory_wraps_jev_with_openai_fallback(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-key")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("AEGIS_CLASSIFIER_FALLBACK", raising=False)
    built = create_action_classifier("jev")
    assert isinstance(built, FallbackActionClassifier)
    assert isinstance(built.primary, JevActionClassifier)
    assert built.primary._max_attempts == 2
    assert isinstance(built.fallback, OpenAIActionClassifier)
    assert built.fallback._model == "gpt-6-luna"

    monkeypatch.setenv("AEGIS_CLASSIFIER_FALLBACK", "none")
    assert isinstance(create_action_classifier("jev"), JevActionClassifier)
    monkeypatch.delenv("AEGIS_CLASSIFIER_FALLBACK")
    monkeypatch.delenv("OPENAI_API_KEY")
    assert isinstance(create_action_classifier("jev"), JevActionClassifier)


async def test_audit_events_carry_each_requests_own_signals(memory_backend, tenant_id):
    tops = {"read_file": "FileAccessAction", "transfer_funds": "MoneyTransfer"}
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        tool = json.loads(request.content)["state"]["tool"]
        if tool == "read_file":
            # Let the other request finish classifying first.
            await asyncio.wait_for(release.wait(), timeout=10)
        else:
            release.set()
        return httpx.Response(200, json=jev_answers(tops[tool]))

    jev = JevActionClassifier(
        "ts-key", cache_ttl=0, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    sink = RecordingSink()
    engine = PolicyEngine(
        classifier=jev, storage_backend=memory_backend, tenant_id=tenant_id, audit_sink=sink
    )
    await asyncio.gather(
        engine.evaluate(ctx("read_file", path="a.py")),
        engine.evaluate(ctx("transfer_funds", amount=5, to="ACC-1")),
    )

    by_tool = {e.tool_name: e.full_payload["classifier_signals"] for e in sink.events}
    for tool, top in tops.items():
        recorded = by_tool[tool]
        assert recorded["classifier"] == "jev"
        assert recorded["model"] == "jev-1.13.0"
        assert recorded["classes"][top] == 0.95
        assert max(recorded["classes"], key=recorded["classes"].get) == top
