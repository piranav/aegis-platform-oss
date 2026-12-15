# Token drivers and pricing

Aegis shows which tools, MCP servers, connectors, skills, and subagents drive an agent's
token spend, on which model, and at what cost, on three pages:

- **Session** → "Where the tokens went" for that run.
- **Agent** → "Token drivers · last 30 days".
- **Subscriptions → person → assistant** → "What drives Claude Code's / Codex's tokens".

## How tokens are attributed

Tools don't spend tokens; model calls do. Each `llm.call` telemetry event can say which
tool calls the response made (`tool_calls`), which tool results its input read for the
first time (`tool_results`, with an estimated size; never the text), and, for a
subagent's calls, which tool call launched it (`parent_tool_call_id`). The gateway stores
these links (`llm_tool_calls`) and recomputes the session's attribution on every ingest
(`aegis/tokenomics/attribution.py`):

| Driver | Method | Certainty |
|---|---|---|
| Tool results | A result is re-read by every later call in the thread. Each call's input is split across the results then in context by size, capped at the call's real input; cached and cache-write shares follow the call. | Estimated |
| Delegated | Every model call a subagent made belongs to the tool call that launched it. | Exact |
| Remainder | System prompt, conversation, reasoning, and tool definitions. | Shown as "Prompts, conversation & reasoning" |

Producers: OpenAI Agents SDK (`AegisRunHooks`, from responses and tool results), Claude
Agent SDK (message stream, `parent_tool_use_id`), and the Claude Code / Codex plugin
(transcripts and rollout files, sizes computed locally).

## Prices

`aegis/pricing/catalog.py` holds published list prices (Anthropic and OpenAI, read
2026-10-06). Models not listed have no price until an organization sets one:
`PUT /v1/pricing/models/{model}` (admin) or the "Set price" link on any token-drivers
card. Costs are computed at read time, so price changes apply to history.

"Try" suggests the next tier down in the same family with the same tokens at its price.
It is a candidate to test, never a claim that quality holds.

## Limits

- Tool-result sizes are estimated at ~4 characters per token.
- Tool definition overhead is not yet split per tool; it sits in the remainder.
- Claude Code subagents in separate transcript files are not yet read; interleaved
  (older) subagent lines are attributed to an unnamed subagent.
