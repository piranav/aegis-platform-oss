"""Unit tests for code-field inference (used by validator + audit)."""

from __future__ import annotations

import pytest

from aegis.tool_code_inference import (
    infer_code_facts,
    infer_code_fields,
    is_protected_main_branch,
    observed_types,
)


def test_infer_file_path() -> None:
    d = infer_code_fields(["aegis:FileAccessAction"], {"path": "/tmp/x"})
    assert d.get("targetPath") == "/tmp/x"


def test_infer_shell_command() -> None:
    d = infer_code_fields(["aegis:ShellCommandAction"], {"command": "ls"})
    assert d.get("commandString") == "ls"


def test_infer_git_branch_nested() -> None:
    d = infer_code_fields(
        ["aegis:GitCommitAction"],
        {"repo": {"branch": "develop"}},
    )
    assert d.get("targetBranch") == "develop"


def test_is_protected_main_branch() -> None:
    assert is_protected_main_branch("main") is True
    assert is_protected_main_branch("MASTER") is True
    assert is_protected_main_branch("feature/x") is False


GIT_SHELL = ["aegis:GitCommitAction", "aegis:ShellCommandAction"]


def _bash(command: str, branch: str | None = None) -> dict:
    args: dict = {"command": command}
    if branch:
        args["_aegis"] = {"commands": [command], "paths": [], "branch": branch}
    return args


@pytest.mark.parametrize(
    ("command", "checked_out", "branches"),
    [
        ("git push origin main", None, ["main"]),
        ("git push origin HEAD:refs/heads/main", "feat", ["main"]),
        ("git push origin feat main", None, ["feat", "main"]),
        ("git commit -am fix && git push", "main", ["main"]),
        ("cd repo && git -C . merge feature", "main", ["main"]),
        ("git checkout -b feat && git commit -m x && git push -u origin feat", "main", ["feat"]),
    ],
)
def test_branch_from_shell_commands(command, checked_out, branches) -> None:
    facts = infer_code_facts(GIT_SHELL, _bash(command, checked_out))
    assert facts.values["targetBranch"] == branches
    assert "targetBranch" not in facts.unknown


@pytest.mark.parametrize(
    ("types", "args"),
    [
        (GIT_SHELL, _bash("git commit -am fix && git push")),  # no checked-out branch known
        (GIT_SHELL, _bash("git push --all origin")),
        (["aegis:GitCommitAction"], {"message": "fix"}),  # a git tool naming no branch
    ],
)
def test_branch_unknown_is_reported(types, args) -> None:
    assert "targetBranch" in infer_code_facts(types, args).unknown


def test_read_only_git_has_no_branch_to_check() -> None:
    facts = infer_code_facts(GIT_SHELL, _bash("git status && git log -3"))
    assert "targetBranch" not in facts.values
    assert not facts.unknown


def test_file_tool_with_unrecognized_path_argument_is_unknown() -> None:
    assert "targetPath" in infer_code_facts(["aegis:FileAccessAction"], {"p": "x"}).unknown
    assert infer_code_facts(["aegis:FileAccessAction"], {"notebook_path": "a.ipynb"}).values == {
        "targetPath": ["a.ipynb"]
    }


def test_shell_commands_establish_git_package_and_network_types() -> None:
    shell = ["aegis:ShellCommandAction"]
    assert "aegis:GitCommitAction" in observed_types(_bash("git push origin main"), shell)
    assert "aegis:GitCommitAction" not in observed_types(_bash("git status"), shell)
    assert "aegis:PackageInstallAction" in observed_types(_bash("pip install -U requests"), shell)
    assert "aegis:NetworkRequestAction" in observed_types(_bash("curl -s https://x.dev"), shell)
    # A non-shell tool's "command" argument is not read as a shell command.
    assert observed_types({"command": "git push origin main"}, []) == []
