"""Writing a rule's field extractors when it is published.

A rule like ``where target_branch = "main"`` needs Aegis to read the branch from calls it
has never seen. Instead of code, a model writes *additions* to the extractor spec (see
:mod:`aegis.extractors`) together with tests: concrete calls and what must be read from
them. Aegis keeps the additions only when every test passes, the built-in ones and those
of the organization's other rules included, so a new rule can't break an existing one.
The model is told what the spec already reads, so it only fills gaps.

Without a configured model, or when no attempt passes, the rule is published without
additions: calls whose field can't be read are then held for a person (never allowed).
The same routine extends a rule's spec from a real call that was held because a field
couldn't be read (:func:`learn_from_call`).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from aegis.extractors import (
    EXTRACTED_FIELDS,
    FIELD_DESCRIPTIONS,
    FIELDS,
    ExtractorSpec,
    run_tests,
)

logger = logging.getLogger(__name__)

OPENAI_MODEL = "gpt-6.1-sol"
ANTHROPIC_MODEL = "claude-sonnet-5-5"
TIMEOUT_SECONDS = 45.0
ATTEMPTS = 2
MIN_TESTS = 3

_keys: dict[str, str | None] = {"openai": None, "anthropic": None}

INSTRUCTIONS = """You extend Aegis's field extractor spec so a governance rule can be checked.

Aegis checks rules against AI agents' tool calls (shell commands, file tools, MCP tools).
A rule's `where` clause names fields such as target_branch or path. The spec says where
in a call each field's value is found. It is JSON read by a fixed interpreter; you write
only additions, which are appended to the current spec. You can't remove or change
existing entries.

Sources, tried for a call whose action types include one of the field's `applies_to`:
- {"arg": [names]}: tool argument names, top level or one object deep.
- {"fact": name}: a fact the agent's plugin observed, in tool_args._aegis (for example
  "branch", the checked-out git branch, or "paths").
- Shell: {"program": p, "subcommands": [...]} matches a command the call runs. With
  subcommands, they are the first word after the program's global options, and the
  arguments are the words after it; with none (programs like rm), every word after the
  program is an argument. Then exactly one of:
  "none": true (handled, no value) | "use_fact": f (the value is that fact) |
  "flag_values": [flags] and/or "positionals_from": n (n-th positional word onwards,
  skipping words after "value_opts"; words after "--" are all positional), with optional
  "after": sep (keep the text after the last sep), "default_fact" (used when the command
  gives no value) and "unknown_if" (flags that make the value unknowable). A matched
  value source that finds no value and has no observed default_fact makes the field
  UNKNOWN, unless it is "optional": true (the command then simply has no value, like cat
  reading stdin). "sets_fact" changes a fact for later commands.
  A command of a program that some source names, but that no source matches, makes the
  field UNKNOWN, so describe read-only subcommands with "none": true.
- {"any_command": true, "none": true}: any shell command counts as handled.
Field options: "replace_with_fact" ({"HEAD": "branch"}; UNKNOWN when that fact wasn't
observed), "strip_prefixes", "split_on" (separators inside one value, [",", ";"] for
"a@x.com, b@x.com"), "optional" (nothing read means no value instead of UNKNOWN).
Each field has a kind, given with it: a "text" field keeps every value read; a "count"
field is the number of distinct values read (test expect ["3"]); a "number" field is the
largest number read (test expect ["5000"]).
Top level: "programs" ({"git": {"global_value_opts": ["-C"]}}), "types" (a command that
plainly makes the call an action class: {"program", "subcommands", "type"}), "fields",
"tests".

Tests are required: concrete tool calls covering the rule's examples and the realistic
ways agents phrase them (flags, global options, chained commands, plugin facts present
and absent). Each test: {"description", "tool_name", "action_types" (Aegis class names,
for example ["GitCommitAction", "ShellCommandAction"]), "tool_args", "field", "expect"}.
expect is the list of values the spec must read, [] when the call has no such value, or
null when it can't be known (for example a commit when no branch fact was observed).
Write at least 3 tests. Every test, existing ones included, must pass on the merged spec.

Only add what this rule needs that the current spec doesn't already read. If nothing is
missing, return {"tests": [...]} with tests alone. There are no regular expressions.
Never put real secrets in tests. Reply with the JSON object only."""


def configure(*, openai_api_key: str | None, anthropic_api_key: str | None) -> None:
    _keys["openai"] = openai_api_key
    _keys["anthropic"] = anthropic_api_key


def configured() -> bool:
    return bool(_keys["openai"] or _keys["anthropic"])


@dataclass
class Authored:
    """What authoring produced: ``additions`` to store (None when nothing passed),
    ``status`` (``ok``, ``failed``, ``no_model``), and the last test failures."""

    additions: dict[str, Any] | None
    status: str
    failures: list[str] = field(default_factory=list)


def rule_fields(dsl_source: str, tenant_concepts: list[dict] | None = None) -> list[str]:
    """The extractor-read fields a rule checks, by DSL name."""
    from aegis.compiler import parse_dsl

    found: list[str] = []
    for policy in parse_dsl(dsl_source, tenant_concepts=tenant_concepts):
        clauses = list(policy.where)
        for label in policy.concept_refs:
            concept = policy.concepts.get(label)
            clauses.extend(concept.matches if concept else [])
        found.extend(c.prop for c in clauses if c.prop in EXTRACTED_FIELDS)
    return list(dict.fromkeys(found))


async def author_extractors(
    *,
    dsl_source: str,
    examples: list[dict] | None,
    existing: ExtractorSpec,
    fields: list[str],
    held_call: dict[str, Any] | None = None,
) -> Authored:
    """Write and check spec additions so ``fields`` are read for this rule's calls."""
    if not fields:
        return Authored(None, "ok")
    if not configured():
        return Authored(None, "no_model")
    prompt = _prompt(dsl_source, examples, existing, fields, held_call)
    failures: list[str] = []
    for _attempt in range(ATTEMPTS):
        message = prompt
        if failures:
            message += "\n\nYour previous answer failed these checks; fix them:\n- " + (
                "\n- ".join(failures[:20])
            )
        try:
            text = await asyncio.wait_for(_complete(message), TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - authoring must never block publishing
            logger.warning("Extractor authoring model failed: %s", exc)
            failures = [f"model error: {type(exc).__name__}"]
            continue
        additions, failures = check_additions(text, existing, fields, held_call)
        if additions is not None:
            return Authored(additions, "ok")
    return Authored(None, "failed", failures)


def check_additions(
    text: str,
    existing: ExtractorSpec,
    fields: list[str],
    held_call: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Parse a model's additions and run every test on the merged spec."""
    try:
        additions = ExtractorSpec.model_validate_json(_json_object(text))
    except (ValidationError, ValueError) as exc:
        return None, [f"not a valid spec: {str(exc)[:500]}"]
    problems = [
        f"field {name!r} isn't one Aegis reads with extractors"
        for name in [*additions.fields, *(t.field for t in additions.tests)]
        if name not in EXTRACTED_FIELDS
    ]
    for name in fields:
        if sum(t.field == name for t in additions.tests) < MIN_TESTS:
            problems.append(f"write at least {MIN_TESTS} tests for {name}")
    if held_call is not None and not any(
        t.tool_args == held_call.get("tool_args") for t in additions.tests
    ):
        problems.append("include the held call as a test, with the value it should read")
    if problems:
        return None, problems
    failures = run_tests(existing.merged(additions))
    if failures:
        return None, failures
    return additions.model_dump(exclude_defaults=True), []


async def learn_from_call(
    *,
    dsl_source: str,
    examples: list[dict] | None,
    existing: ExtractorSpec,
    fields: list[str],
    tool_name: str,
    tool_args: dict[str, Any],
    action_types: list[str],
) -> Authored:
    """Propose additions that read ``fields`` from a call that was held because they
    couldn't be. A person reviews the proposal before it is stored."""
    held = {"tool_name": tool_name, "tool_args": tool_args, "action_types": action_types}
    return await author_extractors(
        dsl_source=dsl_source,
        examples=examples,
        existing=existing,
        fields=fields,
        held_call=held,
    )


def _prompt(
    dsl_source: str,
    examples: list[dict] | None,
    existing: ExtractorSpec,
    fields: list[str],
    held_call: dict[str, Any] | None,
) -> str:
    current = existing.model_dump(exclude_defaults=True)
    current["fields"] = {k: v for k, v in current.get("fields", {}).items() if k in fields}
    current["tests"] = [t for t in current.get("tests", []) if t.get("field") in fields]
    body: dict[str, Any] = {
        "rule": dsl_source,
        "rule_examples": examples or [],
        "fields_to_read": {
            name: {"means": FIELD_DESCRIPTIONS.get(name, ""), "kind": FIELDS[name].kind}
            for name in fields
            if name in FIELDS
        },
        "current_spec": current,
    }
    if held_call is not None:
        body["held_call"] = {
            **held_call,
            "note": "This real call was held because the field couldn't be read. Make the "
            "spec read it, and add the call as a test with the value it should read.",
        }
    return json.dumps(body, indent=1, default=str)


def _json_object(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the reply")
    return text[start : end + 1]


async def _complete(prompt: str) -> str:
    if _keys["openai"]:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=_keys["openai"], timeout=TIMEOUT_SECONDS)
        response = await client.responses.create(
            model=OPENAI_MODEL,
            instructions=INSTRUCTIONS,
            input=prompt,
            reasoning={"effort": "medium"},
        )
        return response.output_text
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic(api_key=_keys["anthropic"], timeout=TIMEOUT_SECONDS)
    message = await client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=8000,
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(block.text for block in message.content if block.type == "text")
