"""Wire contract for agent-runtime telemetry.

The gateway owns this contract; SDKs are clients of it. Events are validated one at a
time so a batch from a newer SDK (an unknown event type) or one malformed event never
discards the rest of the batch: the ingest result reports partial success instead.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    TypeAdapter,
    ValidationError,
)

MAX_BATCH_EVENTS = 500
MAX_PREVIEW_CHARS = 4000
MAX_ATTRIBUTES = 32
MAX_ATTRIBUTE_KEY_CHARS = 64
MAX_ATTRIBUTE_VALUE_CHARS = 256
MAX_TOKENS_PER_CALL = 100_000_000
MAX_TOOL_REFS = 256
MAX_COMPONENT_DEPTH = 4

Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Label = Annotated[str, Field(min_length=1, max_length=256)]
AttributeValue = str | int | float | bool | None
Tokens = Annotated[NonNegativeInt, Field(le=MAX_TOKENS_PER_CALL)]
Usd = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6)]


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _truncate_preview(value: str | None) -> str | None:
    if value is None:
        return None
    return value if len(value) <= MAX_PREVIEW_CHARS else value[: MAX_PREVIEW_CHARS - 1] + "…"


def _check_attributes(value: dict[str, AttributeValue]) -> dict[str, AttributeValue]:
    if len(value) > MAX_ATTRIBUTES:
        raise ValueError(f"at most {MAX_ATTRIBUTES} attributes are allowed")
    for key, item in value.items():
        if not key or len(key) > MAX_ATTRIBUTE_KEY_CHARS:
            raise ValueError(f"attribute keys must be 1-{MAX_ATTRIBUTE_KEY_CHARS} characters")
        if isinstance(item, str) and len(item) > MAX_ATTRIBUTE_VALUE_CHARS:
            raise ValueError(f"attribute {key!r} exceeds {MAX_ATTRIBUTE_VALUE_CHARS} characters")
    return value


Timestamp = Annotated[datetime, AfterValidator(_as_utc)]
Preview = Annotated[str | None, AfterValidator(_truncate_preview)]
Attributes = Annotated[dict[str, AttributeValue], AfterValidator(_check_attributes)]


class TokenUsage(BaseModel):
    """Token counts for one model call. ``input_tokens`` includes cached tokens."""

    model_config = ConfigDict(extra="ignore")

    input_tokens: Tokens = 0
    output_tokens: Tokens = 0
    cache_read_tokens: Tokens = 0
    cache_write_tokens: Tokens = 0
    reasoning_tokens: Tokens = 0


class TokenTotals(BaseModel):
    """Token counts summed over many model calls (a session, a usage row).

    Unlike ``TokenUsage`` there is no per-call ceiling: a long assistant session can
    pass a hundred million tokens, most of them served from the cache.
    """

    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    cache_read_tokens: NonNegativeInt = 0
    cache_write_tokens: NonNegativeInt = 0
    reasoning_tokens: NonNegativeInt = 0


class _SessionEvent(BaseModel):
    # Newer SDKs may add fields; ignoring them keeps older gateways compatible.
    model_config = ConfigDict(extra="ignore")

    session_id: Identifier = Field(description="Runtime session identifier")
    occurred_at: Timestamp


class SessionStartEvent(_SessionEvent):
    type: Literal["session.start"]
    customer_id: Identifier | None = None
    end_user_id: Identifier | None = None
    framework: Label | None = None
    input: Preview = Field(default=None, description="The request that started the session")
    attributes: Attributes = Field(default_factory=dict)


class ComponentSegment(BaseModel):
    kind: Label
    name: Label


class ToolCallRef(BaseModel):
    """A tool call the model requested in this response."""

    model_config = ConfigDict(extra="ignore")

    id: Identifier
    name: Label
    # The skill or subagent named in the call's arguments (``Skill``, ``Task``), so the
    # call resolves to that component; never the arguments themselves.
    target: Label | None = None
    component: Annotated[list[ComponentSegment], Field(max_length=MAX_COMPONENT_DEPTH)] | None = (
        None
    )


class ToolResultRef(ToolCallRef):
    """A tool result that entered this call's input for the first time.

    ``tokens`` is the client's estimate of the result's size; the result text itself is
    never sent. ``name`` may be omitted when an earlier event already named the call.
    """

    name: Label | None = None
    tokens: Tokens = 0


class LlmCallEvent(_SessionEvent):
    type: Literal["llm.call"]
    call_id: Identifier = Field(description="Provider response id; the idempotency key")
    model: Label
    provider: Label | None = None
    response_model: Label | None = None
    agent_name: Label | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    started_at: Timestamp | None = None
    latency_ms: Annotated[int, Field(ge=0, le=86_400_000)] | None = None
    finish_reason: Label | None = None
    error_type: Label | None = None
    cost_usd: Usd | None = None
    attributes: Attributes = Field(default_factory=dict)
    # Token attribution: which tools this call used and which tool launched it.
    tool_calls: Annotated[list[ToolCallRef], Field(max_length=MAX_TOOL_REFS)] = Field(
        default_factory=list
    )
    tool_results: Annotated[list[ToolResultRef], Field(max_length=MAX_TOOL_REFS)] = Field(
        default_factory=list
    )
    parent_tool_call_id: Identifier | None = Field(
        default=None, description="Set on a subagent's calls: the tool call that delegated"
    )


class SessionEndEvent(_SessionEvent):
    type: Literal["session.end"]
    status: Literal["completed", "failed", "interrupted"] = "completed"
    output: Preview = None
    cost_usd: Usd | None = Field(
        default=None, description="Runtime-reported running total for the session"
    )


class SessionTurnEvent(_SessionEvent):
    """One finished turn's request and answer, for runtimes that keep a session open
    across turns (coding assistants). It never changes the session's status."""

    type: Literal["session.turn"]
    occurred_at: Timestamp = Field(description="When the turn's request was made")
    input: Preview = None
    output: Preview = None


TelemetryEvent = Annotated[
    SessionStartEvent | LlmCallEvent | SessionEndEvent | SessionTurnEvent,
    Field(discriminator="type"),
]
_EVENT_ADAPTER: TypeAdapter[TelemetryEvent] = TypeAdapter(TelemetryEvent)


class TelemetryBatchRequest(BaseModel):
    events: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_BATCH_EVENTS)


class RejectedEvent(BaseModel):
    index: int
    reason: str


class TelemetryIngestResult(BaseModel):
    accepted: int = Field(description="Events stored or applied")
    duplicates: int = Field(description="LLM calls already recorded (safe retries)")
    rejected: list[RejectedEvent] = Field(default_factory=list)


@dataclass(frozen=True)
class ParsedBatch:
    events: tuple[tuple[int, TelemetryEvent], ...]
    rejected: tuple[RejectedEvent, ...]


def parse_events(raw_events: Sequence[Mapping[str, Any]]) -> ParsedBatch:
    """Validate each event independently, keeping its batch index for error reporting."""

    events: list[tuple[int, TelemetryEvent]] = []
    rejected: list[RejectedEvent] = []
    for index, raw in enumerate(raw_events):
        try:
            events.append((index, _EVENT_ADAPTER.validate_python(raw)))
        except ValidationError as exc:
            rejected.append(RejectedEvent(index=index, reason=_first_error(exc)))
    return ParsedBatch(events=tuple(events), rejected=tuple(rejected))


def _first_error(exc: ValidationError) -> str:
    error = exc.errors(include_url=False, include_input=False)[0]
    location = ".".join(str(part) for part in error["loc"])
    return f"{location}: {error['msg']}" if location else error["msg"]
