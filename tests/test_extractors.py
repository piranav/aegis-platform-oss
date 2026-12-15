"""Field extractors as data: the built-in spec, rule additions, and authoring checks."""

from __future__ import annotations

import json

import pytest

from aegis import extractor_author
from aegis.compiler import compile_dsl
from aegis.extractors import ExtractorSpec, builtin_spec, run_tests, spec_for
from aegis.tool_code_inference import infer_code_facts
from aegis.types import DecisionVerdict
from aegis.validator import SHACLValidator
from tests.conftest import classified_factory

GIT = ["aegis:GitCommitAction", "aegis:ShellCommandAction"]
GH_MERGE = "gh pr merge 12 --base main --squash"
# What a model might write for a rule on merges through the GitHub CLI.
GH_ADDITIONS = {
    "types": [{"program": "gh", "subcommands": ["pr"], "type": "GitCommitAction"}],
    "fields": {
        "target_branch": {
            "sources": [
                {"program": "gh", "subcommands": ["pr"], "flag_values": ["--base", "-B"]},
            ]
        }
    },
    "tests": [
        {
            "description": "merge a PR into main",
            "action_types": ["GitCommitAction", "ShellCommandAction"],
            "tool_args": {"command": GH_MERGE},
            "field": "target_branch",
            "expect": ["main"],
        },
        {
            "description": "base given with =",
            "action_types": ["GitCommitAction", "ShellCommandAction"],
            "tool_args": {"command": "gh pr merge 3 --base=release"},
            "field": "target_branch",
            "expect": ["release"],
        },
        {
            "description": "push still read by the built-in spec",
            "action_types": ["GitCommitAction", "ShellCommandAction"],
            "tool_args": {"command": "git push origin main"},
            "field": "target_branch",
            "expect": ["main"],
        },
    ],
}
NO_MAIN = '''policy "block-direct-commits-to-main"
  when GitCommitAction
  where target_branch = "main"
  then deny
  reason "Agents may not commit or push directly to main."'''


def test_builtin_spec_passes_its_own_tests() -> None:
    assert run_tests(builtin_spec()) == []


def test_a_program_no_spec_describes_is_unknown_until_a_rule_adds_it() -> None:
    args = {"command": GH_MERGE}
    assert "targetBranch" in infer_code_facts(GIT, args).unknown
    facts = infer_code_facts(GIT, args, spec_for([GH_ADDITIONS]))
    assert facts.values["targetBranch"] == ["main"]
    assert not facts.unknown


def test_additions_append_and_never_replace() -> None:
    merged = spec_for([GH_ADDITIONS])
    assert len(merged.fields["target_branch"].sources) == (
        len(builtin_spec().fields["target_branch"].sources) + 1
    )
    assert run_tests(merged) == []


def test_check_rejects_additions_that_break_existing_tests() -> None:
    # Declaring an unknown git subcommand harmless contradicts a built-in test.
    breaking = {
        "fields": {
            "target_branch": {
                "sources": [{"program": "git", "subcommands": ["frobnicate"], "none": True}]
            }
        },
        "tests": GH_ADDITIONS["tests"],
    }
    additions, failures = extractor_author.check_additions(
        json.dumps(breaking), builtin_spec(), ["target_branch"]
    )
    assert additions is None
    assert any("nobody described" in f for f in failures)


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        ("no json here", "not a valid spec"),
        ('{"fields": {"secret_sauce": {}}}', "isn't one Aegis reads"),
        ('{"tests": []}', "at least 3 tests"),
        ('{"fields": {"target_branch": {"sources": [{"regex": "main"}]}}}', "not a valid spec"),
    ],
)
def test_check_rejects_malformed_replies(reply: str, problem: str) -> None:
    additions, failures = extractor_author.check_additions(
        reply, builtin_spec(), ["target_branch"]
    )
    assert additions is None
    assert any(problem in f for f in failures)


async def test_authoring_retries_with_failures_then_keeps_passing_additions(monkeypatch) -> None:
    prompts: list[str] = []
    replies = iter(['{"tests": []}', "```json\n" + json.dumps(GH_ADDITIONS) + "\n```"])

    async def fake_complete(prompt: str) -> str:
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr(extractor_author, "_complete", fake_complete)
    monkeypatch.setitem(extractor_author._keys, "anthropic", "test-key")
    authored = await extractor_author.author_extractors(
        dsl_source=NO_MAIN, examples=[], existing=builtin_spec(), fields=["target_branch"]
    )
    assert authored.status == "ok"
    assert ExtractorSpec.model_validate(authored.additions).fields["target_branch"]
    assert "at least 3 tests" in prompts[1]
    assert '"current_spec"' in prompts[0] and "refs/heads/" in prompts[0]


async def test_authoring_without_a_model_publishes_without_additions(monkeypatch) -> None:
    monkeypatch.setattr(extractor_author, "_keys", {"openai": None, "anthropic": None})
    authored = await extractor_author.author_extractors(
        dsl_source=NO_MAIN, examples=[], existing=builtin_spec(), fields=["target_branch"]
    )
    assert (authored.additions, authored.status) == (None, "no_model")


def test_rule_fields_reads_where_clauses() -> None:
    assert extractor_author.rule_fields(NO_MAIN) == ["target_branch"]
    assert (
        extractor_author.rule_fields(
            'policy "x"\n  when ShellCommandAction\n  where command matches "rm"\n  then deny'
        )
        == []
    )


def _gh_merge_call():
    return classified_factory(
        tool_name="Bash",
        action_types=["aegis:ShellCommandAction"],
        risk_level="aegis:MediumRisk",
        tool_args={"command": GH_MERGE},
        user_id="dev-1",
    )


async def test_rules_stored_extractors_apply_at_runtime(validator: SHACLValidator) -> None:
    from aegis.engine import _with_observed_types

    validator.replace_runtime_shapes(compile_dsl(NO_MAIN))
    validator.constraint_manifest = [
        {"rule_id": "r1", "version": 1, "normalized": {"extractors": GH_ADDITIONS}}
    ]
    classified = _with_observed_types(_gh_merge_call(), validator.extractor_spec())
    assert "aegis:GitCommitAction" in classified.action_types
    decision = await validator.validate_action(classified)
    assert decision.decision == DecisionVerdict.DENY


async def test_invalid_stored_extractors_fall_back_to_builtin(validator: SHACLValidator) -> None:
    validator.constraint_manifest = [
        {"rule_id": "r1", "version": 1, "normalized": {"extractors": {"fields": 3}}}
    ]
    assert validator.extractor_spec() == builtin_spec()
