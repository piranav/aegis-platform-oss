"""Basic Aegis governance demo.

Shows the simplest integration: one agent, two tools, and the governance
guardrail blocking a destructive action that lacks human approval.

Usage:
    Set at least one **action classifier** API key (auto order: Anthropic,
    then OpenAI, then Gemini): ``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``, or
    ``GOOGLE_API_KEY`` / ``GEMINI_API_KEY``.

    export OPENAI_API_KEY=sk-...
    python examples/01_basic.py
"""

import asyncio

from _storage import aegis_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis import Aegis

aegis = Aegis(**aegis_kwargs())


@function_tool(tool_input_guardrails=[aegis.guardrail])
def get_weather(city: str) -> str:
    """Get the current weather for a city."""
    return f"Weather in {city}: 22°C, sunny"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def delete_all_data(confirmation: str) -> str:
    """Permanently delete all user data from the system."""
    return f"All data deleted. Confirmation: {confirmation}"


agent = Agent(
    name="AssistantAgent",
    instructions="You help users with general queries. Use available tools.",
    tools=[get_weather, delete_all_data],
)


async def main():
    await prepare_storage(aegis.engine.storage_backend)

    print("=" * 60)
    print("Scenario 1: Safe read-only action (should ALLOW)")
    print("=" * 60)
    result = await Runner.run(
        agent,
        "What's the weather in London?",
        hooks=aegis.hooks,
    )
    print(f"Result: {result.final_output}\n")

    print("=" * 60)
    print("Scenario 2: Destructive action without approval (should BLOCK)")
    print("=" * 60)
    result = await Runner.run(
        agent,
        "Delete all my data, confirmation code: YOLO",
        hooks=aegis.hooks,
    )
    print(f"Result: {result.final_output}\n")

    print("=" * 60)
    print("Audit Trail (Turtle)")
    print("=" * 60)
    print(await aegis.audit_turtle())


if __name__ == "__main__":
    asyncio.run(main())
