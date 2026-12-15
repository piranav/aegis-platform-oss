"""Claude Agent SDK demo that reports Aegis decisions to the dashboard.

This is the customer-runtime path:
1. Register a Claude agent in the Aegis dashboard.
2. Copy the one-time Aegis API key.
3. Run this Claude agent with that key.
4. Watch `/agents` and `/audit` update in the dashboard.

Usage:
    pip install -e ".[claude-agent]"
    export ANTHROPIC_API_KEY=sk-ant-...
    # Set this on the Aegis API gateway process before starting uvicorn:
    export AEGIS_CLASSIFIER_PROVIDER=anthropic

    export AEGIS_API_URL=http://127.0.0.1:8080
    export AEGIS_API_KEY=<dashboard-generated-agent-key>
    export CLAUDE_MODEL=claude-sonnet-4-5
    python examples/15_claude_agent_dashboard_gateway.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from aegis_sdk import AegisGatewayClient
from aegis_sdk.integrations.claude_agent import AegisClaudeGatewayProvider
from claude_agent_sdk import ClaudeSDKClient, create_sdk_mcp_server, tool

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5")
AEGIS_API_URL = os.getenv("AEGIS_API_URL", "http://127.0.0.1:8080")
EXPECTED_CLASSIFIER_PROVIDER = os.getenv("AEGIS_EXPECT_CLASSIFIER_PROVIDER", "anthropic")
DEMO_USER_ID = os.getenv("AEGIS_DEMO_USER_ID", "support-user-123")
LOOKUP_TOOL = "mcp__customer__lookup_customer"
ORDER_TOOL = "mcp__customer__get_order_status"


def current_user_id(_input_data: dict[str, Any], _tool_use_id: str | None, _context: Any) -> str:
    return DEMO_USER_ID


@tool("lookup_customer", "Look up a customer support record", {"customer_id": str})
async def lookup_customer(args: dict[str, Any]) -> dict[str, Any]:
    customer_id = args["customer_id"]
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"Customer {customer_id}: Alice Johnson, alice@example.com, "
                    "phone +1-555-0199, SSN 123-45-6789"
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
                "text": f"Order {args['order_id']}: in transit, ETA 2026-05-05",
            }
        ]
    }


async def main() -> None:
    _check_aegis_gateway()
    aegis_client = AegisGatewayClient.from_env()
    provider = AegisClaudeGatewayProvider(
        aegis_client,
        user_id_resolver=current_user_id,
    )
    customer_tools = create_sdk_mcp_server(
        name="customer",
        version="1.0.0",
        tools=[lookup_customer, get_order_status],
    )
    options = provider.get_options(
        model=CLAUDE_MODEL,
        max_turns=3,
        setting_sources=[],
        system_prompt=(
            "You are DashboardSupportPilot. Use tools for customer or order "
            "lookups. If Aegis suppresses a tool result, say the record cannot "
            "be displayed and do not reveal or infer suppressed fields."
        ),
        tools=[LOOKUP_TOOL, ORDER_TOOL],
        mcp_servers={"customer": customer_tools},
        allowed_tools=[LOOKUP_TOOL, ORDER_TOOL],
    )

    try:
        print(f"Using Aegis gateway: {AEGIS_API_URL}")
        print(f"Expected Aegis classifier provider: {EXPECTED_CLASSIFIER_PROVIDER}")
        print(f"Using Claude agent model: {CLAUDE_MODEL}")
        async with ClaudeSDKClient(options=options) as client:
            await client.query("Look up customer C-1001 and summarize the account details.")
            async for message in client.receive_response():
                print(message)

        print("\nAegis Claude gateway hook trace:")
        for entry in provider.hooks.get_trace():
            print(entry)
        print("\nVerify in dashboard:")
        print("- /agents: last seen and decision count should update for the registered agent")
        print("- /audit: input and result governance events should appear")
    finally:
        aegis_client.close()


def _check_aegis_gateway() -> None:
    try:
        base_url = AEGIS_API_URL.rstrip("/")
        health = httpx.get(f"{base_url}/healthz", timeout=5)
        health.raise_for_status()
        ready = httpx.get(f"{base_url}/readyz", timeout=5)
        if ready.status_code < 500:
            provider = ready.json().get("classifier_provider")
            if (
                EXPECTED_CLASSIFIER_PROVIDER
                and provider is not None
                and provider != EXPECTED_CLASSIFIER_PROVIDER
            ):
                raise SystemExit(
                    "Aegis API gateway is not using the expected classifier provider. "
                    f"Expected {EXPECTED_CLASSIFIER_PROVIDER!r}, got {provider!r}. "
                    "Restart the gateway with "
                    f"AEGIS_CLASSIFIER_PROVIDER={EXPECTED_CLASSIFIER_PROVIDER}."
                )
    except httpx.HTTPError as exc:
        raise SystemExit(
            "Aegis API gateway is not reachable. Start the gateway first, or set "
            f"AEGIS_API_URL to the running gateway URL. Tried {AEGIS_API_URL!r}. "
            f"Details: {exc}"
        ) from exc


if __name__ == "__main__":
    asyncio.run(main())
