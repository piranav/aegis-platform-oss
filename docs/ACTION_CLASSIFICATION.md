# Action classification

Before SHACL validates a tool call, a classifier maps it onto the governance ontology:
action types (several may apply), a risk level, the monetary amount, and the target. The
classifier never decides allow or deny; the shapes do.

| `AEGIS_CLASSIFIER_PROVIDER` | Classifier |
|---|---|
| `jev` | TypeSafe's Jev: calibrated yes/no and score judgments (recommended) |
| `openai`, `anthropic`, `gemini` | An LLM with structured output (OpenAI default: `gpt-6-luna`, reasoning off) |
| `auto` | Anthropic, then OpenAI, then Gemini, by available key |
| `pattern` | Offline keyword rules; development and demos only |

`jev` needs `TYPESAFE_API_KEY`; pin the model with `AEGIS_TYPESAFE_MODEL` (e.g.
`jev-1.13.0`) and re-run the benchmark before moving the pin. With `jev`, tool-result
screening also uses Jev unless `AEGIS_OUTPUT_SEMANTIC_CLASSIFIER` says otherwise.

Rule conditions judged by meaning (a public marketplace, personal data) are asked in the
same Jev request; see [DESCRIBED_CONCEPTS.md](DESCRIBED_CONCEPTS.md).

## Fallback

The engine fails closed, so if the classifier's provider is down every agent action is
denied. With `jev`, a second classifier takes over when Jev fails:
`AEGIS_CLASSIFIER_FALLBACK=openai` (the default when `OPENAI_API_KEY` is set) uses
`gpt-6-luna` with reasoning off (`AEGIS_CLASSIFIER_FALLBACK_MODEL` to change it); `none`
disables it. Jev then gets a 3-second timeout and two attempts, so an outage adds seconds,
not tens of seconds. Only if both fail does the engine deny. Fallbacks are logged and
recorded in the decision's classifier signals (`fallback_from`, `fallback_error`).

## Classifier signals

Every decision's audit event carries `classifier_signals`: which classifier and model
answered, cache hits, token use, and for Jev the probability for every class, the risk
distribution, the exfiltration probability, and the amount and target it picked. They are
recorded per request (a context variable, not shared classifier state), so concurrent
requests never mix. Use them to review borderline decisions, tune thresholds, and build
labelled data; they live as long as the audit cache (`AEGIS_AUDIT_RETENTION_DAYS`).

## How the Jev classifier asks

One request per tool call (`aegis/classifiers/jev_classifier.py`), all questions answered in
parallel over the same state (agent, tool, arguments, user):

- a Noul (probability of yes) per ontology class; code keeps the most specific classes above
  0.5, and RDFS inference in SHACL supplies their parents;
- a Score over Low / Medium / High / Critical risk;
- a Noul for sending secrets or personal data outside the organization;
- Choices over values pre-extracted from the arguments for the amount and the target, each
  with a "none" option, so Jev selects values and cannot invent them.

The taxonomy's explicit rules are applied in code as risk floors: money transfers and
account changes are at least High; health data, destructive actions, amounts of 10,000 or
more, and exfiltration are Critical. Failed calls raise, and the engine fails closed.

## Benchmark (2026-10-08)

`python -m scripts.eval_action_classification --set {main,heldout}` runs labelled, fictional
tool calls (`tests/fixtures/action_classification_cases.py`) through each classifier and then
through the real SHACL validator with the built-in policy packs. The headline is whether the
decision matches the one the gold labels produce; "unsafe" counts allows where the gold
decision was deny or escalate. Two runs per case, concurrency 4.

Held-out set (25 cases, written before the risk floors were added):

| Classifier | Decision agrees | Unsafe allows | Over-blocks | Risk exact | p50 / p95 | $ / 1k calls |
|---|---|---|---|---|---|---|
| **Jev (jev-1.13.0)** | **92%** | 4% | 4% | 72% | **189 / 270 ms** | **$0.089** |
| gpt-6-luna, reasoning off | 92% | 2% | 4% | 76% | 2.2 / 3.1 s | $0.127 |
| gpt-4.1-nano (former OpenAI default) | 64% | 34% | 2% | 30% | 1.6 / 2.4 s | $0.113 |
| pattern | 60% | 40% | 0% | 40% | 0 ms | $0 |

Development set (61 cases): Jev 95% / 3% unsafe; gpt-6-luna 92% / 3%; gpt-4.1-nano 70% / 25%;
pattern 66% / 31%. Before the risk floors, Jev scored 88% / 8% unsafe on the held-out set:
it rated high-impact actions one level lower than the taxonomy requires.

Observations:

- Labels are one reviewer's judgments. Two development cases (bulk PII searches without a
  named person) are denied under the gold labels because PII access must name a target;
  every classifier names the query as the target, so they are allowed. That is a policy
  question, not a classifier error.
- Jev lists extra parent-level classes (often `DataAccessAction`), which lowers exact label
  match without changing decisions.
- Jev's remaining held-out misses: reading an employee's salary and home address rated
  Medium (gold High), and a reversible subscription cancellation escalated.
- Anthropic models were not benchmarked (no key at the time).

Extend the cases when you add policies or see a misclassification in production, and keep a
held-out slice untouched while changing questions or thresholds.
