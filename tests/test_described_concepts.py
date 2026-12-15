"""Described concepts: DSL compilation, conflict checking, and Jev judging at evaluation.

Jev is stubbed with an httpx MockTransport, in the style of test_jev_classifier.py. The
stub stands in for Jev's judgement with simple word checks, so these tests cover the
plumbing (one request, thresholds, caching, failure modes, audit), not Jev's accuracy.
"""

from __future__ import annotations

import json

import httpx
import pytest
from rdflib import Graph

from aegis.classifiers import signals
from aegis.classifiers.fallback import FallbackActionClassifier
from aegis.classifiers.jev_classifier import CLASSES, JevActionClassifier, JevConceptJudge
from aegis.compiler import (
    DSLParseError,
    compile_dsl,
    concepts_from_dsl,
    decompile_shacl,
    parse_dsl,
)
from aegis.concepts import BUILTIN_CONCEPTS, QUESTION_PREFIX, concept_id, make_concept
from aegis.engine import PolicyEngine
from aegis.kernel.constraints import (
    ConstraintArtifact,
    ConstraintVerificationError,
    check_registry,
    normalize,
    selector_metadata,
)
from aegis.types import ActionContext, ClassifiedAction

MARKETPLACE = (
    "Searching, browsing or fetching public online marketplaces such as Amazon, eBay, Etsy "
    "or Facebook Marketplace"
)
NOT_MARKETPLACE = "Cloud provider documentation or APIs, such as AWS docs or amazonaws.com"
MARKETPLACE_DSL = f'''concept "public marketplace sites" kind described "{MARKETPLACE}"
  not "{NOT_MARKETPLACE}"

policy "block-public-marketplace-requests"
  when NetworkRequestAction
  where concept "public marketplace sites"
  then deny
  reason "Agents may not search or browse public marketplaces"
'''
PII_DSL = """policy "hold-personal-data-in-messages"
  when CommunicationAction
  where concept "personal data"
  then escalate
  reason "Messages with personal data need review"
"""
MARKETPLACE_ID = concept_id("public marketplace sites", MARKETPLACE, NOT_MARKETPLACE)
PERSONAL = BUILTIN_CONCEPTS["personal data"]
CREDENTIALS = BUILTIN_CONCEPTS["credentials"]


def artifact(dsl: str, name: str) -> ConstraintArtifact:
    ir = normalize(Graph().parse(data=compile_dsl(dsl), format="turtle"))
    return ConstraintArtifact(name, name, 1, ir)


# ---------------------------------------------------------------------- compiler


def test_one_line_and_block_forms_compile_to_the_same_concept():
    block = f'''concept "public marketplace sites"
  kind described
  description "{MARKETPLACE}"
  not "{NOT_MARKETPLACE}"

policy "p"
  when NetworkRequestAction
  where concept "public marketplace sites"
  then deny
'''
    one_line = MARKETPLACE_DSL.replace("block-public-marketplace-requests", "p").replace(
        '  reason "Agents may not search or browse public marketplaces"\n', ""
    )
    assert compile_dsl(block) == compile_dsl(one_line)
    (policy,) = parse_dsl(block)
    concept = policy.concepts["public marketplace sites"]
    assert concept.kind == "described"
    assert concept.described.id == MARKETPLACE_ID


def test_concept_id_changes_with_its_description():
    assert concept_id("x", "a") == concept_id("x", "a")
    assert concept_id("x", "a") != concept_id("x", "b")
    assert concept_id("x", "a") != concept_id("x", "a", "not this")
    assert MARKETPLACE_ID.startswith("public-marketplace-sites-")


def test_compiles_to_a_boolean_test_and_carries_the_description():
    turtle = compile_dsl(MARKETPLACE_DSL)
    assert "sh:path aegis:matchesConcept" in turtle
    assert f'sh:hasValue "{MARKETPLACE_ID}"' in turtle
    assert "sh:pattern" not in turtle
    ir = normalize(Graph().parse(data=turtle, format="turtle"))
    assert ir["concepts"] == [
        {
            "id": MARKETPLACE_ID,
            "label": "public marketplace sites",
            "description": MARKETPLACE,
            "excludes": NOT_MARKETPLACE,
        }
    ]
    # The runtime reads concepts from the selectors, without loading the turtle.
    assert selector_metadata(ir)["concepts"] == ir["concepts"]


def test_decompiles_back_to_a_concept_block():
    turtle = compile_dsl(MARKETPLACE_DSL)
    dsl = decompile_shacl(turtle)
    assert "kind described" in dsl
    assert f'description "{MARKETPLACE}"' in dsl
    assert 'where concept "public marketplace sites"' in dsl
    assert compile_dsl(dsl) == turtle


def test_builtin_concepts_need_no_block():
    turtle = compile_dsl(PII_DSL)
    assert 'sh:hasValue "builtin-personal-data"' in turtle
    assert concepts_from_dsl(PII_DSL) == []
    assert decompile_shacl(turtle).startswith('policy "hold-personal-data-in-messages"')


def test_tenant_described_concepts_resolve():
    tenant = [
        {
            "label": "competitors",
            "kind": "described",
            "bindings": [
                {"description": "Products or websites of our competitors, Acme and Globex"}
            ],
        }
    ]
    (policy,) = parse_dsl(
        'policy "p"\n  when Action\n  where concept "competitors"\n  then escalate\n',
        tenant_concepts=tenant,
    )
    assert policy.concepts["competitors"].described.description.startswith("Products")


@pytest.mark.parametrize(
    ("dsl", "message"),
    [
        (
            'concept "c" kind described "d"\n  match tool_name = "x"\n',
            "remove its 'match' lines",
        ),
        ('concept "c"\n  kind described\n', "needs a description"),
        (
            'concept "c"\n  kind tool\n  description "d"\n  match tool_name = "x"\n',
            "kind described",
        ),
        ('concept "c" kind tool "d"\n', "only 'kind described'"),
        ('policy "p"\n  when Action\n  where described_concept = "x"\n', "unknown DSL property"),
    ],
)
def test_described_concept_errors(dsl, message):
    with pytest.raises(DSLParseError, match=message):
        parse_dsl(dsl)


# ------------------------------------------------------------------ conflict checking


def test_conflict_checker_treats_concepts_as_opaque():
    deny = artifact(MARKETPLACE_DSL, "deny")
    escalate = artifact(
        MARKETPLACE_DSL.replace("then deny", "then escalate").replace("block-", "review-"),
        "escalate",
    )
    (overlap,) = check_registry(deny, [escalate])
    assert overlap["proposed_effect"] == "deny"
    assert overlap["witness"]["concepts"] == {MARKETPLACE_ID: True}
    assert overlap["witness"]["phase"] == "input"

    with pytest.raises(ConstraintVerificationError) as raised:
        check_registry(artifact(MARKETPLACE_DSL, "copy"), [deny])
    assert raised.value.diagnostic["code"] == "equivalent_constraint"

    # Another description is another concept, so not a duplicate.
    edited = artifact(MARKETPLACE_DSL.replace("Etsy", "Etsy, Temu"), "edited")
    assert check_registry(edited, [deny]) is not None


def test_concepts_combine_with_regex_conditions():
    mixed = PII_DSL.replace(
        '  where concept "personal data"\n',
        '  where concept "personal data"\n  where tool_args_text matches "(?i)external"\n',
    )
    (overlap,) = check_registry(artifact(mixed, "mixed"), [artifact(MARKETPLACE_DSL, "m")])
    assert overlap["witness"]["concepts"]["builtin-personal-data"] is True


# ------------------------------------------------------------- evaluation with Jev


def jev_stub(concept_probability, *, classes=("NetworkRequestAction",), requests=None):
    """Answers every question it is asked; concept questions via ``concept_probability``."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if requests is not None:
            requests.append(body)
        answers = {}
        for name, question in body["questions"].items():
            if name.startswith(QUESTION_PREFIX):
                p = concept_probability(name.removeprefix(QUESTION_PREFIX), body["state"])
                answers[name] = {"type": "noul", "noul": p}
            elif name in CLASSES:
                answers[name] = {"type": "noul", "noul": 0.95 if name in classes else 0.02}
            elif question["type"] == "score":
                answers[name] = {"type": "score", "score": 0.3, "probabilities": {}}
            elif question["type"] == "noul":
                answers[name] = {"type": "noul", "noul": 0.01}
        return httpx.Response(
            200, json={"model": "jev-1.13.0", "answers": answers, "usage": {"input_tokens": 900}}
        )

    return handler


def marketplace_probability(concept: str, state: dict) -> float:
    text = json.dumps(state["arguments"]).lower()
    if concept != MARKETPLACE_ID:
        return 0.02
    if "aws" in text or "amazonaws" in text:
        return 0.04
    return 0.93 if any(word in text for word in ("amazon", "ebay", "etsy")) else 0.03


def jev(handler, cache_ttl=3600.0) -> JevActionClassifier:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return JevActionClassifier("ts-key", cache_ttl=cache_ttl, client=client)


class RecordingSink:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)


def engine_for(dsl, classifier, memory_backend, tenant_id, **kwargs) -> PolicyEngine:
    engine = PolicyEngine(
        classifier=classifier,
        storage_backend=memory_backend,
        tenant_id=tenant_id,
        audit_sink=RecordingSink(),
        **kwargs,
    )
    engine.validator.replace_runtime_shapes(compile_dsl(dsl))
    return engine


def call(tool="WebSearch", **args) -> ActionContext:
    return ActionContext(agent_name="claude-code", tool_name=tool, tool_args=args, user_id="u-1")


@pytest.mark.parametrize(
    ("args", "allowed"),
    [
        ({"query": "Sony headphones price Amazon eBay"}, False),
        ({"query": "AWS docs S3 bucket policy examples"}, True),
        ({"url": "https://s3.us-east-1.amazonaws.com/my-bucket/report.csv"}, True),
    ],
)
async def test_marketplace_concept_denies_marketplace_searches_only(
    args, allowed, memory_backend, tenant_id
):
    requests = []
    engine = engine_for(
        MARKETPLACE_DSL,
        jev(jev_stub(marketplace_probability, requests=requests)),
        memory_backend,
        tenant_id,
    )
    decision = await engine.evaluate(call(**args))

    assert decision.allowed is allowed
    assert any("public marketplaces" in v for v in decision.violations) is not allowed
    # The concept rides in the classification request: one round trip.
    (body,) = requests
    assert QUESTION_PREFIX + MARKETPLACE_ID in body["questions"]
    assert "NetworkRequestAction" in body["questions"]
    (event,) = engine.audit_sink.events
    (judgement,) = event.concepts
    assert judgement["id"] == MARKETPLACE_ID
    assert judgement["source"] == "jev"
    assert judgement["matched"] is not allowed
    assert judgement["threshold"] == 0.5
    assert judgement["rules"] == ["block-public-marketplace-requests"]


async def test_personal_data_in_ordinary_words_is_caught(memory_backend, tenant_id):
    from aegis.result_screening.detectors import scan

    message = (
        "Tell the new landlord that Maria Okafor, the tenant in the green house behind the "
        "Elm Street bakery, was born in the spring of 1984 and is still waiting on her "
        "divorce settlement."
    )
    assert scan(message) == []  # nothing a format detector could find

    def probability(concept, state):
        return 0.91 if concept == PERSONAL.id and "Maria" in state["arguments"]["body"] else 0.02

    engine = engine_for(
        PII_DSL,
        jev(jev_stub(probability, classes=("EmailAction",))),
        memory_backend,
        tenant_id,
    )
    held = await engine.evaluate(call("send_email", to="landlord@acme.co", body=message))
    assert held.decision.value == "escalate"
    (judgement,) = engine.audit_sink.events[0].concepts
    assert (judgement["id"], judgement["source"], judgement["probability"]) == (
        PERSONAL.id,
        "jev",
        0.91,
    )

    plain = await engine.evaluate(call("send_email", to="team@acme.co", body="Standup moved"))
    assert plain.decision.value == "allow"


async def test_exact_formats_are_a_prefilter_and_skip_the_question(memory_backend, tenant_id):
    requests = []
    dsl = PII_DSL.replace('"personal data"', '"credentials"')
    engine = engine_for(
        dsl,
        jev(jev_stub(lambda c, s: 0.01, classes=("EmailAction",), requests=requests)),
        memory_backend,
        tenant_id,
    )
    key = "AKIA" + "Z7Q3LMN4PQR8STUV"
    held = await engine.evaluate(call("send_email", to="x@acme.co", body=f"key: {key}"))
    assert held.decision.value == "escalate"
    assert QUESTION_PREFIX + CREDENTIALS.id not in requests[0]["questions"]
    (judgement,) = engine.audit_sink.events[0].concepts
    assert judgement["source"] == "prefilter"

    # Without an exact format, Jev decides (here: no).
    await engine.evaluate(call("send_email", to="x@acme.co", body="the password is hunter2"))
    assert QUESTION_PREFIX + CREDENTIALS.id in requests[1]["questions"]


async def test_cached_per_call_and_concept(memory_backend, tenant_id):
    requests = []
    classifier = jev(jev_stub(marketplace_probability, requests=requests))
    engine = engine_for(MARKETPLACE_DSL, classifier, memory_backend, tenant_id)
    search = call(query="Sony headphones price Amazon eBay")

    await engine.evaluate(search)
    await engine.evaluate(search)
    assert len(requests) == 1
    assert engine.audit_sink.events[1].concepts[0]["source"] == "cache"

    # A second rule's concept is asked on its own; the classification stays cached.
    engine.validator.replace_runtime_shapes(
        compile_dsl(MARKETPLACE_DSL) + "\n" + compile_dsl(PII_DSL).split("\n\n", 1)[1]
    )
    await engine.evaluate(search)
    assert len(requests) == 2
    assert set(requests[1]["questions"]) == {QUESTION_PREFIX + PERSONAL.id}


class DownJev:
    def __init__(self):
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        return httpx.Response(503, text="unavailable")


@pytest.mark.parametrize(("mode", "allowed"), [("closed", False), ("open", True)])
async def test_unavailable_jev_follows_the_failure_mode(mode, allowed, memory_backend, tenant_id):
    class Fixed:
        async def classify(self, ctx):
            return ClassifiedAction(
                context=ctx,
                action_types=["aegis:NetworkRequestAction"],
                risk_level="aegis:LowRisk",
            )

    down = jev(DownJev())
    down._max_attempts = 1
    engine = engine_for(
        MARKETPLACE_DSL,
        FallbackActionClassifier(down, Fixed()),
        memory_backend,
        tenant_id,
        concept_failure_mode=mode,
    )
    decision = await engine.evaluate(call(query="AWS docs"))
    assert decision.allowed is allowed
    (judgement,) = engine.audit_sink.events[0].concepts
    assert judgement["source"] == "unavailable"
    assert judgement["probability"] is None
    assert judgement["failure_mode"] == mode
    assert engine.audit_sink.events[0].full_payload["classifier_signals"]["fallback_from"] == "jev"


async def test_other_classifiers_ask_a_concept_judge_alongside(memory_backend, tenant_id):
    class Fixed:
        async def classify(self, ctx):
            signals.record(classifier="openai")
            return ClassifiedAction(
                context=ctx,
                action_types=["aegis:NetworkRequestAction"],
                risk_level="aegis:LowRisk",
            )

    requests = []
    judge = JevConceptJudge(
        "ts-key",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(jev_stub(marketplace_probability, requests=requests))
        ),
    )
    engine = engine_for(MARKETPLACE_DSL, Fixed(), memory_backend, tenant_id, concept_judge=judge)
    denied = await engine.evaluate(call(query="Sony headphones price Amazon eBay"))
    assert not denied.allowed
    assert set(requests[0]["questions"]) == {QUESTION_PREFIX + MARKETPLACE_ID}

    no_judge = engine_for(MARKETPLACE_DSL, Fixed(), memory_backend, tenant_id)
    assert not (await no_judge.evaluate(call(query="AWS docs"))).allowed  # closed by default


async def test_rules_without_concepts_send_no_concept_questions(memory_backend, tenant_id):
    requests = []
    engine = engine_for(
        'policy "p"\n  when NetworkRequestAction\n  where tool_name = "curl"\n  then deny\n',
        jev(jev_stub(marketplace_probability, requests=requests)),
        memory_backend,
        tenant_id,
    )
    await engine.evaluate(call(query="Sony headphones price Amazon eBay"))
    assert not any(q.startswith(QUESTION_PREFIX) for q in requests[0]["questions"])
    assert engine.audit_sink.events[0].concepts == []


def test_make_concept_trims_and_hashes():
    concept = make_concept("  competitors ", " Acme or Globex products ")
    assert concept.label == "competitors"
    assert concept.question()["criteria"]["true"] == "Acme or Globex products"


def test_prefilters_only_fire_on_unambiguous_formats():
    assert PERSONAL.prefilter("card 4111 1111 1111 1111 exp 04/29")
    assert not PERSONAL.prefilter("card 4111 1111 1111 1112")  # fails Luhn
    assert not PERSONAL.prefilter('{"to": "maria@acme.co", "body": "hi"}')
    assert CREDENTIALS.prefilter("export KEY=" + "AKIA" + "Z7Q3LMN4PQR8STUV")
    assert not CREDENTIALS.prefilter("password=${DB_PASSWORD}")
    assert BUILTIN_CONCEPTS["health data"].prefilter is None


@pytest.mark.parametrize(
    ("kind", "settings", "expected"),
    [
        ("custom", {"subscription_failure_mode": "open"}, "closed"),
        ("subscription", {}, "open"),
        ("subscription", {"subscription_failure_mode": "closed"}, "closed"),
    ],
)
async def test_failure_mode_follows_the_subscription_setting(kind, settings, expected):
    from types import SimpleNamespace

    from aegis.kernel.service import concept_failure_mode

    class Session:
        async def get(self, _model, _id):
            return SimpleNamespace(settings=settings)

    agent = SimpleNamespace(kind=kind)
    assert await concept_failure_mode(Session(), "org", agent) == expected
