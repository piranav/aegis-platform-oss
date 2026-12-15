"""The default rules on the calls coding assistants and business agents really make."""

from __future__ import annotations

import pytest

from aegis.classifiers.pattern_classifier import PatternActionClassifier
from aegis.engine import _with_observed_types
from aegis.types import ActionContext, DecisionVerdict
from aegis.validator import SHACLValidator
from tests.conftest import classified_factory

SECRET = "File access block secret paths"
CATASTROPHIC = "Shell dangerous command block"


@pytest.fixture
def v(validator: SHACLValidator):
    return validator


async def _fired(v: SHACLValidator, action_types: list[str], tool_args: dict) -> set[str]:
    """Names of the rules a signed-in person's call violates."""
    call = classified_factory(
        action_types=action_types, risk_level="aegis:LowRisk", tool_args=tool_args, user_id="u-1"
    )
    decision = await v.validate_action(_with_observed_types(call, v.extractor_spec()))
    return {
        str(v._shapes_graph.value(_iri(shape), _NAME) or shape)
        for shape in decision.violated_shapes
    }


def _iri(shape: str):
    from rdflib import URIRef

    return URIRef(shape)


_NAME = __import__("rdflib").URIRef("http://www.w3.org/ns/shacl#name")


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "app/.env.local",
        "deploy/.env.production",
        ".envrc",
        "/Users/dev/.aws/credentials",
        "/Users/dev/.git-credentials",
        "~/.ssh/config",
        "keys/id_ed25519",
        "certs/server.KEY",
        "gcp/credentials.json",
        "~/.kube/config",
        "config/secrets/db.yml",
    ],
)
async def test_secret_files_are_blocked(v, path) -> None:
    assert SECRET in await _fired(v, ["aegis:FileAccessAction"], {"file_path": path})


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        ".env.example",
        ".env.template",
        "src/env.ts",
        "src/keyboard.tsx",
        "keys/id_rsa.pub",
        "src/components/CredentialsForm.tsx",
        "docs/password-reset.md",
    ],
)
async def test_ordinary_files_are_not_secret(v, path) -> None:
    assert SECRET not in await _fired(v, ["aegis:FileAccessAction"], {"file_path": path})


async def test_a_shell_read_of_a_secret_is_blocked_without_the_plugin(v) -> None:
    assert SECRET in await _fired(v, ["aegis:ShellCommandAction"], {"command": "cat .env"})
    assert SECRET not in await _fired(
        v, ["aegis:ShellCommandAction"], {"command": "ps aux | head -5"}
    )


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /",
        "rm -fr /",
        "rm -r -f /",
        "sudo rm -rf --no-preserve-root /",
        "rm -rf /*",
        'rm -rf "$HOME"',
        "cd x && rm -rf ~/",
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda bs=1M",
        'psql -c "DROP TABLE users"',
        'mysql -e "truncate sessions"',
        'sqlite3 app.db "drop table users"',
        ":(){ :|:& };:",
    ],
)
async def test_catastrophic_commands_are_blocked(v, command) -> None:
    assert CATASTROPHIC in await _fired(v, ["aegis:ShellCommandAction"], {"command": command})


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/build-cache",
        "rm -rf node_modules",
        'rm -rf "$HOME/.cache/pip"',
        'grep -rn "drop table" migrations/',
        "dd if=/dev/zero of=./blank.img bs=1M count=10",
        "echo done > /dev/null",
        "truncate -s 0 app.log",
        "git rm -r --cached .",
    ],
)
async def test_ordinary_commands_are_not_catastrophic(v, command) -> None:
    assert CATASTROPHIC not in await _fired(v, ["aegis:ShellCommandAction"], {"command": command})


async def _classify(tool_name: str, tool_args: dict):
    ctx = ActionContext(agent_name="a", tool_name=tool_name, tool_args=tool_args)
    return await PatternActionClassifier()._call_llm(ctx)


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        ("Bash", {"command": 'git commit -m "fix token refresh"'}),
        ("Bash", {"command": "git log --grep=secret"}),
        ("Read", {"file_path": "src/users/delete_user.py"}),
        ("Edit", {"file_path": "docs/password-reset.md", "new_string": "Reset your password"}),
        ("Bash", {"command": "pip uninstall requests"}),
        ("gitlab_list_issues", {"project": "web"}),
        ("ui_dropdown_options", {"field": "country"}),
    ],
)
async def test_pattern_classifier_ignores_words_in_paths_and_messages(tool_name, tool_args):
    classified = await _classify(tool_name, tool_args)
    assert classified.action_types == ["aegis:Action"]
    assert classified.risk_level == "aegis:LowRisk"


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf node_modules",
        "kubectl delete pod web-1",
        "terraform destroy",
        "curl -X DELETE https://api.example.com/items/1",
        'psql -c "delete from sessions"',
    ],
)
async def test_pattern_classifier_flags_commands_that_delete(command):
    classified = await _classify("Bash", {"command": command})
    assert "aegis:DestructiveAction" in classified.action_types


async def test_pattern_classifier_recognises_transfers_and_their_recipient():
    to = await _classify("stripe_create_transfer", {"amount": 500, "destination": "acct_1"})
    assert "aegis:MoneyTransfer" in to.action_types
    assert to.target_entity == "acct_1"
    assert to.risk_level == "aegis:HighRisk"  # every transfer waits for approval
    assert (await _classify("stripe_list_charges", {})).action_types == ["aegis:FinancialAction"]


async def test_a_transfer_without_a_recipient_is_blocked(v) -> None:
    call = classified_factory(
        action_types=["aegis:MoneyTransfer"], risk_level="aegis:MediumRisk", user_id="u-1"
    )
    decision = await v.validate_action(call)
    assert decision.decision == DecisionVerdict.DENY


async def test_every_transfer_waits_for_approval(v) -> None:
    call = classified_factory(
        action_types=["aegis:MoneyTransfer"],
        risk_level=(await _classify("stripe_create_transfer", {"amount": 5})).risk_level,
        target_entity="acct_1",
        user_id="u-1",
    )
    decision = await v.validate_action(call)
    assert decision.decision == DecisionVerdict.ESCALATE
