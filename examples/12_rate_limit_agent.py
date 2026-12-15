"""OpenAI Agents SDK rate-limit guardrail demo.

Creates an agent with an email-sending tool protected by Aegis. A runtime DSL
rule allows 10 email tool calls per hour for the same agent and denies the
11th call before pySHACL validation runs.

This example uses a deterministic local classifier for the demo tool so the
rate-limit behavior is stable and does not require a separate classifier API
call. The agent itself still uses the OpenAI Agents SDK.

Usage:
    pip install -e ".[openai-agents]"
    export OPENAI_API_KEY=sk-...

    # Optional:
    export OPENAI_AGENT_MODEL=gpt-4.1-mini
    export AEGIS_DEMO_USER_ID=demo-user-123

    python examples/12_rate_limit_agent.py
"""

from __future__ import annotations

import asyncio
import json
import os

from _storage import engine_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis.engine import PolicyEngine
from aegis.integrations.openai_agents import make_aegis_guardrail
from aegis.integrations.openai_agents.hooks import AegisRunHooks
from aegis.types import ActionContext, ClassifiedAction

AGENT_MODEL = os.getenv("OPENAI_AGENT_MODEL", "gpt-4.1-mini")
DEMO_USER_ID = os.getenv("AEGIS_DEMO_USER_ID", "demo-user-123")


class DemoEmailClassifier:
    """Classifies the demo email tool deterministically as an EmailAction."""

    async def classify(self, ctx: ActionContext) -> ClassifiedAction:
        return ClassifiedAction(
            context=ctx,
            action_types=["aegis:EmailAction"],
            risk_level="aegis:MediumRisk",
            target_entity=ctx.tool_args.get("to"),
            reasoning="Demo classifier maps send_email to aegis:EmailAction.",
        )


def current_user_id(_data) -> str:
    """Demo auth bridge used by the CommunicationAction policy pack."""
    return DEMO_USER_ID


engine = PolicyEngine(classifier=DemoEmailClassifier(), **engine_kwargs())
hooks = AegisRunHooks()
input_guardrail = make_aegis_guardrail(
    engine,
    user_id_resolver=current_user_id,
)

shape_name = engine.rules.add_rule(
    'policy "email-rate-limit"\n'
    "  when EmailAction\n"
    "  limit 10 per 1 hour\n"
    '  reason "Email rate limit exceeded"'
)


@function_tool(tool_input_guardrails=[input_guardrail])
def send_email(to: str, subject: str, body: str) -> str:
    """Send an email to a recipient."""
    return f"Email sent to {to}: {subject}"


email_agent = Agent(
    name="RateLimitMailer",
    model=AGENT_MODEL,
    instructions=(
        "You send email when asked. Use the send_email tool exactly once for "
        "each email request. If Aegis blocks the tool call, report the block "
        "message plainly."
    ),
    tools=[send_email],
)


async def main() -> None:
    await prepare_storage(engine.storage_backend)

    print("=" * 72)
    print("Aegis rate-limit agent demo")
    print("=" * 72)
    print(f"Loaded rule: {shape_name}")
    print(engine.rules.export_all())

    context: dict = {"user_id": DEMO_USER_ID}

    for call_number in range(1, 12):
        print("=" * 72)
        print(f"Email request {call_number}/11")
        print("=" * 72)

        result = await Runner.run(
            email_agent,
            (
                f"Send email #{call_number} to customer@example.com with subject "
                f"'Update {call_number}' and body 'Your update is ready.'"
            ),
            hooks=hooks,
            context=context,
        )
        print(result.final_output)

        latest_decision = _latest_input_decision(context.get("aegis_trace", []))
        if latest_decision:
            print("Aegis decision:")
            print(json.dumps(latest_decision, indent=2, default=str))

    print("=" * 72)
    print("Violations")
    print("=" * 72)
    for violation in await engine.get_violations():
        print(violation)


def _latest_input_decision(trace: list[dict]) -> dict | None:
    for entry in reversed(trace):
        if entry.get("event") != "tool_start":
            continue
        if "input_decision" in entry:
            return {
                "agent": entry.get("agent"),
                "tool": entry.get("tool"),
                "decision": entry.get("input_decision"),
                "allowed": entry.get("input_allowed"),
                "violations": entry.get("input_violations"),
            }
    return None


if __name__ == "__main__":
    asyncio.run(main())
