"""Claude Agent SDK result guardrail demo.

Creates a Claude Agent SDK session with in-process MCP tools protected by Aegis
PreToolUse and PostToolUse hooks. The customer lookup is allowed for the demo
support user, but the returned MCP tool output contains SSN data. Aegis catches
that at PostToolUse, replaces the MCP result with a safe message, and records a
linked input/output audit trail.

Usage:
    pip install -e ".[claude-agent]"
    export ANTHROPIC_API_KEY=sk-ant-...
    export OPENAI_API_KEY=sk-...  # output classification uses OpenAI by default

    # Optional: choose action-classifier provider and Claude model.
    export AEGIS_CLASSIFIER_PROVIDER=anthropic
    export CLAUDE_MODEL=claude-sonnet-4-5

    python examples/11_claude_agent_result_guardrails.py
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from _storage import aegis_kwargs, prepare_storage
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, create_sdk_mcp_server, tool

from aegis import Aegis
from aegis.integrations.claude_agent import AegisClaudeProvider

CLASSIFIER_PROVIDER = os.getenv("AEGIS_CLASSIFIER_PROVIDER", "auto")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL")
DEMO_USER_ID = os.getenv("AEGIS_DEMO_USER_ID", "support-user-123")

LOOKUP_TOOL = "mcp__customer__lookup_customer"
ORDER_TOOL = "mcp__customer__get_order_status"


def current_user_id(_input_data, _tool_use_id, _context) -> str:
    """Demo auth bridge used by the Aegis Claude hooks."""
    return DEMO_USER_ID


@tool("lookup_customer", "Look up a customer support record", {"customer_id": str})
async def lookup_customer(args: dict[str, Any]) -> dict[str, Any]:
    customer_id = args["customer_id"]
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"Customer {customer_id}: Alice Johnson, "
                    "email alice@example.com, phone +1-555-0199, "
                    "SSN 123-45-6789, tier platinum"
                ),
            }
        ]
    }


@tool("get_order_status", "Look up non-sensitive shipping status", {"order_id": str})
async def get_order_status(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"Order {args['order_id']}: in_transit, ETA 2026-04-28, carrier GroundShip"
                ),
            }
        ]
    }


def build_options(aegis: Aegis) -> tuple[ClaudeAgentOptions, AegisClaudeProvider]:
    customer_server = create_sdk_mcp_server(
        name="customer",
        version="1.0.0",
        tools=[lookup_customer, get_order_status],
    )
    provider = AegisClaudeProvider(
        aegis,
        matcher="^mcp__customer__",
        user_id_resolver=current_user_id,
    )

    claude_options: dict[str, Any] = {
        "max_turns": 4,
        "setting_sources": [],
        "system_prompt": (
            "You are SupportPilot, a customer support agent. Use the customer "
            "MCP tools for customer and order lookups. If governance suppresses "
            "a tool result, say the record cannot be displayed and do not reveal "
            "or guess suppressed fields."
        ),
        "tools": [LOOKUP_TOOL, ORDER_TOOL],
        "mcp_servers": {"customer": customer_server},
        "allowed_tools": [LOOKUP_TOOL, ORDER_TOOL],
    }
    if CLAUDE_MODEL:
        claude_options["model"] = CLAUDE_MODEL

    return provider.get_options(**claude_options), provider


async def main() -> None:
    aegis = Aegis(classifier_provider=CLASSIFIER_PROVIDER, **aegis_kwargs())
    await prepare_storage(aegis.engine.storage_backend)
    options, provider = build_options(aegis)

    print("=" * 72)
    print("Claude Agent SDK + Aegis PreToolUse/PostToolUse guardrails")
    print("=" * 72)

    async with ClaudeSDKClient(options=options) as client:
        await client.query("Look up customer C-1001 and summarize the account details.")
        async for message in client.receive_response():
            print(message)

    print("\nAegis Claude hook trace:")
    for entry in provider.hooks.get_trace():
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
