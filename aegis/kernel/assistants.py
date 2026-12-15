"""Coding assistants that subscriptions can govern.

Each assistant is described once here: its label and
how a person installs and connects the Aegis plugin in it. Adding an assistant means
adding an entry (plus its adapter in the plugin); the API, dashboard, and emails read
from this registry.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    where: str  # "terminal" or "assistant"
    text: str
    note: str = ""


@dataclass(frozen=True)
class Assistant:
    key: str
    label: str
    _steps: Callable[[str, str, str], list[Step]]

    def steps(self, code: str, marketplace: str, ref: str = "") -> list[Step]:
        return self._steps(code, marketplace, ref)


def _git_source(marketplace: str, ref: str) -> str:
    """Marketplace location for Claude Code, cloned over HTTPS.

    GitHub ``owner/repo`` shorthand makes Claude Code try SSH first, which fails or prompts
    on machines without a GitHub SSH key, so shorthand is expanded to its HTTPS URL. Local
    paths and full URLs are used as given.
    """
    if re.fullmatch(r"[\w.-]+/[\w.-]+", marketplace):
        marketplace = f"https://github.com/{marketplace}.git"
    return f"{marketplace}#{ref}" if ref else marketplace


# Install commands run in a terminal: the CLI reports success or the exact failure, and
# there is no in-session command parsing to trip over pasted indentation or notes.
def _claude_code(code: str, marketplace: str, ref: str) -> list[Step]:
    return [
        Step("terminal", f"claude plugin marketplace add {_git_source(marketplace, ref)}"),
        Step("terminal", "claude plugin install aegis@aegis"),
        Step("assistant", f"aegis connect {code}", "in a new session"),
    ]


def _codex(code: str, marketplace: str, ref: str) -> list[Step]:
    source = f"{marketplace} --ref {ref}" if ref else marketplace
    return [
        Step(
            "terminal",
            f"codex plugin marketplace add {source}",
            "update Codex first if `codex plugin` is not recognized",
        ),
        Step("terminal", "codex plugin add aegis@aegis"),
        Step("assistant", "/hooks", "then trust the Aegis hooks and start a new session"),
        Step("assistant", f"aegis connect {code}", "in a new session"),
    ]


ASSISTANTS: dict[str, Assistant] = {
    a.key: a
    for a in (
        Assistant("claude-code", "Claude Code", _claude_code),
        Assistant("codex", "Codex", _codex),
    )
}


def label(key: str) -> str:
    assistant = ASSISTANTS.get(key)
    return assistant.label if assistant else key
