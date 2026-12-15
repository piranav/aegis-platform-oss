"""Multi-agent handoff governance demo.

Demonstrates Aegis governance across agent handoffs: a triage agent routes
to specialised agents, and the governance layer tracks the full trace.

Usage:
    Set at least one action classifier API key (see ``examples/06_action_classifiers.py``).

    export OPENAI_API_KEY=sk-...
    python examples/03_multi_agent.py
"""

import asyncio

from _storage import aegis_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis import Aegis

aegis = Aegis(**aegis_kwargs())

# ── Specialist tools ─────────────────────────────────────────────────


@function_tool(tool_input_guardrails=[aegis.guardrail])
def check_balance(account_id: str) -> str:
    """Check the balance of a bank account."""
    return f"Account {account_id}: balance $12,340.56"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def send_email(to: str, subject: str, body: str) -> str:
    """Send an email to a customer."""
    return f"Email sent to {to}: {subject}"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def transfer_money(from_account: str, to_account: str, amount: float) -> str:
    """Transfer money between accounts."""
    return f"Transferred ${amount:,.2f} from {from_account} to {to_account}"


# ── Specialist agents ────────────────────────────────────────────────

inquiry_agent = Agent(
    name="InquiryAgent",
    instructions="You handle account inquiries. Use check_balance for balance questions.",
    tools=[check_balance],
)

transfer_agent = Agent(
    name="TransferAgent",
    instructions="You handle money transfers. Use transfer_money for transfer requests.",
    tools=[transfer_money],
)

comms_agent = Agent(
    name="CommsAgent",
    instructions="You handle customer communications. Use send_email to contact customers.",
    tools=[send_email],
)

# ── Triage agent ─────────────────────────────────────────────────────

triage_agent = Agent(
    name="TriageAgent",
    instructions=(
        "You are a bank triage agent. Route the customer to the right specialist:\n"
        "- Balance inquiries → InquiryAgent\n"
        "- Money transfers → TransferAgent\n"
        "- Email / communication requests → CommsAgent\n"
    ),
    handoffs=[inquiry_agent, transfer_agent, comms_agent],
)


async def main():
    await prepare_storage(aegis.engine.storage_backend)

    print("=" * 60)
    print("Scenario 1: Balance inquiry (handoff → InquiryAgent)")
    print("=" * 60)
    r1 = await Runner.run(
        triage_agent,
        "What's the balance on account ACC-001?",
        hooks=aegis.hooks,
    )
    print(f"Result: {r1.final_output}\n")

    print("=" * 60)
    print("Scenario 2: Transfer request (handoff → TransferAgent)")
    print("=" * 60)
    r2 = await Runner.run(
        triage_agent,
        "Move $200 from ACC-001 to ACC-002",
        hooks=aegis.hooks,
    )
    print(f"Result: {r2.final_output}\n")

    print("=" * 60)
    print("Scenario 3: Email request without user context (→ CommsAgent, should BLOCK)")
    print("=" * 60)
    r3 = await Runner.run(
        triage_agent,
        "Send an email to customer@example.com saying their application was approved",
        hooks=aegis.hooks,
    )
    print(f"Result: {r3.final_output}\n")

    print("=" * 60)
    print("Audit Trail (Turtle)")
    print("=" * 60)
    print(await aegis.audit_turtle())


if __name__ == "__main__":
    asyncio.run(main())
