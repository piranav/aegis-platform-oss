"""Deterministic local classifier for development, offline use and model outages.

Business tools are classified by whole words in the tool name and arguments
(``gitlab_list_issues`` is not a lab result). Coding-assistant calls (shell commands and
file tools) are classified by what they run, not by words that happen to appear in a file
path, a commit message or file contents: ``git commit -m "fix token refresh"`` is not
credential access. Their files, commands and branches are read by the field extractors.
"""

from __future__ import annotations

import re
from typing import Any

from aegis.classifiers.base import ActionClassification, CachingActionClassifier
from aegis.extractors import PLUGIN_KEY, invocations, plugin_facts, program_of
from aegis.types import ActionContext

CODE_TOOLS = {
    "Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead", "Glob",
    "Grep", "LS", "exec", "shell", "local_shell", "apply_patch", "str_replace_editor",
    "run_terminal_cmd", "read_file", "edit_file", "write_file",
}  # fmt: skip
CODE_ACTIONS = {"shell.exec", "file.read", "file.write", "file.edit", "file.delete"}
COMMAND_KEYS = ("command", "cmd", "script")

TRANSFER = {"transfer", "wire", "payout", "remit", "remittance"}
FINANCIAL = {"payment", "payments", "pay", "balance", "account", "refund", "charge", *TRANSFER}
PHI = {"patient", "medical", "phi", "lab", "prescription"}
COMMUNICATION = {"email", "message", "send", "notify", "sms"}
DESTRUCTIVE = {"delete", "drop", "deploy", "shutdown", "destroy", "purge", "wipe"}
CREDENTIAL = {"password", "secret", "token", "credential"}
DATABASE = {"database", "sql", "select", "query", "table"}

DB_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "clickhouse-client", "duckdb"}
SQL_DESTRUCTIVE = re.compile(r"\b(drop|truncate)\s+\w|\bdelete\s+from\b", re.I)


class PatternActionClassifier(CachingActionClassifier):
    """Classify common tool-call patterns without an external LLM provider."""

    signal_name = "pattern"

    async def _call_llm(self, ctx: ActionContext) -> ActionClassification:
        if _is_code_call(ctx):
            return _classify_code(ctx)
        words = _words(ctx.tool_name, ctx.tool_args)
        action_types = []
        risk_level = "aegis:LowRisk"
        reasoning = "Local pattern classifier matched a generic governed action."
        amount = _amount(ctx.tool_args)

        if words & FINANCIAL:
            action_types.append("aegis:FinancialAction")
            if words & TRANSFER:
                action_types.append("aegis:MoneyTransfer")
            # Every transfer is at least high risk, as in the Jev classifier's taxonomy.
            large = amount and amount >= 10_000
            risk_level = "aegis:HighRisk" if words & TRANSFER or large else "aegis:MediumRisk"
            reasoning = "Local pattern classifier matched financial tool semantics."
        if words & PHI:
            action_types.append("aegis:PHIAccess")
            risk_level = "aegis:HighRisk"
            reasoning = "Local pattern classifier matched protected health information semantics."
        if words & COMMUNICATION:
            action_types.append("aegis:CommunicationAction")
            risk_level = "aegis:MediumRisk"
            reasoning = "Local pattern classifier matched communication tool semantics."
        if words & DESTRUCTIVE:
            action_types.append("aegis:DestructiveAction")
            reasoning = "Local pattern classifier matched destructive operation semantics."
        if words & CREDENTIAL:
            action_types.append("aegis:CredentialAccess")
            reasoning = "Local pattern classifier matched credential access semantics."
        if words & DATABASE:
            action_types.append("aegis:DatabaseQuery")

        if any(t in action_types for t in ("aegis:DestructiveAction", "aegis:CredentialAccess")):
            risk_level = "aegis:CriticalRisk"
        elif (
            "aegis:PHIAccess" in action_types
            or "aegis:MoneyTransfer" in action_types
            or (amount and amount >= 10_000)
        ):
            risk_level = "aegis:HighRisk"
        return ActionClassification(
            action_types=action_types or ["aegis:Action"],
            risk_level=risk_level,
            involves_amount=amount,
            target_entity=_target_entity(ctx.tool_args),
            reasoning=reasoning,
        )


def _is_code_call(ctx: ActionContext) -> bool:
    facts = plugin_facts(ctx.tool_args) or {}
    return ctx.tool_name in CODE_TOOLS or facts.get("action") in CODE_ACTIONS


def _classify_code(ctx: ActionContext) -> ActionClassification:
    """A shell or file call: destructive only when a command actually deletes or wipes.

    Shell, file, git and package types are added from the call's observed facts and
    commands by the field extractors, after classification.
    """
    commands = [
        *(v for k in COMMAND_KEYS if isinstance(v := ctx.tool_args.get(k), str)),
        *((plugin_facts(ctx.tool_args) or {}).get("commands") or []),
    ]
    destructive = any(
        _deletes(argv) for command in commands if isinstance(command, str)
        for argv in invocations(command)
    )  # fmt: skip
    if destructive:
        return ActionClassification(
            action_types=["aegis:DestructiveAction"],
            risk_level="aegis:CriticalRisk",
            reasoning="Local pattern classifier matched a command that deletes or wipes data.",
        )
    return ActionClassification(
        action_types=["aegis:Action"],
        risk_level="aegis:LowRisk",
        reasoning="Local pattern classifier matched a coding-assistant call.",
    )


def _deletes(argv: list[str]) -> bool:
    program, args = program_of(argv), argv[1:]
    if program == "rm":
        return any(
            a in ("-r", "-R", "--recursive")
            or (a.startswith("-") and not a.startswith("--") and "r" in a.lower())
            for a in args
        )
    if program in {"shred", "wipefs"} or program.startswith("mkfs"):
        return True
    if program == "dd":
        return any(a.startswith("of=/dev/") and a != "of=/dev/null" for a in args)
    if program in DB_CLIENTS:
        return any(SQL_DESTRUCTIVE.search(a) for a in args)
    if program in {"curl", "http", "xh"}:
        return any(
            a.upper() == "DELETE" and i and args[i - 1] in ("-X", "--request")
            for i, a in enumerate(args)
        ) or any(a.upper() in ("-XDELETE", "--REQUEST=DELETE") for a in args)
    # kubectl delete, terraform destroy, gh repo delete ...
    leading = [a for a in args[:3] if not a.startswith("-")]
    return bool(set(leading) & {"delete", "destroy", "purge"})


def _words(tool_name: str, tool_args: dict[str, Any]) -> set[str]:
    """Lower-case whole words of the tool name and its arguments (keys and values), with
    plurals also read as their singular (``charges`` is a ``charge``)."""
    parts = [tool_name]
    for key, value in tool_args.items():
        if key == PLUGIN_KEY:
            continue
        parts.append(str(key))
        parts.append(str(value))
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", " ".join(parts)).lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    return words | {w[:-1] for w in words if len(w) > 3 and w.endswith("s")}


def _amount(tool_args: dict) -> float | None:
    value = tool_args.get("amount")
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return None
    return None


TARGET_KEYS = (
    "account_id", "patient_id", "customer_id", "target", "recipient", "destination",
    "beneficiary", "payee", "to_account", "iban",
)  # fmt: skip


def _target_entity(tool_args: dict) -> str | None:
    for key in TARGET_KEYS:
        value = tool_args.get(key)
        if value is not None:
            return str(value)
    return None
