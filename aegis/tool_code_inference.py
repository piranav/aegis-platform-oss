"""Infer code-agent literals from tool arguments for SHACL and audit graphs.

Which argument, shell word, or plugin fact holds a field such as ``targetBranch`` is not
written here: it is data, read by :mod:`aegis.extractors` from the built-in spec and the
additions stored with each rule. This module gathers the call's shell commands and turns
what the spec reads into graph literals.

A rule can only check a field the call's graph carries. So besides the values found,
:func:`infer_code_facts` reports the fields a call needs but whose value can't be told (a
``git commit`` with no known branch), and the validator holds rules that depend on them
for review instead of letting the missing value read as "no match".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from aegis.extractors import (
    KINDS,
    ExtractorSpec,
    builtin_spec,
    implied_types,
    plugin_facts,
    resolve,
)
from aegis.namespaces import AEGIS

_COMMAND_KEYS = (
    "command",
    "cmd",
    "shell_command",
    "script",
    "line",
    "bash_command",
    "shell_cmd",
)
MAX_OBSERVED = 16
MAX_COMMAND_CHARS = 8000


@dataclass
class CodeFacts:
    """Field values found for a call, and the fields it needs but whose value is unknown.

    Keys are ``AEGIS`` predicate names (``targetPath``). A field may hold several values
    (a push to two branches); rules are checked against each of them.
    """

    values: dict[str, list[str]] = field(default_factory=dict)
    unknown: set[str] = field(default_factory=set)


def _observed(tool_args: dict[str, Any], key: str) -> list[str]:
    facts = plugin_facts(tool_args)
    values = facts.get(key) if facts else None
    if not isinstance(values, list):
        return []
    found = [v.strip() for v in values if isinstance(v, str) and v.strip()]
    return list(dict.fromkeys(found))[:MAX_OBSERVED]


def shell_commands(action_types: list[str], tool_args: dict[str, Any]) -> list[str]:
    """Commands the call runs: the plugin's observed ones, and a shell call's own."""
    found = list(_observed(tool_args, "commands"))
    if "ShellCommandAction" in _local_type_names(action_types):
        explicit = _first_str_value(tool_args, _COMMAND_KEYS)
        if explicit:
            found.insert(0, explicit)
    return list(dict.fromkeys(found))[:MAX_OBSERVED]


def observed_types(
    tool_args: dict[str, Any],
    action_types: list[str] | None = None,
    spec: ExtractorSpec | None = None,
) -> list[str]:
    """Action types the observed facts establish, whatever the classifier said.

    A call that addresses files or runs commands is a file or shell action, so the file
    and shell rules apply to it even if the classifier labelled it otherwise; and the
    spec's type hints name what a command plainly is (``git push`` is a git action).
    """
    types = []
    if _observed(tool_args, "paths"):
        types.append("aegis:FileAccessAction")
    commands = shell_commands(action_types or [], tool_args)
    if commands:
        types.append("aegis:ShellCommandAction")
    types.extend(implied_types(spec or builtin_spec(), commands))
    return list(dict.fromkeys(types))


def candidate_paths(action_types: list[str], tool_args: dict[str, Any]) -> list[str]:
    """Every path a file action addresses."""
    return infer_code_facts(action_types, tool_args).values.get("targetPath", [])


def _local_type_names(action_types: list[str]) -> set[str]:
    names: set[str] = set()
    for t in action_types:
        if ":" in t:
            names.add(t.split(":", 1)[-1])
        if "#" in t:
            names.add(t.rsplit("#", 1)[-1])
    return names


def _first_str_value(args: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = args.get(k)
        if v is None:
            continue
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, (list, tuple)) and v:
            first = v[0]
            if isinstance(first, str) and first.strip():
                return first.strip()
    return None


def infer_code_fields(action_types: list[str], tool_args: dict[str, Any]) -> dict[str, str]:
    """Return ``targetPath``, ``commandString``, ``targetBranch`` ... values, as strings.

    Keys match ``rdflib`` predicate names on ``AEGIS`` (e.g. ``targetPath``). Only the
    first value of each field; :func:`infer_code_facts` has them all.
    """
    return {k: v[0] for k, v in infer_code_facts(action_types, tool_args).values.items()}


def infer_code_facts(
    action_types: list[str], tool_args: dict[str, Any], spec: ExtractorSpec | None = None
) -> CodeFacts:
    """Every value of each code field the call carries, and the fields left unknown."""
    types = _local_type_names(action_types)
    commands = shell_commands(action_types, tool_args)
    resolved = resolve(spec or builtin_spec(), types, tool_args, commands)
    facts = CodeFacts(values=dict(resolved.values), unknown=set(resolved.unknown))

    if "ShellCommandAction" in types:
        c = _first_str_value(tool_args, _COMMAND_KEYS)
        observed = _observed(tool_args, "commands")
        if observed and (c is None or c not in observed):
            # Commands run inside a wrapper call: check them all, one per line.
            c = "\n".join([*([c] if c else []), *observed])[:MAX_COMMAND_CHARS]
        if c:
            facts.values["commandString"] = [c]
        else:
            facts.unknown.add("commandString")
    return facts


def apply_code_field_triples(
    node: Any,
    graph: Any,
    action_types: list[str],
    tool_args: dict[str, Any],
    spec: ExtractorSpec | None = None,
) -> None:
    """Add the fields read from the call (path, command, branch, counts) to a graph."""
    from rdflib import Literal
    from rdflib.namespace import XSD

    for key, values in infer_code_facts(action_types, tool_args, spec).values.items():
        kind = KINDS.get(key, "text")
        if kind == "text":
            literal = Literal(values[0], datatype=XSD.string)
        elif kind == "count" or float(values[0]).is_integer():
            literal = Literal(int(float(values[0])), datatype=XSD.integer)
        else:
            literal = Literal(values[0], datatype=XSD.decimal)
        graph.add((node, getattr(AEGIS, key), literal))


def is_protected_main_branch(branch: str) -> bool:
    """Return True if ``branch`` is main or master (case-insensitive)."""
    return bool(re.match(r"^(main|master)$", branch.strip(), re.IGNORECASE))
