"""Field extractors: how a rule's fields are read from a tool call, written as data.

A rule such as ``where target_branch = "main"`` can only be checked if the call's graph
carries ``target_branch``. Which argument, shell word, or plugin fact holds it is not
written in code: it is an :class:`ExtractorSpec`, a small declarative document read by the
one interpreter in this module. Aegis ships a built-in spec (``extractors_builtin.json``);
when a rule is published, a model extends it for that rule (see
:mod:`aegis.extractor_author`), and the additions are stored with the rule's version.
At runtime the built-in spec and the additions of every rule that applies are merged.

A spec can only *add* ways to find a value: additions never remove a built-in source. A
field the spec can't resolve for a call it applies to is reported as unknown, and the
validator then holds the rules that check it for a person, instead of allowing the call.

Sources a field can be read from:

- ``arg``: tool argument names, at the top level or one object deep.
- ``fact``: a fact the assistant plugin observed (``tool_args["_aegis"][fact]``).
- ``program`` (shell): a command the call runs, matched by program and subcommand. It
  yields nothing (``none``), a plugin fact (``use_fact``), the values of flags
  (``flag_values``), or positional words (``positionals_from``), with ``default_fact``
  when no positional is given, ``optional`` when a command without one simply has no
  value (``cat`` reading stdin), and ``unknown_if`` for flags that make the value
  unknowable. It may also change a fact for later commands (``sets_fact``: ``git
  checkout -b x``). A command of a program some source names, matched by none, makes
  the field unknown.
- ``any_command``: any shell command counts as handled, yielding nothing.

Each field has a kind (:data:`FIELDS`): ``text`` fields keep the values read, a ``count``
field is how many distinct values were read (``recipients``: the addresses in ``to``,
``cc`` and ``bcc``), and a ``number`` field is the largest number read. A field marked
``optional`` has no value when nothing is read, instead of an unknown one.

There is deliberately no regular-expression source: values come from parsed structure,
so an authored spec can't be slow or match more than it says.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

PLUGIN_KEY = "_aegis"
MAX_VALUES = 16
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")
_COMMAND_PREFIXES = {"sudo", "env", "command", "exec", "nohup", "time"}


@dataclass(frozen=True)
class FieldDef:
    """A field rules can check that is read from the call by extractors."""

    predicate: str  # AEGIS predicate name
    kind: str  # "text", "count" or "number"
    description: str


# DSL field -> how it is read. A new field is declared here and in the built-in spec; the
# graph, the publication check and the extractor author all follow this table.
FIELDS: dict[str, FieldDef] = {
    "path": FieldDef(
        "targetPath", "text", "the files or directories the call reads, writes, moves or deletes"
    ),
    "target_branch": FieldDef(
        "targetBranch",
        "text",
        "the git branch the call writes commits to (commit, push, merge ...)",
    ),
    "recipients": FieldDef(
        "recipientCount",
        "count",
        "the people, addresses or channels a message is sent to; the rule checks how many",
    ),
    "row_count": FieldDef(
        "rowCount",
        "number",
        "how many records the call asks for, returns or changes, as stated in its arguments",
    ),
}
EXTRACTED_FIELDS: dict[str, str] = {name: f.predicate for name, f in FIELDS.items()}
FIELD_DESCRIPTIONS: dict[str, str] = {name: f.description for name, f in FIELDS.items()}
KINDS: dict[str, str] = {f.predicate: f.kind for f in FIELDS.values()}


def _words():
    return Field(default_factory=list, max_length=64)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FactChange(_Strict):
    """How a command changes a fact for the commands after it."""

    flags: list[str] = _words()  # the fact becomes the word after one of these flags
    positional: int | None = None  # else this positional word
    unless: list[str] = _words()  # unchanged when one of these words is present (``--``)


class Source(_Strict):
    arg: list[str] = _words()
    fact: str | None = None
    program: str | None = Field(default=None, max_length=64)
    subcommands: list[str] = _words()  # empty: any subcommand
    any_command: bool = False
    none: bool = False
    use_fact: str | None = None
    flag_values: list[str] = _words()
    positionals_from: int | None = Field(default=None, ge=0, le=8)
    after: str | None = Field(default=None, max_length=4)
    default_fact: str | None = None
    unknown_if: list[str] = _words()
    value_opts: list[str] = _words()  # options of the subcommand that take a value
    optional: bool = False  # no value written means none (``cat`` reading stdin), not unknown
    sets_fact: dict[str, FactChange] = Field(default_factory=dict, max_length=4)


class FieldSpec(_Strict):
    applies_to: list[str] = _words()  # action classes the field is read for
    sources: list[Source] = Field(default_factory=list, max_length=64)
    # A value equal to a key is replaced by that fact (``HEAD`` -> the checked-out branch).
    replace_with_fact: dict[str, str] = Field(default_factory=dict, max_length=16)
    strip_prefixes: list[str] = _words()
    split_on: list[str] = Field(default_factory=list, max_length=4)  # "a@x, b@y" -> 2 values
    optional: bool = False  # nothing read means no value, not an unknown one


class TypeHint(_Strict):
    """A command that plainly makes the call an action of ``type``."""

    program: str = Field(max_length=64)
    subcommands: list[str] = _words()
    type: str


class ProgramSpec(_Strict):
    global_value_opts: list[str] = _words()  # ``git -C repo push``


class ExtractorTest(_Strict):
    """A call and what the spec must read from it: values, ``[]`` for nothing, or
    ``None`` for unknown."""

    description: str = Field(default="", max_length=300)
    tool_name: str = "Bash"
    action_types: list[str] = _words()
    tool_args: dict[str, Any]
    field: str
    expect: list[str] | None


class ExtractorSpec(_Strict):
    fields: dict[str, FieldSpec] = Field(default_factory=dict, max_length=16)
    types: list[TypeHint] = Field(default_factory=list, max_length=128)
    programs: dict[str, ProgramSpec] = Field(default_factory=dict, max_length=32)
    tests: list[ExtractorTest] = Field(default_factory=list, max_length=128)

    def merged(self, *additions: ExtractorSpec | dict | None) -> ExtractorSpec:
        """This spec plus ``additions``: sources, hints and tests are appended."""
        out = self.model_copy(deep=True)
        for raw in additions:
            if not raw:
                continue
            extra = raw if isinstance(raw, ExtractorSpec) else ExtractorSpec.model_validate(raw)
            for name, spec in extra.fields.items():
                mine = out.fields.setdefault(name, FieldSpec())
                mine.applies_to = _union(mine.applies_to, spec.applies_to)
                mine.sources = [*mine.sources, *(s for s in spec.sources if s not in mine.sources)]
                mine.replace_with_fact = {**spec.replace_with_fact, **mine.replace_with_fact}
                mine.strip_prefixes = _union(mine.strip_prefixes, spec.strip_prefixes)
                mine.split_on = _union(mine.split_on, spec.split_on)
                mine.optional = mine.optional or spec.optional
            out.types = [*out.types, *(t for t in extra.types if t not in out.types)]
            for name, prog in extra.programs.items():
                mine = out.programs.setdefault(name, ProgramSpec())
                mine.global_value_opts = _union(mine.global_value_opts, prog.global_value_opts)
            out.tests = [*out.tests, *(t for t in extra.tests if t not in out.tests)]
        return out


@dataclass
class Resolved:
    """Values read for each field, by AEGIS predicate name, and the fields left unknown."""

    values: dict[str, list[str]] = field(default_factory=dict)
    unknown: set[str] = field(default_factory=set)


@cache
def builtin_spec() -> ExtractorSpec:
    path = Path(__file__).with_name("extractors_builtin.json")
    return ExtractorSpec.model_validate(json.loads(path.read_text()))


def spec_for(additions: list[dict | None]) -> ExtractorSpec:
    """The built-in spec merged with rules' stored additions."""
    additions = [a for a in additions if a]
    return builtin_spec().merged(*additions) if additions else builtin_spec()


# ----------------------------------------------------------------------------- reading


def plugin_facts(tool_args: dict[str, Any]) -> dict[str, Any] | None:
    facts = tool_args.get(PLUGIN_KEY)
    return facts if isinstance(facts, dict) else None


def invocations(command: str) -> list[list[str]]:
    """Each simple command's argv in a shell string, past variable assignments and
    ``sudo``-like prefixes."""
    found = []
    for segment in _SEGMENT_SPLIT.split(command):
        try:
            argv = shlex.split(segment.strip().lstrip("({").strip())
        except ValueError:
            argv = segment.split()
        while argv and (
            ("=" in argv[0] and not argv[0].startswith("-")) or argv[0] in _COMMAND_PREFIXES
        ):
            argv = argv[1:]
        if argv:
            found.append(argv)
    return found


def program_of(argv: list[str]) -> str:
    return argv[0].rsplit("/", 1)[-1]


def split_subcommand(spec: ExtractorSpec, argv: list[str]) -> tuple[str | None, list[str]]:
    """The subcommand (first word after global options) and the words after it."""
    value_opts = set(spec.programs.get(program_of(argv), ProgramSpec()).global_value_opts)
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in value_opts else 1
    if i >= len(argv):
        return None, []
    return argv[i], argv[i + 1 :]


def implied_types(spec: ExtractorSpec, commands: list[str]) -> list[str]:
    """Action types the commands plainly establish, from the spec's type hints."""
    found: list[str] = []
    for command in commands:
        for argv in invocations(command):
            sub, _ = split_subcommand(spec, argv)
            for hint in spec.types:
                if hint.program == program_of(argv) and (
                    not hint.subcommands or sub in hint.subcommands
                ):
                    found.append(f"aegis:{hint.type}")
    return list(dict.fromkeys(found))


def resolve(
    spec: ExtractorSpec, type_names: set[str], tool_args: dict[str, Any], commands: list[str]
) -> Resolved:
    """Read every field the spec defines and whose classes the call belongs to."""
    out = Resolved()
    for name, field_spec in spec.fields.items():
        if field_spec.applies_to and not type_names & set(field_spec.applies_to):
            continue
        values, known = _resolve_field(spec, field_spec, tool_args, commands)
        key = EXTRACTED_FIELDS.get(name, name)
        values = _as_kind(KINDS.get(key, "text"), values)
        if values:
            out.values[key] = values[:MAX_VALUES]
        if not known:
            out.unknown.add(key)
    return out


def _resolve_field(
    spec: ExtractorSpec, field_spec: FieldSpec, tool_args: dict[str, Any], commands: list[str]
) -> tuple[list[str], bool]:
    observed = plugin_facts(tool_args) or {}
    facts = {k: v for k, v in observed.items() if isinstance(v, str) and v.strip()}

    values: list[str] = []
    recognized = False
    known = True
    for source in field_spec.sources:
        found = _arg_values(tool_args, source.arg) if source.arg else []
        if found:
            recognized = True
            values.extend(found)
        if source.fact and source.fact in observed:
            recognized = True
            values.extend(_strings(observed[source.fact]))

    shell = [s for s in field_spec.sources if s.program or s.any_command]
    for command in commands:
        if any(s.any_command for s in shell):
            recognized = True
        for argv in invocations(command):
            relevant = [s for s in shell if s.program == program_of(argv)]
            if not relevant:
                continue
            sub, args = split_subcommand(spec, argv)
            source = next((s for s in relevant if not s.subcommands or sub in s.subcommands), None)
            if source is None:
                known = False  # a command of a program the field cares about, not understood
                continue
            if not source.subcommands:
                args = argv[1:]  # a program without subcommands (rm): every word is an argument
            recognized = True
            if not source.none:
                found = _command_values(source, args, facts)
                if found is None:
                    known = False
                else:
                    values.extend(found)
            for fact, change in source.sets_fact.items():
                changed = _changed_fact(change, args)
                if changed:
                    facts[fact] = changed

    if not values and not recognized and not field_spec.optional:
        known = False
    values, complete = _finish(field_spec, values, facts)
    return values, known and complete


def _command_values(source: Source, args: list[str], facts: dict[str, str]) -> list[str] | None:
    """Values a matched command yields, or None when they can't be told."""
    if any(a in source.unknown_if for a in args):
        return None
    if source.use_fact:
        return [facts[source.use_fact]] if source.use_fact in facts else None
    found: list[str] = []
    if source.flag_values:
        for i, word in enumerate(args):
            for flag in source.flag_values:
                if word == flag and i + 1 < len(args):
                    found.append(args[i + 1])
                elif word.startswith(flag + "="):
                    found.append(word.split("=", 1)[1])
    if source.positionals_from is not None:
        positional = _positionals(args, set(source.value_opts) | set(source.flag_values))
        found.extend(positional[source.positionals_from :])
    if source.after:
        found = [v.rsplit(source.after, 1)[-1].lstrip("+") for v in found]
    found = [v for v in found if v]
    if not found:
        # The command is one that has a value, but it isn't written in it.
        if source.default_fact and source.default_fact in facts:
            return [facts[source.default_fact]]
        return [] if source.optional else None
    return found


def _positionals(args: list[str], value_opts: set[str]) -> list[str]:
    out, i = [], 0
    while i < len(args):
        word = args[i]
        if word == "--":
            return [*out, *args[i + 1 :]]
        if word in value_opts:
            i += 2
            continue
        if not word.startswith("-"):
            out.append(word)
        i += 1
    return out


def _changed_fact(change: FactChange, args: list[str]) -> str | None:
    if any(w in change.unless for w in args):
        return None
    for i, word in enumerate(args):
        if word in change.flags and i + 1 < len(args):
            return args[i + 1]
    if change.positional is not None:
        positional = [a for a in args if not a.startswith("-")]
        if len(positional) > change.positional:
            return positional[change.positional]
    return None


def _finish(
    field_spec: FieldSpec, values: list[str], facts: dict[str, str]
) -> tuple[list[str], bool]:
    """Normalized values, and False when one stood for a fact that wasn't observed."""
    out, complete = [], True
    for separator in field_spec.split_on:
        values = [part for value in values for part in value.split(separator)]
    for value in values:
        value = value.strip()
        if value in field_spec.replace_with_fact:
            value = facts.get(field_spec.replace_with_fact[value], "")
            complete &= bool(value)
        for prefix in field_spec.strip_prefixes:
            if value.startswith(prefix):
                value = value[len(prefix) :]
        if value:
            out.append(value)
    return list(dict.fromkeys(out)), complete


def _arg_values(tool_args: dict[str, Any], keys: list[str]) -> list[str]:
    for scope in (tool_args, *(v for k, v in tool_args.items() if k != PLUGIN_KEY)):
        if not isinstance(scope, dict):
            continue
        for key in keys:
            found = _strings(scope.get(key))
            if found:
                return found
    return []


def _strings(value: Any) -> list[str]:
    """A value's text: a string, a number, or each item of a list. A list item that is an
    object counts once, by its first text (``{"emailAddress": {"address": ...}}``)."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, int | float) and not isinstance(value, bool):
        return [str(value)]
    if isinstance(value, (list, tuple)):
        return [text for item in value if (text := _first_text(item))]
    return []


def _first_text(value: Any) -> str:
    if isinstance(value, dict):
        return next((t for v in value.values() if (t := _first_text(v))), "")
    found = _strings(value) if not isinstance(value, (list, tuple)) else []
    return found[0] if found else ""


def _as_kind(kind: str, values: list[str]) -> list[str]:
    """Text values as they are; a count, or the largest number, as one value."""
    if kind == "count":
        return [str(len(values))] if values else []
    if kind == "number":
        numbers = [n for v in values if (n := _number(v)) is not None]
        return [_shown_number(max(numbers))] if numbers else []
    return values


def _number(text: str) -> float | None:
    try:
        number = float(text.replace(",", ""))
    except ValueError:
        return None
    return number if number == number and number >= 0 else None


def _shown_number(number: float) -> str:
    return str(int(number)) if number.is_integer() else str(number)


def _union(a: list, b: list) -> list:
    return list(dict.fromkeys([*a, *b]))


# ----------------------------------------------------------------------------- checking


def run_tests(spec: ExtractorSpec, tests: list[ExtractorTest] | None = None) -> list[str]:
    """Failures of ``tests`` (default: the spec's own) as readable lines; empty when all pass."""
    from aegis.tool_code_inference import shell_commands

    failures = []
    for test in spec.tests if tests is None else tests:
        types = [t if ":" in t else f"aegis:{t}" for t in test.action_types]
        commands = shell_commands(types, test.tool_args)
        names = {t.split(":", 1)[-1] for t in [*types, *implied_types(spec, commands)]}
        got = resolve(spec, names, test.tool_args, commands)
        key = EXTRACTED_FIELDS.get(test.field, test.field)
        actual: list[str] | None = None if key in got.unknown else got.values.get(key, [])
        if actual != test.expect:
            failures.append(
                f"{test.description or test.tool_args}: expected {test.field} "
                f"{_shown(test.expect)}, got {_shown(actual)}"
            )
    return failures


def _shown(value: list[str] | None) -> str:
    return "unknown" if value is None else json.dumps(value)
