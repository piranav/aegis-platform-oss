# Writing Aegis rules

Aegis rules describe which actions to check, which facts matter and when to block a call or ask a person. Write them in the Aegis domain-specific language (DSL). The server compiles each rule into SHACL, a language for checking facts in a graph. You can write and test rules without editing that graph.

[First rule](#write-your-first-rule) · [Syntax](#syntax-at-a-glance) · [Fields](#choose-a-field) · [Examples](#examples) · [Concepts](#reuse-a-condition) · [Testing](#test-before-rollout)

## Write your first rule

Suppose a support agent can look up inventory but must never delete it. Find the exact tool name in your integration or an audit event. This example assumes the tool is called `delete_inventory`.

```aegis
constraint "Protect inventory"
  when Action
  where tool_name = "delete_inventory"
  then deny
  reason "Inventory deletion must go through the operations team."
```

1. Open **Rules → Create rule** with an account that can author rules. Choose **My agents only** for a first experiment if available, or use an isolated test team.
2. Enter **Protect inventory** as the rule name. Select **Advanced: edit rule source** and replace the generated text with the entire example. The basic builder also supports this particular rule.
3. Select **Check rule**. This checks the proposal against active rules without saving it or executing a tool.
4. Review the scope before selecting **Save rule**. A new **Company-wide** rule applies to the organization immediately. **A team** applies to that team and its descendants. **My agents only** saves a personal rule that you must assign to an agent. Check **Where they apply** before testing.
5. Use an agent with a simulated tool and inspect the decision in **Audit**. The integration must honor the decision before executing anything.

| Proposed call | Expected effect of this rule |
| --- | --- |
| `delete_inventory` on any item | Deny |
| `read_inventory` | No match |
| `inventory` with an argument named `delete` | No match. This rule checks the tool name only. |

**No match leaves other rules in force.** Look for the rule name or reason in the decision. A denial by another rule does not prove this one worked.

## Syntax at a glance

Submit **one constraint per saved rule**. Put any local concept definitions first. Use one clause per line, lowercase keywords, double-quoted strings and the exact capitalization of class names. Indentation is for readability. Blank lines and whole lines starting with `#` are ignored.

| Clause | Meaning |
| --- | --- |
| `constraint "Name"` | Starts the rule. The older spelling `policy` is accepted. |
| `when ClassName` | Required at least once. Repeating it targets **any** of the listed classes. |
| `where field operator value` | With an effect, **all** conditions must match to trigger it. |
| `where concept "Label"` | Adds the conditions of a named concept. |
| `require user_context` | Requires a true Boolean fact. Use a separate rule for a mandatory requirement. |
| `limit 5 per 1 hour` | Applies the effect when the next matching call would exceed the budget. |
| `then deny` | Blocks the matching action or result. |
| `then escalate` | Holds the action for review. The caller must support confirmation. |
| `reason "Message"` | Explains the decision. Give a safe next step and omit sensitive data. |

There is no `then allow`, `else`, inline `or` or `to` clause. For alternatives on a single field, use `in`. For alternatives involving different fields, write separate rules. An explicit deny wins over an escalation.

### Operators

| Operator | Example with an explicit effect | Meaning |
| --- | --- | --- |
| `=` | `where tool_name = "refund"` | Exact value. Strings are case-sensitive. |
| `>` | `where amount > 1000` | Strictly greater. Exactly 1,000 does not trigger it. |
| `in` | `where tool_name in ["refund", "void"]` | Membership in a nonempty JSON array of scalar values. |
| `matches` | `where path matches "(^|/)[.]env$"` | Regular expression. Anchor it when the whole value or suffix matters. |

Write numbers and Booleans without quotes. Use `true`, not `"true"`. Risk levels are ontology identifiers such as `"aegis:HighRisk"`. Use `=` for equality, not `==`. The language does not implement `>=`, `<`, `<=` or `!=`. For amounts, prefer numeric bounds because integer and decimal RDF terms can differ under equality.

The registry verifies a subset of regular expressions. Use literals, character ranges, groups, alternatives, repetition and outer anchors. Avoid flags, lookarounds, word boundaries and backreferences. A pattern can compile locally and still be rejected at activation. The example uses `[.]` for a literal period to avoid backslash escaping.

### Triggers and requirements have different meanings

With `then deny` or `then escalate`, the conditions describe what triggers that effect. Without a condition, the effect covers every targeted action. **Removing `then` can reverse the meaning of a rule.**

Without an effect or limit, `where` describes a requirement. For example, `where tool_name in ["lookup", "search"]` restricts present values to that list. Adding `then deny` instead blocks those two names. A bare `where amount > 1000` compiles to a maximum of 1,000. Use explicit effects for thresholds to make the intent clear.

`require` checks for a true value, not the presence of arbitrary text or numbers. It applies independently of trigger conditions. Keep it separate from conditional effects. This rule requires a user ID for either email or notification actions.

```aegis
constraint "Identify the requester"
  when EmailAction
  when NotificationAction
  require user_context
  reason "Sign in before sending a message."
```

## Choose a field

Start with `when Action` for a known tool name regardless of category. Choose a narrower class when the type of action matters. A call can have several types. Subclasses inherit checks on their ancestors.

| Area | Action classes |
| --- | --- |
| All actions | `Action` |
| Finance | `FinancialAction`, `MoneyTransfer`, `AccountModification` |
| Data | `DataAccessAction`, `DatabaseQuery`, `PIIAccess`, `PHIAccess` |
| Messaging | `CommunicationAction`, `EmailAction`, `NotificationAction` |
| Destructive operations | `DestructiveAction` |
| Development | `CodeAction`, `FileAccessAction`, `ShellCommandAction`, `GitCommitAction`, `PackageInstallAction`, `NetworkRequestAction` |

Use the short class name in `when`. The [ontology](../aegis/ontology/governance.ttl) defines the hierarchy.

| Fields | What Aegis evaluates |
| --- | --- |
| `tool_name`, `tool_args_text` | Tool name and text representation of its arguments. Prefer a structured field when available. |
| `agent`, `user_context`, `human_approval` | Agent name, whether a user ID exists and whether the call carries approval. Use assignments for access scope. |
| `amount`, `target_entity`, `risk_level` | Classified amount, destination or entity, and risk. Risk values include `aegis:LowRisk`, `aegis:MediumRisk`, `aegis:HighRisk` and `aegis:CriticalRisk`. |
| `path`, `command`, `target_branch` | File path, shell command and Git destination inferred from the call. |
| `recipients`, `row_count` | Recipient count and row count where available. Result metadata can provide the returned row count. |
| `result_contains_pii`, `result_contains_phi`, `result_contains_credentials` | Boolean findings on the returned data. These require a result check. |

An arbitrary tool argument does not become a DSL field. Verify the extracted value using a realistic sample. Missing facts can prevent a trigger from matching. An extractor that marks a required field as undetermined can cause a review. Test both cases.

The compiler recognizes `timestamp`, but the verified profile excludes datetime equality and patterns. `result_data_categories` and `result_risk_assessment` are recorded for audit and are absent from the current validation graph. Use the result Booleans above. The property `described_concept` is reserved.

## Examples

Each block below is a separate rule. Adjust tool names, units and thresholds to match your integration.

### Review large refunds

```aegis
constraint "Review large refunds"
  when FinancialAction
  where tool_name in ["refund", "issue_refund"]
  where amount > 1000
  then escalate
  reason "Ask a reviewer to confirm the refund amount."
```

A classified refund of 1,001 triggers review. A refund of 1,000 and a payment of 1,001 using a different tool do not. Check that the integration uses consistent units. The DSL does not convert currencies.

### Protect the main branch in Claude Code and Codex

```aegis
constraint "Protect main"
  when GitCommitAction
  where target_branch = "main"
  then deny
  reason "Use a feature branch and open a pull request."
```

This covers Git operations classified with that target, including pushes. It does not distinguish a commit from a push. In the [branch tests](../tests/test_validator_shapes.py), a push to `main` is denied, a push to `feature/login-fix` passes this rule, and a relevant command with an undetermined branch is held for review.

The plugins enforce through assistant tool hooks. A direct terminal command outside the assistant needs separate repository controls. See [coding assistant governance](CODING_ASSISTANT_GOVERNANCE.md).

### Block access to a file named .env

```aegis
constraint "Protect environment files"
  when FileAccessAction
  where path matches "(^|/)[.]env$"
  then deny
  reason "Use the approved secret manager."
```

This matches `.env` and `app/.env` with forward-slash paths. It excludes `.env.example` and `.env.local`. Test your host's path format and the actual action types emitted by shell tools.

### Hold a result containing credentials

```aegis
constraint "Block credentials in order lookups"
  when Action
  where tool_name = "lookup_order"
  where result_contains_credentials = true
  then deny
  reason "Remove credentials from the order notes."
```

The input can pass and the result can still be withheld. Submit the output to `/v1/evaluate_result` with the input decision's audit ID or use an integration with output checks enabled. A post-tool decision cannot undo the tool's side effects. See [result screening](RESULT_SCREENING.md).

### Limit repeated calls

```aegis
constraint "Limit bulk exports"
  when Action
  where tool_name = "bulk_export"
  limit 5 per 1 hour by user
  then deny
  reason "Wait for earlier exports to leave the one-hour window."
```

Five matching calls can proceed within the window. The sixth is blocked if the first five still count. Calls without a user ID share the anonymous user bucket. Use a separate user-context requirement when individual accounting matters.

```aegis
constraint "Review the daily transfer total"
  when MoneyTransfer
  limit 50000 amount per 1 day by organization
  then escalate
  reason "Review transfers above the daily budget."
```

If the current total is 49,000, a transfer of 1,000 fits. A transfer of 1,001 would exceed the budget and trigger review.

- Use one `limit` per rule. Omit the numeric field to count calls, or sum `amount`, `recipients` or `row_count`.
- Use a positive whole number for call counts and window lengths. Supported units are seconds, minutes, hours and days, singular or plural.
- Choose `by agent` (default), `by user` or `by organization`. The gateway shares counters through PostgreSQL across workers and rule versions.
- A limit defaults to deny if `then` is omitted. A limit cannot share a rule with `require`.

## Reuse a condition

Define a concept before the constraint that uses it, or reference an approved organization concept by label. Multiple `match` lines are combined with AND. Use `in` for alternative names.

```aegis
concept "Export tools"
  kind tool
  match tool_name in ["export_csv", "export_json"]

constraint "Review exports"
  when Action
  where concept "Export tools"
  then escalate
  reason "Confirm the export destination."
```

Supported matching kinds are `tool`, `agent`, `operation`, `target_entity`, `path`, `command`, `data_category` and `tool_args_text`. The `match` clause still needs a supported field and operator.

For a judgment about meaning, use `kind described` with a description and optional `not` exclusions. Do not add `match` lines to a described concept.

```aegis
concept "Public marketplace"
  kind described
  description "Searching product listings on a public shopping marketplace"
  not "Reading a cloud provider's technical documentation"

constraint "Review marketplace searches"
  when NetworkRequestAction
  where concept "Public marketplace"
  then escalate
  reason "Confirm the source before searching a marketplace."
```

Configure [Jev](LOCAL_DEPLOYMENT.md#model-keys-and-costs) for semantic judgments. Aegis also recognizes `personal data`, `health data` and `credentials` as built-in concepts. A concept about inputs is different from screening the returned data. See [described concepts](DESCRIBED_CONCEPTS.md) for how the judgments become facts.

## Test before rollout

### Compile a rule offline

Complete the [development setup](../CONTRIBUTING.md), save one example as `rule.aegis` without the Markdown fences and run this from the repository root.

```sh
python - <<'PY'
from pathlib import Path
from uuid import uuid4
from aegis.kernel.policy import compile_artifact

source = Path("rule.aegis").read_text(encoding="utf-8")
print(compile_artifact(source, uuid4(), 1))
PY
```

This prints the compiled SHACL. It does not query your organization's approved concepts, validate against live rules, save a version or execute a tool.

### Validate against the organization

Use **Check rule** or send this JSON to `POST /v1/constraints/validate` using an authenticated user with rule authoring permission. An agent evaluation key cannot publish rules.

```json
{
  "name": "Protect inventory",
  "dsl_source": "constraint \"Protect inventory\"\n  when Action\n  where tool_name = \"delete_inventory\"\n  then deny\n  reason \"Inventory deletion must go through the operations team.\""
}
```

Include `constraint_id` when checking a replacement so the previous version is excluded. Validation compares against active rules across the organization, including rules assigned to other teams. Overlapping deny and review triggers can coexist. Contradictory mandatory requirements and equivalent copies cannot.

| Response | Next step |
| --- | --- |
| 200 | Inspect the generated shape and run positive, negative and missing-data cases in a test scope. |
| 409 | Review conflicting requirements or assign the equivalent rule that already exists. |
| 422 | Check the field, class, operator and [verified expression profile](CONSTRAINT_REGISTRY.md). |
| 503 | Verification was inconclusive. Retry or simplify the expression before activation. |

For API publication, `POST /v1/constraints` accepts `name`, `dsl_source`, `enabled`, `scope` and a team `unit_id` when applicable. **The defaults are enabled and company-wide.** For a personal draft, explicitly set `"scope": "own"` and `"enabled": false`. To revise a rule, use `POST /v1/constraints/{id}/versions`. Existing assignments follow the active version.

After rollout, confirm the effective assignment, verify the audit entry and check that the integration actually blocks or holds the tool. The [compiler](../aegis/compiler.py), [registry](../aegis/kernel/constraints.py) and [executable guide tests](../tests/test_rule_dsl_guide.py) are the reference for this release.
