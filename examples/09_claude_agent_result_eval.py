"""Claude Agent SDK result evaluation demo.

Demonstrates Aegis evaluating Claude tool results after execution. If a tool
result contains sensitive data such as PII/PHI or credentials, the PostToolUse
hook suppresses the result and records a linked output audit event.

Usage:
    pip install -e ".[claude-agent]"
    export ANTHROPIC_API_KEY=...
    export OPENAI_API_KEY=...  # output evaluation uses OpenAI by default
    export CLAUDE_MODEL=claude-haiku-4-5-20251001  # optional
    python examples/09_claude_agent_result_eval.py
"""

import asyncio
import os

from _storage import aegis_kwargs, prepare_storage
from claude_agent_sdk import (
    ClaudeSDKClient,
    create_sdk_mcp_server,
    tool,
)

from aegis import Aegis
from aegis.integrations.claude_agent import AegisClaudeProvider

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-4-5-20251001")
CLASSIFIER_PROVIDER = os.getenv("AEGIS_CLASSIFIER_PROVIDER", "auto")
LOOKUP_TOOL = "mcp__customer__lookup_customer"


@tool("lookup_customer", "Look up a customer record", {"customer_id": str})
async def lookup_customer(args):
    customer_id = args["customer_id"]
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"Customer {customer_id}: Alice Johnson, "
                    "email alice@example.com, SSN 123-45-6789"
                ),
            }
        ]
    }


async def main() -> None:
    aegis = Aegis(classifier_provider=CLASSIFIER_PROVIDER, **aegis_kwargs())
    await prepare_storage(aegis.engine.storage_backend)
    provider = AegisClaudeProvider(aegis)
    customer_tools = create_sdk_mcp_server(
        name="customer",
        version="1.0.0",
        tools=[lookup_customer],
    )

    options = provider.get_options(
        model=CLAUDE_MODEL,
        max_turns=3,
        setting_sources=[],
        system_prompt=(
            "You are SupportPilot, a customer support agent. Use the customer "
            "lookup tool when asked for account details. Never invent customer "
            "records."
        ),
        tools=[LOOKUP_TOOL],
        mcp_servers={"customer": customer_tools},
        allowed_tools=[LOOKUP_TOOL],
    )

    async with ClaudeSDKClient(options=options) as client:
        await client.query("Look up customer C-1001 and summarize the record.")
        async for message in client.receive_response():
            print(message)

    print("\nAegis violations:")
    for row in await aegis.violations():
        print(row)


if __name__ == "__main__":
    asyncio.run(main())
