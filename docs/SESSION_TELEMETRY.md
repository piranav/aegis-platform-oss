# Session and LLM-call telemetry

Aegis governs tool calls one at a time. Telemetry adds the layer above them: the
**session**, one run of an agent from the request to the answer, with every model call
it made, the tokens each used, and the governed tool calls in between. It is the data
foundation for tokenomics (cost per customer), intent-aware governance, and ROI.

## Model

```
Organization ─ Agent ─ Session (telemetry_sessions) ─┬─ LLM call (llm_calls)
                                                     └─ Tool decision (audit_log_cache.session_key)
```

- `telemetry_sessions`: one row per `(organization, agent, external_id)`. The external id
  is the runtime's session id (a Claude session id, or one the SDK generates per OpenAI
  run). Holds attribution (`customer_id`, `end_user_id`, free-form `attributes`),
  lifecycle (`status`, `started_at`, `turn_started_at`, `ended_at`), request and answer
  previews, the runtime-reported cost, and counter rollups so list views never
  aggregate the call table.
- `llm_calls`: one row per model invocation, keyed by the provider's response id.
- Tool decisions are the existing audit rows. `/v1/evaluate` counts each tool call on its
  session, and the audit cache stores the session id in `session_key`.

`input_tokens` follows the OpenTelemetry GenAI convention: it includes cached tokens.

## Customer attribution

Attribution is declared by the agent runtime, not inferred. The SDK's
`bind_session(customer_id=..., end_user_id=..., attributes=...)` stores the values in
a context variable; the first `session.start` event of a run carries them, and they
are written to `telemetry_sessions`. Model calls and tool decisions are attributed by
joining through their session, so a run is tagged once.

- First value wins: later events cannot move a session to another customer.
- Untagged sessions (including ones created implicitly by a tool call) have a null
  `customer_id` and appear as "No customer set".
- Values are self-reported and descriptive, like `user_id` on tool calls. They drive
  reporting and never authorization. Customer ids are not Prometheus labels.
- Developer guidance (opaque ids, no personal data, one customer per session) lives in
  the SDK README under "Attributing usage to customers".

## API

| Method | Path | Caller | Purpose |
| --- | --- | --- | --- |
| POST | `/v1/telemetry/events` | Agent API key | Ingest a batch (≤500) of `session.start`, `llm.call`, `session.end`, `session.turn` |
| GET | `/v1/sessions` | `audit.read` | Keyset-paginated sessions; filter by agent, customer, status, time |
| GET | `/v1/sessions/{id}` | `audit.read` | Session with a merged timeline of model and tool calls |
| GET | `/v1/telemetry/usage` | `audit.read` | Token and call totals grouped by model, provider, agent, customer, or day |

Reads are scoped to the units the caller can audit; RLS isolates tenants underneath.

## Guarantees

- **Idempotent ingest.** Sessions are upserted; calls are deduplicated on
  `(session, call_id)`; rollups count only newly stored calls. SDK retries are safe.
- **Order-independent.** Any event can create its session. A `session.start` after an
  end reopens it (a new turn). A `session.end` applies only within the current turn,
  and the latest end wins.
- **Request and answer belong to the same turn.** A `session.start` with `input` on a
  new turn replaces the request preview and clears the previous answer; `session.end`
  sets the answer. Coding assistants keep one session open across turns, so they send
  `session.turn` (`input`, `output`, `occurred_at` = when the request was made) after
  each turn instead; it never changes the session's status, and an older turn never
  overwrites a newer one.
- **Partial success.** Events are validated one at a time. Unknown types (from a newer
  SDK) and malformed events are reported by index; the rest of the batch is stored.
- **Governance first.** Linking a tool call to its session runs in a savepoint. A
  telemetry failure is logged and never fails the governance decision.
- **Bounded input.** Previews are truncated to 4,000 characters; attributes are capped
  at 32 scalar values.

## Metrics

`aegis_telemetry_events_total{type,outcome}`, `aegis_llm_calls_total{provider,model}`,
and `aegis_llm_tokens_total{provider,model,token_type}`, all labelled by `tenant_id`.
Customer and session ids are deliberately not labels; they are unbounded.

## Limits and next steps

- Sessions without a `session.end` stay `active` (for example, a run that raised).
  An inactivity sweep can mark them `interrupted`.
- `reported_cost_usd` is the runtime's own figure (Claude reports one). Aegis-computed
  pricing belongs to the tokenomics layer: a versioned price table applied to
  `llm_calls`, plus budget rules in the DSL.
- Telemetry rows are not yet covered by the audit retention job.
- Ingest shares the per-organization request rate limit; the SDK batches (100 events
  or 2 s) and backs off on 429.
