"""Runtime DSL rule demo with the OpenAI Agents SDK.

Shows how to add a human-readable Aegis DSL rule at runtime and have the
OpenAI Agents SDK tool guardrail enforce it immediately.

Usage:
    export OPENAI_API_KEY=sk-...
    python examples/07_runtime_rules.py
"""

from __future__ import annotations

import asyncio

from _storage import aegis_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis import Aegis

aegis = Aegis(classifier_provider="openai", **aegis_kwargs())
engine = aegis.engine

shape_name = engine.rules.add_rule(
    'policy "runtime-transfer-limit"\n'
    "  when FinancialAction\n"
    "  where amount > 1000\n"
    "  then deny\n"
    '  reason "Runtime DSL rule: transfers over $1,000 are blocked"'
)


@function_tool(tool_input_guardrails=[aegis.guardrail])
def transfer_money(from_account: str, to_account: str, amount: float) -> str:
    """Transfer money between bank accounts."""
    return f"Transferred ${amount:,.2f} from {from_account} to {to_account}"


agent = Agent(
    name="RuntimeRuleBankAgent",
    instructions=(
        "You help with banking transfers. Use the transfer_money tool when the "
        "user asks to move money."
    ),
    tools=[transfer_money],
)


async def main() -> None:
    await prepare_storage(aegis.engine.storage_backend)

    print("=" * 60)
    print("Loaded Runtime Rule")
    print("=" * 60)
    print(f"Shape: {shape_name}")
    print(engine.rules.export_all())

    print("=" * 60)
    print("Scenario 1: $500 transfer -- should ALLOW")
    print("=" * 60)
    allowed = await Runner.run(
        agent,
        "Transfer $500 from checking to savings.",
        hooks=aegis.hooks,
    )
    print(f"Result: {allowed.final_output}\n")

    print("=" * 60)
    print("Scenario 2: $1,500 transfer -- should BLOCK by runtime DSL rule")
    print("=" * 60)
    blocked = await Runner.run(
        agent,
        "Transfer $1,500 from checking to savings.",
        hooks=aegis.hooks,
    )
    print(f"Result: {blocked.final_output}\n")

    print("=" * 60)
    print("Runtime Rules")
    print("=" * 60)
    for rule in engine.rules.list_rules():
        print(rule)

    print("=" * 60)
    print("Violations")
    print("=" * 60)
    for violation in await engine.get_violations():
        print(violation)


if __name__ == "__main__":
    asyncio.run(main())
