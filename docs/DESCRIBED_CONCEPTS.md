# Described concepts

Some rule conditions are judged by meaning, not by format: "searching a public
marketplace", "personal data about someone", "a competitor's product". A regular
expression over the tool arguments can only approximate these, and misses what is said in
other words. (The production rule `block-public-marketplace-requests` let
`WebSearch "Sony headphones price Amazon eBay"` through because its regex expected
`amazon.`.) A described concept states the condition in words, and Jev judges it for every
call the rule could apply to.

```
concept "public marketplace sites"
  kind described
  description "Searching, browsing or fetching public online marketplaces such as Amazon, eBay, Etsy or Facebook Marketplace"
  not "Cloud provider documentation or APIs, such as AWS docs or amazonaws.com"

policy "block-public-marketplace-requests"
  when NetworkRequestAction
  where concept "public marketplace sites"
  then deny
  reason "Agents may not search or browse public marketplaces."
```

`kind described "<description>"` on the concept line is the one-line form. `not` is
optional and says what does not count; near-misses that share words with the concept (AWS
for Amazon) belong there. A described concept has no `match` lines.

Three built-in concepts can be used without a concept block:
`where concept "personal data"`, `"health data"` and `"credentials"`. They ask the same
questions as tool-result screening ([RESULT_SCREENING.md](RESULT_SCREENING.md)), about the
call instead of its result.

The rule assistant drafts described concepts by default for anything judged by meaning
(kinds of sites, topics, intents, categories of data) and keeps `match` for exact names,
paths, commands and numbers.

## How it is evaluated

1. **Compile.** The concept becomes a boolean test on the action:
   `sh:path aegis:matchesConcept ; sh:hasValue "<concept id>"`. The shape also carries the
   concept's label and texts (`aegis:describedConcept`), and the published rule version
   keeps them in its selectors, so the runtime can ask about them without the DSL. The id
   is the label's slug plus a hash of the label and both texts: editing a description makes
   a new concept, so cached answers and duplicate checks never mix the two.
2. **Collect.** Before classifying a call, the engine collects the described concepts of
   every rule that applies to the agent (the registry manifest's selectors, plus any
   legacy shapes).
3. **Ask.** The Jev classifier adds one Noul per concept (`concept:<id>`) to its
   classification request, so they are answered in parallel with the action classes, in
   the same round trip. With another classifier, the organization's concept judge asks them
   in a separate Jev request that runs alongside the classification.
4. **Decide.** A concept matches when Jev's probability is at least 0.5
   (`CONCEPT_THRESHOLD` in `aegis/concepts.py`). Each matched concept is added to the action
   graph as `aegis:matchesConcept "<id>"`, and SHACL decides as usual.
5. **Cache.** Answers are cached per call (agent, tool, arguments, user) and concept, apart
   from the classification. When the classification is cached and a rule adds a concept,
   only that concept is asked.

Exact formats are a deterministic first pass. The built-in `credentials` concept matches
without asking Jev when the arguments contain a recognised key or token format, and
`personal data` when they contain an SSN, a card number that passes Luhn, or an IBAN. A
pre-filter can only say yes: when it finds nothing, Jev decides. Email addresses and phone
numbers are left to Jev, since recipients and support lines appear in ordinary calls.

## When Jev cannot answer

If Jev fails or times out, the concept is unanswered and follows the agent's failure mode:

| Agent | Failure mode | An unanswered concept counts as |
|---|---|---|
| Coding-assistant subscription | the organization's `subscription_failure_mode` (default `open`) | open: not matched; closed: matched |
| Any other agent | closed, like the rest of evaluation | matched |

Matched means the rule's other conditions still have to hold: a deny rule denies, an
escalate rule asks for review. Pre-filter matches count either way. The Jev classifier's
timeouts apply (3 seconds and two attempts when a fallback classifier is configured), and
when Jev fails the fallback classifier classifies the call while the concepts follow the
failure mode. The cause is recorded in the classifier signals (`concept_error`,
`fallback_error`).

## Audit

Each input decision's audit event records every concept that was judged under
`kernel.concepts`:

```json
{"id": "public-marketplace-sites-a1f98918a9", "label": "public marketplace sites",
 "matched": true, "probability": 0.93, "threshold": 0.5, "source": "jev",
 "failure_mode": null, "rules": ["block-public-marketplace-requests"]}
```

`source` is `jev`, `cache`, `prefilter`, or `unavailable` (then `probability` is null and
`failure_mode` says how it was counted).

## Conflict checking

The constraint registry ([CONSTRAINT_REGISTRY.md](CONSTRAINT_REGISTRY.md)) treats each
described concept as an opaque boolean: two rules with the same concept and conditions are
duplicates, rules with different descriptions are not, and an overlap's witness lists the
concepts it assumes (`"concepts": {"<id>": true}`). Concepts never match during result
checks, because they are judged with the request. Regex conditions in the same rule are
still verified exactly.

## Cost

- Local overhead (stubbed Jev, `evaluate()` p50): none measurable with one concept rule,
  about 3 ms with five, mostly from the extra shapes in SHACL.
- Network: the concepts are extra Nouls in the classification request, not an extra round
  trip. Live TypeSafe (2026-10-31, `jev-latest`, 11 labelled calls × 3, caches off):

  | Concepts asked | p50 | p95 |
  |---|---|---|
  | 0 | 79 ms | 161 ms |
  | 2 | 77 ms | 142 ms |
  | 5 | 79 ms | 131 ms |

  No measurable extra latency per call. Accuracy at the 0.5 threshold:
  `public marketplace sites` 21/21 (including AWS docs, amazonaws.com and "amazon
  rainforest" as negatives), `personal data` 12/12 (including personal details in plain
  words). Re-run with `TYPESAFE_API_KEY=... python -m scripts.eval_described_concepts`
  before moving the Jev model pin.

## Where regex still decides

- `match ... tool_args_text matches` and `data_category` concepts written before described
  concepts compile to regex and stay regex-decided until they are rewritten as described.
- The built-in code-agent shapes (`policies/aegis-builtin/code_agents.ttl`) match secret
  file paths, destructive commands and protected branches by pattern; these are exact
  formats.
- Request-side personal and health data is otherwise judged by Jev: the `PIIAccess` and
  `PHIAccess` action classes, the exfiltration question that raises risk, and the built-in
  concepts above. The offline `pattern` classifier (development only) uses keywords.
