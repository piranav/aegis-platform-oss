# Tool-result screening

Every tool result is screened for personal data (PII), health data (PHI), and credentials
before the agent sees it. Screening is layered (`aegis/result_screening/`):

1. **Deterministic detectors**, always on, offline: vendor key formats, private keys,
   JWTs, connection strings and bearer tokens, password assignments, SSNs, card numbers
   (Luhn), IBANs (mod 97), emails, phones. Placeholders, redacted values, secret
   *references* (`os.environ[...]`), documentation keys, and checksum failures are
   ignored. Findings are masked, so audits never store the secret they found.
2. **Semantic layer**, optional: judgments patterns cannot make (an address in prose, a
   diagnosis tied to a person, a password in a sentence). Either the LLM classifier or
   TypeSafe's Jev.

Results combine by union. If a configured semantic layer errors, the engine still fails
closed; with no semantic layer (the offline `pattern` setup) the detectors alone decide.

| Setting | Values |
|---|---|
| `AEGIS_OUTPUT_SEMANTIC_CLASSIFIER` | `auto` (Jev when the classifier provider is `jev`, none for `pattern`, otherwise the LLM), `llm`, `typesafe`, `none` |
| `TYPESAFE_API_KEY` | Required for `typesafe` |
| `AEGIS_TYPESAFE_MODEL` | Default `jev-latest`; pin a version (e.g. `jev-1.13.0`) once thresholds are tuned |

## Benchmark (2026-10-06)

`python -m scripts.eval_result_screening` runs 46 labelled, fictional tool results
(`tests/fixtures/result_screening_cases.py`): positives, look-alike traps, and an
adversarial "this contains no personal data" note. Two calls per case, concurrency 4.

| Classifier | PII P / R | PHI P / R | Credentials P / R | All labels right | p50 / p95 latency | Cost / 1k results |
|---|---|---|---|---|---|---|
| Detectors | 0.88 / 0.47 | – / 0.00 | 1.00 / 0.82 | 76% | ~0 ms | $0 |
| Jev (jev-1.13.0) | 0.94 / 1.00 | 1.00 / 1.00 | 1.00 / 0.82 | 93% | 109 / 204 ms | $0.03 |
| **Detectors + Jev** | 0.88 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 | **96%** | 110 / 198 ms | $0.03 |
| LLM (gpt-4.1-nano) | 0.62 / 1.00 | 0.75 / 0.60 | 0.64 / 0.82 | 59% | 2.2 / 3.8 s | ~$0.12 |
| Detectors + LLM | 0.56 / 1.00 | 0.60 / 0.60 | 0.69 / 1.00 | 59% | 2.1 / 3.8 s | ~$0.12 |

Observations:

- Jev's two credential "misses" are SSNs, which Aegis policy treats as credential-like;
  the detectors cover them, which is why the layered result is perfect on credentials.
- Jev was not moved by the adversarial note (pii 0.95) and correctly ignored redacted
  values, placeholders, env-var references, and a company support contact (pii 0.03).
- Jev is stable: repeated calls varied by at most 0.03. The LLM's PHI recall swung
  between runs (0.80 and 0.60 on identical inputs) and it over-flagged keys as PII and
  hashes or redacted values as credentials.
- Remaining errors: the detectors flag a company support email/phone as PII, and a bare
  name with an order number sits at pii 0.55, near the threshold.
- About 680 input tokens per request, most of it the four questions, not the result.

Caveats: 46 synthetic cases labelled by us; treat this as a smoke test, not a
measurement. Before relying on thresholds, evaluate on real (consented, de-identified)
customer tool output, and pin the Jev version used.

## Next steps

- **Confirm low-precision patterns with Jev.** Email and phone matches are candidates,
  not findings: ask Jev whether each belongs to a person (TypeSafe's "pre-parsed value
  extraction" pattern). Removes the support-contact false alarm.
- **Review band.** Route 0.4–0.7 probabilities to `escalate` instead of block or allow.
- **Data processing.** Jev sends tool output to TypeSafe. Zero data retention is
  offered to enterprise customers (and on Cloudflare Workers AI); make it an opt-in per
  organization, and keep the self-hosted path (an open model trained on our labels) in view.
