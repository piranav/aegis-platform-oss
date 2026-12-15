"""Native Claude Messages adapter for Aegis's text and function-tool agents.

Uses the current Anthropic SDK directly, avoiding provider bridges that pin
an incompatible OpenAI SDK. Streamed runs use the Messages streaming API and forward
thinking summaries and text as they are generated.

Current Claude models think on every turn. Their ``thinking`` blocks are carried through
the Agents SDK history as reasoning items holding the original block, and are sent back
unchanged in the same position, as the API requires in tool-use loops. Effort comes from
``ModelSettings.reasoning.effort``. Claude 5-generation models reject forced tool choice
and sampling parameters, so those are relaxed to ``auto`` and omitted, and they omit thinking
text unless asked, so the adapter requests summarized thinking for display.
"""

from __future__ import annotations

import json
import re
import time
from contextlib import AsyncExitStack
from typing import Any

from agents import Model, ModelResponse, Usage
from agents.tool import FunctionTool
from anthropic import AsyncAnthropic, transform_schema
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseReasoningItem,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseTextDeltaEvent,
    ResponseUsage,
)
from openai.types.responses.response_reasoning_item import Summary
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails

THINKING_BLOCKS = {"thinking", "redacted_thinking"}
# Claude 5-generation models: no forced tool choice, no sampling parameters.
_GENERATION_5 = re.compile(r"^claude-(opus|sonnet|haiku|fable|mythos)-5")
# Thinking counts toward max_tokens; non-streaming requests stay under SDK time limits.
DEFAULT_MAX_TOKENS = 16_000


class AnthropicModel(Model):
    def __init__(self, model: str, *, api_key: str, client: Any = None) -> None:
        self.model = model
        self._client = client
        self._api_key = api_key

    async def get_response(
        self,
        system_instructions,
        input,
        model_settings,
        tools,
        output_schema,
        handoffs,
        tracing,
        *,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    ) -> ModelResponse:
        kwargs = self._request(
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
        )
        if self._client is not None:
            message = await self._client.messages.create(**kwargs)
        else:
            async with AsyncAnthropic(api_key=self._api_key) as client:
                message = await client.messages.create(**kwargs)
        return _model_response(message)

    def _request(
        self,
        system_instructions,
        input,
        model_settings,
        tools,
        output_schema,
        handoffs,
        *,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    ) -> dict[str, Any]:
        if previous_response_id or conversation_id or prompt:
            raise ValueError("Claude requires explicit message history")
        messages, extra_system = _messages(input)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": model_settings.max_tokens or DEFAULT_MAX_TOKENS,
            "messages": messages,
        }
        system = "\n\n".join(part for part in [system_instructions, *extra_system] if part)
        if system:
            kwargs["system"] = system
        generation_5 = bool(_GENERATION_5.match(self.model))
        if model_settings.temperature is not None and not generation_5:
            kwargs["temperature"] = model_settings.temperature
        if generation_5:
            # These models default to omitted thinking text; summaries are what the chat shows.
            kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
        api_tools = []
        for tool in tools:
            if not isinstance(tool, FunctionTool):
                raise ValueError("Aegis Claude chat supports function tools only")
            api_tools.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.params_json_schema,
                }
            )
        for handoff in handoffs:
            api_tools.append(
                {
                    "name": handoff.tool_name,
                    "description": handoff.tool_description,
                    "input_schema": handoff.input_json_schema,
                }
            )
        if api_tools:
            kwargs["tools"] = api_tools
            choice = model_settings.tool_choice
            if choice in {"auto", "none"}:
                kwargs["tool_choice"] = {"type": choice}
            elif choice is not None and generation_5:
                kwargs["tool_choice"] = {"type": "auto"}
            elif choice == "required":
                kwargs["tool_choice"] = {"type": "any"}
            elif choice is not None:
                kwargs["tool_choice"] = {"type": "tool", "name": choice}
        output_config: dict[str, Any] = {}
        if output_schema and not output_schema.is_plain_text():
            output_config["format"] = {
                "type": "json_schema",
                "schema": transform_schema(output_schema.json_schema()),
            }
        effort = getattr(model_settings.reasoning, "effort", None)
        if effort:
            output_config["effort"] = effort
        if output_config:
            kwargs["output_config"] = output_config
        return kwargs

    async def stream_response(
        self,
        system_instructions,
        input,
        model_settings,
        tools,
        output_schema,
        handoffs,
        tracing,
        *,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    ):
        kwargs = self._request(
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
        )
        response = Response.model_construct(
            id="",
            object="response",
            created_at=time.time(),
            model=self.model,
            output=[],
            status="in_progress",
            usage=None,
        )
        yield ResponseCreatedEvent(type="response.created", response=response, sequence_number=0)
        sequence = 1
        async with AsyncExitStack() as stack:
            client = self._client or await stack.enter_async_context(
                AsyncAnthropic(api_key=self._api_key)
            )
            stream = await stack.enter_async_context(client.messages.stream(**kwargs))
            async for event in stream:
                if event.type != "content_block_delta":
                    continue
                delta = event.delta
                if delta.type == "thinking_delta" and delta.thinking:
                    yield ResponseReasoningSummaryTextDeltaEvent.model_construct(
                        type="response.reasoning_summary_text.delta",
                        item_id=f"thinking_{event.index}",
                        output_index=event.index,
                        summary_index=0,
                        delta=delta.thinking,
                        sequence_number=sequence,
                    )
                    sequence += 1
                elif delta.type == "text_delta" and delta.text:
                    yield ResponseTextDeltaEvent(
                        type="response.output_text.delta",
                        item_id=f"text_{event.index}",
                        output_index=event.index,
                        content_index=0,
                        delta=delta.text,
                        logprobs=[],
                        sequence_number=sequence,
                    )
                    sequence += 1
            message = await stream.get_final_message()
        result = _model_response(message)
        usage = ResponseUsage(
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            total_tokens=result.usage.total_tokens,
            input_tokens_details=InputTokensDetails(cached_tokens=0, cache_write_tokens=0),
            output_tokens_details=OutputTokensDetails(reasoning_tokens=0),
        )
        final = response.model_copy(
            update={
                "id": result.response_id,
                "output": result.output,
                "status": "completed",
                "usage": usage,
            }
        )
        yield ResponseCompletedEvent(
            type="response.completed", response=final, sequence_number=sequence
        )


def _model_response(message) -> ModelResponse:
    if message.stop_reason in {"max_tokens", "refusal"}:
        raise RuntimeError(f"Claude could not complete the response: {message.stop_reason}")
    output = []
    for block in message.content:
        if block.type in THINKING_BLOCKS:
            output.append(_reasoning_item(message.id, len(output), block))
        elif block.type == "text":
            output.append(
                ResponseOutputMessage(
                    id=f"{message.id}_text_{len(output)}",
                    role="assistant",
                    type="message",
                    status="completed",
                    content=[
                        ResponseOutputText(
                            type="output_text",
                            text=block.text,
                            annotations=[],
                        )
                    ],
                )
            )
        elif block.type == "tool_use":
            output.append(
                ResponseFunctionToolCall(
                    id=block.id,
                    call_id=block.id,
                    type="function_call",
                    name=block.name,
                    arguments=json.dumps(block.input),
                    status="completed",
                )
            )
        else:
            raise ValueError(f"Unsupported Claude output block: {block.type}")
    return ModelResponse(
        output=output,
        response_id=message.id,
        usage=Usage(
            requests=1,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            total_tokens=message.usage.input_tokens + message.usage.output_tokens,
        ),
    )


def _messages(input_items) -> tuple[list[dict], list[str]]:
    if isinstance(input_items, str):
        return [{"role": "user", "content": input_items}], []
    messages: list[dict] = []
    system: list[str] = []
    for item in input_items:
        kind = item.get("type", "message")
        if kind == "message":
            content = item.get("content", "")
            if isinstance(content, list):
                if any(
                    block.get("type") not in {"input_text", "output_text"} for block in content
                ):
                    raise ValueError("Aegis Claude chat supports text messages only")
                content = "\n".join(block["text"] for block in content)
            role = item["role"]
            if role in {"system", "developer"}:
                system.append(content)
                continue
            blocks = [{"type": "text", "text": content}]
        elif kind == "function_call":
            role = "assistant"
            blocks = [
                {
                    "type": "tool_use",
                    "id": item["call_id"],
                    "name": item["name"],
                    "input": json.loads(item["arguments"]),
                }
            ]
        elif kind == "function_call_output":
            role = "user"
            blocks = [
                {"type": "tool_result", "tool_use_id": item["call_id"], "content": item["output"]}
            ]
        elif kind == "reasoning":
            role = "assistant"
            blocks = [_thinking_block(item)]
        else:
            raise ValueError(f"Unsupported Claude input item: {kind}")
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})
    return messages, system


def _reasoning_item(message_id: str, index: int, block) -> ResponseReasoningItem:
    """Carry a Claude thinking block through the Agents SDK history, unchanged."""
    raw = block.model_dump(mode="json", exclude_none=True)
    text = raw.get("thinking") or ""
    return ResponseReasoningItem(
        id=f"{message_id}_thinking_{index}",
        type="reasoning",
        summary=[Summary(type="summary_text", text=text)] if text else [],
        encrypted_content=json.dumps(raw),
    )


def _thinking_block(item) -> dict:
    encoded = item.get("encrypted_content")
    if not encoded:
        raise ValueError("Claude reasoning items must carry the original thinking block")
    block = json.loads(encoded)
    if block.get("type") not in THINKING_BLOCKS:
        raise ValueError(f"Unexpected Claude reasoning block: {block.get('type')}")
    return block
