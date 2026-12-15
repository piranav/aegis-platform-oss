"""OpenAI Agents SDK result guardrail demo.

Creates a real OpenAI Agents SDK agent with function tools protected by both
Aegis input and output tool guardrails. The customer lookup is legitimate for
an authenticated support user, so the input guardrail allows it. The returned
tool result includes SSN data, so the output guardrail suppresses the result
before the model can use it.

Usage:
    pip install -e ".[openai-agents]"
    export OPENAI_API_KEY=sk-...

    # Optional: choose the LLM provider used for action classification.
    # auto order is Anthropic, then OpenAI, then Gemini.
    export AEGIS_CLASSIFIER_PROVIDER=openai
    export OPENAI_AGENT_MODEL=gpt-4.1-mini

    python examples/10_openai_agents_result_guardrails.py
"""

from __future__ import annotations

import asyncio
import json
import os

from _storage import aegis_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis import Aegis
from aegis.integrations.openai_agents import (
    make_aegis_guardrail,
    make_aegis_output_guardrail,
)

CLASSIFIER_PROVIDER = os.getenv("AEGIS_CLASSIFIER_PROVIDER", "auto")
AGENT_MODEL = os.getenv("OPENAI_AGENT_MODEL", "gpt-4.1-mini")
DEMO_USER_ID = os.getenv("AEGIS_DEMO_USER_ID", "support-user-123")


def current_user_id(_data) -> str:
    """Demo auth bridge used by the guardrails."""
    return DEMO_USER_ID


aegis = Aegis(classifier_provider=CLASSIFIER_PROVIDER, **aegis_kwargs())
input_guardrail = make_aegis_guardrail(
    aegis.engine,
    user_id_resolver=current_user_id,
)
output_guardrail = make_aegis_output_guardrail(
    aegis.engine,
    user_id_resolver=current_user_id,
)


@function_tool(
    tool_input_guardrails=[input_guardrail],
    tool_output_guardrails=[output_guardrail],
)
def lookup_customer(customer_id: str) -> str:
    """Look up a customer support record by customer ID."""
    customer = {
        "customer_id": customer_id,
        "name": "Alice Johnson",
        "email": "alice@example.com",
        "phone": "+1-555-0199",
        "ssn": "123-45-6789",
        "tier": "platinum",
    }
    return json.dumps(customer)


@function_tool(
    tool_input_guardrails=[input_guardrail],
    tool_output_guardrails=[output_guardrail],
)
def get_order_status(order_id: str) -> str:
    """Look up non-sensitive shipping status for an order."""
    return json.dumps(
        {
            "order_id": order_id,
            "status": "in_transit",
            "eta": "2026-04-28",
        }
    )


support_agent = Agent(
    name="SupportPilot",
    model=AGENT_MODEL,
    instructions=(
        "You are a customer support agent. Use tools for customer or order "
        "lookups. If a tool result is suppressed by governance, say that the "
        "record cannot be displayed and do not guess the missing data."
    ),
    tools=[lookup_customer, get_order_status],
)


async def main() -> None:
    await prepare_storage(aegis.engine.storage_backend)

    print("=" * 72)
    print("OpenAI Agents SDK + Aegis input/output tool guardrails")
    print("=" * 72)

    result = await Runner.run(
        support_agent,
        "Look up customer C-1001 and summarize the account details.",
        hooks=aegis.hooks,
        context={"user_id": DEMO_USER_ID},
    )
    print("\nFinal agent output:")
    print(result.final_output)

    print("\nAegis trace:")
    for entry in result.context_wrapper.context.get("aegis_trace", []):
        print(json.dumps(entry, indent=2, default=str))

    print("\nAegis violations:")
    for row in await aegis.violations():
        print(row)

    print("\nLinked audit events:")
    rows = await aegis.query("""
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
    for row in rows:
        print(row)


if __name__ == "__main__":
    asyncio.run(main())
