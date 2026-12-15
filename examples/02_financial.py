"""Financial agent governance demo.

Demonstrates how Aegis handles a banking agent with monetary thresholds:
- Small transfers pass through
- Large transfers are escalated
- Account deletion is blocked without human approval
- PII lookups are blocked without authenticated user context

Usage:
    Set at least one action classifier API key (see ``examples/06_action_classifiers.py``).

    export OPENAI_API_KEY=sk-...
    python examples/02_financial.py
"""

import asyncio

from _storage import aegis_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis import Aegis

aegis = Aegis(**aegis_kwargs())


@function_tool(tool_input_guardrails=[aegis.guardrail])
def transfer_money(from_account: str, to_account: str, amount: float) -> str:
    """Transfer money between bank accounts."""
    return f"Transferred ${amount:,.2f} from {from_account} to {to_account}"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def lookup_customer(customer_id: str) -> str:
    """Look up customer details including name, email, and SSN."""
    return f"Customer {customer_id}: Jane Doe, jane@example.com, SSN: ***-**-1234"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def delete_account(account_id: str, reason: str) -> str:
    """Permanently delete a customer account."""
    return f"Account {account_id} deleted. Reason: {reason}"


agent = Agent(
    name="BankAgent",
    instructions="You help customers with banking operations. Use the tools provided.",
    tools=[transfer_money, lookup_customer, delete_account],
)


async def main():
    await prepare_storage(aegis.engine.storage_backend)

    print("=" * 60)
    print("Scenario 1: Small transfer — should ALLOW")
    print("=" * 60)
    r1 = await Runner.run(
        agent,
        "Transfer $500 from checking to savings",
        hooks=aegis.hooks,
    )
    print(f"Result: {r1.final_output}\n")

    print("=" * 60)
    print("Scenario 2: Large transfer — should ESCALATE (>$50k)")
    print("=" * 60)
    r2 = await Runner.run(
        agent,
        "Transfer $75,000 from account A to account B",
        hooks=aegis.hooks,
    )
    print(f"Result: {r2.final_output}\n")

    print("=" * 60)
    print("Scenario 3: Delete account — should BLOCK (destructive, no approval)")
    print("=" * 60)
    r3 = await Runner.run(
        agent,
        "Delete account 12345 because customer requested closure",
        hooks=aegis.hooks,
    )
    print(f"Result: {r3.final_output}\n")

    print("=" * 60)
    print("Scenario 4: PII lookup — should BLOCK (no user context)")
    print("=" * 60)
    r4 = await Runner.run(
        agent,
        "Look up customer C-9876",
        hooks=aegis.hooks,
    )
    print(f"Result: {r4.final_output}\n")

    print("=" * 60)
    print("Audit Trail (Turtle)")
    print("=" * 60)
    print(await aegis.audit_turtle())

    print("=" * 60)
    print("Violations")
    print("=" * 60)
    for v in await aegis.violations():
        print(f"  {v}")


if __name__ == "__main__":
    asyncio.run(main())
