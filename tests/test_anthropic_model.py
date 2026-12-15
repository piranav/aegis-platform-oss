"""Native Claude bridge exercised through the installed OpenAI Agents runner."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

pytest.importorskip("agents")
from agents import Agent, RunConfig, Runner, function_tool  # noqa: E402
from anthropic.types import ThinkingBlock  # noqa: E402

from aegis.integrations.openai_agents.anthropic_model import AnthropicModel  # noqa: E402


def _message(content, stop_reason="end_turn"):
    return SimpleNamespace(
        id="msg_test",
        content=content,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=3, output_tokens=2),
    )


class _FakeStream:
    """Stands in for the SDK's MessageStream: deltas for each block, then the final message."""

    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def __aiter__(self):
        for index, block in enumerate(self.message.content):
            if block.type == "thinking":
                delta = SimpleNamespace(type="thinking_delta", thinking=block.thinking)
            elif block.type == "text":
                delta = SimpleNamespace(type="text_delta", text=block.text)
            else:
                continue
            yield SimpleNamespace(type="content_block_delta", index=index, delta=delta)

    async def get_final_message(self):
        return self.message


def _client(messages):
    """Client whose create and stream both serve ``messages`` in order."""
    queue = list(messages)
    create = AsyncMock(side_effect=lambda **_: queue.pop(0))
    stream = MagicMock(side_effect=lambda **_: _FakeStream(queue.pop(0)))
    return SimpleNamespace(messages=SimpleNamespace(create=create, stream=stream))


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True])
async def test_runner_roundtrip_with_function_tool(streamed):
    calls = []

    @function_tool
    async def get_weather(city: str) -> str:
        """Get the weather in a city."""
        calls.append(city)
        return "sunny"

    client = _client(
        [
            _message(
                [
                    SimpleNamespace(
                        type="tool_use",
                        id="tool_1",
                        name="get_weather",
                        input={"city": "London"},
                    )
                ],
                "tool_use",
            ),
            _message([SimpleNamespace(type="text", text="It is sunny.")]),
        ]
    )
    model = AnthropicModel("claude-sonnet-4-6", api_key="test", client=client)
    config = RunConfig(model=model, tracing_disabled=True)
    agent = Agent(name="weather", tools=[get_weather])
    if streamed:
        result = Runner.run_streamed(agent, "Weather?", run_config=config)
        events = [event async for event in result.stream_events()]
        assert any(event.type == "raw_response_event" for event in events)
        request = client.messages.stream.call_args.kwargs
        client.messages.create.assert_not_called()
    else:
        result = await Runner.run(agent, "Weather?", run_config=config)
        request = client.messages.create.call_args.kwargs
    assert result.final_output == "It is sunny."
    assert calls == ["London"]
    assert result.context_wrapper.usage.total_tokens == 10
    assert request["messages"][-1]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "tool_1",
        "content": "sunny",
    }


@pytest.mark.asyncio
async def test_streamed_run_forwards_thinking_summary_and_text_deltas():
    client = _client(
        [
            _message(
                [
                    ThinkingBlock(type="thinking", thinking="Checking the city.", signature="s"),
                    SimpleNamespace(type="text", text="It is sunny."),
                ]
            )
        ]
    )
    model = AnthropicModel("claude-opus-5-5", api_key="test", client=client)
    result = Runner.run_streamed(
        Agent(name="weather"), "Weather?", run_config=RunConfig(model=model, tracing_disabled=True)
    )
    raw = [
        event.data async for event in result.stream_events() if event.type == "raw_response_event"
    ]
    deltas = [(event.type, getattr(event, "delta", None)) for event in raw]
    assert ("response.reasoning_summary_text.delta", "Checking the city.") in deltas
    assert ("response.output_text.delta", "It is sunny.") in deltas
    assert result.final_output == "It is sunny."
    # Claude 5 models omit thinking text by default; the chat asks for summaries.
    assert client.messages.stream.call_args.kwargs["thinking"] == {
        "type": "adaptive",
        "display": "summarized",
    }


@pytest.mark.asyncio
async def test_runner_uses_current_claude_structured_output_field():
    class Output(BaseModel):
        answer: str

    client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                return_value=_message(
                    [SimpleNamespace(type="text", text=json.dumps({"answer": "ok"}))]
                )
            )
        )
    )
    model = AnthropicModel("claude-sonnet-4-6", api_key="test", client=client)
    result = await Runner.run(
        Agent(name="structured", output_type=Output),
        "test",
        run_config=RunConfig(model=model, tracing_disabled=True),
    )
    assert result.final_output.answer == "ok"
    assert (
        client.messages.create.call_args.kwargs["output_config"]["format"]["type"] == "json_schema"
    )


@pytest.mark.asyncio
async def test_truncated_claude_response_is_not_accepted():
    client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                return_value=_message([SimpleNamespace(type="text", text="partial")], "max_tokens")
            )
        )
    )
    model = AnthropicModel("claude-sonnet-4-6", api_key="test", client=client)
    with pytest.raises(RuntimeError, match="max_tokens"):
        await Runner.run(
            Agent(name="test"), "test", run_config=RunConfig(model=model, tracing_disabled=True)
        )


@pytest.mark.asyncio
async def test_current_claude_thinking_blocks_round_trip_unchanged():
    from agents import ModelSettings
    from anthropic.types import RedactedThinkingBlock, TextBlock, ThinkingBlock, ToolUseBlock
    from openai.types.shared import Reasoning

    @function_tool
    async def get_weather(city: str) -> str:
        """Get the weather in a city."""
        return "sunny"

    thinking = ThinkingBlock(type="thinking", thinking="", signature="sig-abc")
    redacted = RedactedThinkingBlock(type="redacted_thinking", data="opaque")
    client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                side_effect=[
                    _message(
                        [
                            thinking,
                            redacted,
                            ToolUseBlock(
                                type="tool_use",
                                id="t1",
                                name="get_weather",
                                input={"city": "Oslo"},
                            ),
                        ],
                        "tool_use",
                    ),
                    _message([TextBlock(type="text", text="Sunny in Oslo.")]),
                ]
            )
        )
    )
    model = AnthropicModel("claude-opus-5-5", api_key="test", client=client)
    config = RunConfig(
        model=model,
        tracing_disabled=True,
        model_settings=ModelSettings(
            reasoning=Reasoning(effort="high"), tool_choice="required", temperature=0.2
        ),
    )
    agent = Agent(name="weather", tools=[get_weather], reset_tool_choice=True)
    result = await Runner.run(agent, "Weather in Oslo?", run_config=config)

    assert result.final_output == "Sunny in Oslo."
    first, second = (call.kwargs for call in client.messages.create.call_args_list)
    assert first["output_config"] == {"effort": "high"}
    assert first["tool_choice"] == {"type": "auto"}
    assert "temperature" not in first
    assert first["max_tokens"] == 16_000
    # The assistant turn goes back exactly as produced: thinking, redacted thinking, tool use.
    assistant = second["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"] == [
        {"type": "thinking", "thinking": "", "signature": "sig-abc"},
        {"type": "redacted_thinking", "data": "opaque"},
        {"type": "tool_use", "id": "t1", "name": "get_weather", "input": {"city": "Oslo"}},
    ]
    assert second["messages"][2]["content"][0]["type"] == "tool_result"


@pytest.mark.asyncio
async def test_older_claude_keeps_forced_tool_choice_and_temperature():
    from agents import ModelSettings

    client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(return_value=_message([SimpleNamespace(type="text", text="ok")]))
        )
    )

    @function_tool
    async def noop() -> str:
        """Do nothing."""
        return ""

    model = AnthropicModel("claude-sonnet-4-6", api_key="test", client=client)
    config = RunConfig(
        model=model,
        tracing_disabled=True,
        model_settings=ModelSettings(tool_choice="required", temperature=0.2),
    )
    await Runner.run(Agent(name="a", tools=[noop]), "hi", run_config=config)
    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["tool_choice"] == {"type": "any"}
    assert kwargs["temperature"] == 0.2
