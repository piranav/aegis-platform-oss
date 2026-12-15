"""Output evaluation pipeline demo (NN-5).

Demonstrates the two-stage governance pipeline: input evaluation + output
evaluation.  A ``lookup_customer`` tool is *allowed* at the input stage
(the intent is legitimate), but its RESULT contains SSN data that is caught
and blocked at the output stage.

Usage:
    **Input** classification needs at least one action classifier key (see
    ``examples/06_action_classifiers.py``). **Output** classification uses the
    OpenAI Responses API by default — set ``OPENAI_API_KEY`` unless you pass a
    custom ``output_classifier`` to :class:`~aegis.engine.PolicyEngine`.

    export OPENAI_API_KEY=sk-...
    python examples/05_output_eval.py
"""

import asyncio
import json

from _storage import engine_kwargs, prepare_storage

from aegis import ActionContext, PolicyEngine

CUSTOMER_DB = {
    "C-1001": {
        "name": "Alice Johnson",
        "email": "alice@example.com",
        "phone": "+1-555-0199",
        "ssn": "123-45-6789",
        "address": "742 Evergreen Terrace, Springfield",
    },
    "C-1002": {
        "name": "Bob Smith",
        "email": "bob@example.com",
        "phone": "+1-555-0200",
    },
}

WEATHER_DB = {
    "London": {"city": "London", "temp": "18C", "conditions": "overcast"},
    "Tokyo": {"city": "Tokyo", "temp": "26C", "conditions": "sunny"},
}


def lookup_customer(customer_id: str) -> str:
    """Simulate a customer database lookup (returns raw record with SSN)."""
    record = CUSTOMER_DB.get(customer_id, {"error": "not found"})
    return json.dumps(record)


def get_weather(city: str) -> str:
    """Simulate a weather lookup (no sensitive data)."""
    record = WEATHER_DB.get(city, {"city": city, "temp": "N/A"})
    return json.dumps(record)


async def main():
    engine = PolicyEngine(**engine_kwargs())
    await prepare_storage(engine.storage_backend)

    # ── Scenario 1: lookup_customer with SSN in result ────────────────
    print("=" * 70)
    print("Scenario 1: lookup_customer → result contains SSN")
    print("=" * 70)

    ctx1 = ActionContext(
        agent_name="support-agent",
        tool_name="lookup_customer",
        tool_args={"customer_id": "C-1001"},
        user_id="user-1",
    )

    input_decision = await engine.evaluate(ctx1)
    print(f"  Input eval  : {input_decision.decision.value.upper()}")
    print(f"  Action ID   : {input_decision.action_id}")

    result1 = lookup_customer("C-1001")
    print(f"  Tool result : {result1}")

    output_decision = await engine.evaluate_result(ctx1, result1, input_decision)
    print(f"  Output eval : {output_decision.decision.value.upper()}")
    if output_decision.result_classification:
        rc = output_decision.result_classification
        print(
            f"    PII={rc.contains_pii}  PHI={rc.contains_phi}  "
            f"Credentials={rc.contains_credentials}"
        )
        print(f"    Categories: {rc.data_categories}")
        print(f"    Reasoning : {rc.reasoning}")
    if output_decision.violations:
        print(f"    Violations: {output_decision.violations}")
    print()

    # ── Scenario 2: get_weather — clean result ────────────────────────
    print("=" * 70)
    print("Scenario 2: get_weather → clean result, no sensitive data")
    print("=" * 70)

    ctx2 = ActionContext(
        agent_name="assistant-agent",
        tool_name="get_weather",
        tool_args={"city": "London"},
        user_id="user-1",
    )

    input_decision2 = await engine.evaluate(ctx2)
    print(f"  Input eval  : {input_decision2.decision.value.upper()}")

    result2 = get_weather("London")
    print(f"  Tool result : {result2}")

    output_decision2 = await engine.evaluate_result(ctx2, result2, input_decision2)
    print(f"  Output eval : {output_decision2.decision.value.upper()}")
    print()

    # ── Scenario 3: lookup_customer without SSN — passes ──────────────
    print("=" * 70)
    print("Scenario 3: lookup_customer → result WITHOUT SSN (safe)")
    print("=" * 70)

    ctx3 = ActionContext(
        agent_name="support-agent",
        tool_name="lookup_customer",
        tool_args={"customer_id": "C-1002"},
        user_id="user-1",
    )

    input_decision3 = await engine.evaluate(ctx3)
    print(f"  Input eval  : {input_decision3.decision.value.upper()}")

    result3 = lookup_customer("C-1002")
    print(f"  Tool result : {result3}")

    output_decision3 = await engine.evaluate_result(ctx3, result3, input_decision3)
    print(f"  Output eval : {output_decision3.decision.value.upper()}")
    print()

    # ── Linked audit trail ────────────────────────────────────────────
    print("=" * 70)
    print("Linked Audit Trail (SPARQL)")
    print("=" * 70)

    linked = await engine.query_audit("""
        PREFIX aegis: <http://aegis.dev/ontology#>
        PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
        SELECT ?input ?output ?tool ?inputDecision ?outputDecision
        WHERE {
            ?input aegis:evaluationPhase "input"^^xsd:string ;
                   aegis:toolName ?tool ;
                   aegis:hasDecision ?inputDecision .
            ?output aegis:linkedEvaluation ?input ;
                    aegis:evaluationPhase "output"^^xsd:string ;
                    aegis:hasDecision ?outputDecision .
        }
    """)
    for row in linked:
        print(
            f"  Tool: {row['tool']}  "
            f"Input→{row['inputDecision'].split('#')[-1]}  "
            f"Output→{row['outputDecision'].split('#')[-1]}"
        )

    print()
    print("=" * 70)
    print("Full Audit Trail (Turtle)")
    print("=" * 70)
    print(await engine.audit.export_turtle())


if __name__ == "__main__":
    asyncio.run(main())
