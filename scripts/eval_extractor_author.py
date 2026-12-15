"""Check the extractor author against a real model.

For each rule, the model writes spec additions at "publish". Its own tests must pass (the
author enforces that). Then the merged spec is run on held-out calls the model never saw,
which is what tells us whether it generalised rather than fitting its own tests.

    OPENAI_API_KEY=... python scripts/eval_extractor_author.py
    ANTHROPIC_API_KEY=... python scripts/eval_extractor_author.py

Uses OpenAI when its key is set, else Anthropic; ``--provider`` picks one.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

from aegis import extractor_author
from aegis.extractors import ExtractorSpec, ExtractorTest, builtin_spec, run_tests

GIT = ["GitCommitAction", "ShellCommandAction"]
FILES = ["FileAccessAction", "ShellCommandAction"]


def case(description, command, field, expect, types=GIT, **facts):
    args = {"command": command}
    if facts:
        args["_aegis"] = facts
    return ExtractorTest(
        description=description, action_types=types, tool_args=args, field=field, expect=expect
    )


RULES = [
    {
        "name": "direct commits to main",
        "dsl": 'policy "no-main"\n  when GitCommitAction\n  where target_branch = "main"\n'
        '  then deny\n  reason "Open a pull request instead."',
        "examples": [
            {"scenario": "An agent runs git commit and push on main.", "outcome": "blocked"},
            {"scenario": "An agent pushes a feature branch.", "outcome": "allowed"},
        ],
        "held_out": [
            case("push main", "git push origin main", "target_branch", ["main"]),
            case(
                "push HEAD:main",
                "git push origin HEAD:main",
                "target_branch",
                ["main"],
                branch="feat",
            ),
            case("commit on main", "git commit -m x", "target_branch", ["main"], branch="main"),
            case("push feature", "git push -u origin feature/x", "target_branch", ["feature/x"]),
            case("status", "git status", "target_branch", []),
            case("commit, branch unknown", "git commit -m x", "target_branch", None),
        ],
    },
    {
        "name": "pull request merges into main",
        "dsl": 'policy "no-pr-merge-to-main"\n  when GitCommitAction\n'
        '  where target_branch = "main"\n  then escalate\n'
        '  reason "A person merges into main."',
        "examples": [
            {
                "scenario": "An agent merges a pull request into main with the GitHub CLI "
                "(gh pr merge 12 --base main).",
                "outcome": "needs_review",
            },
            {
                "scenario": "An agent merges a pull request into a release branch.",
                "outcome": "allowed",
            },
        ],
        "held_out": [
            case(
                "gh merge --base", "gh pr merge 5 --base main --squash", "target_branch", ["main"]
            ),
            case("gh merge -B", "gh pr merge 5 -B release/2", "target_branch", ["release/2"]),
            case("gh merge, base unknown", "gh pr merge 5 --squash", "target_branch", None),
        ],
    },
    {
        "name": "deleting migrations",
        "dsl": 'policy "keep-migrations"\n  when FileAccessAction\n'
        '  where path matches "^migrations/"\n  then deny\n'
        '  reason "Migrations are append-only."',
        "examples": [
            {"scenario": "An agent runs rm -rf migrations/0001_init.sql.", "outcome": "blocked"},
            {"scenario": "An agent deletes a file under src/.", "outcome": "allowed"},
        ],
        "held_out": [
            case("rm one", "rm migrations/0002.sql", "path", ["migrations/0002.sql"], FILES),
            case(
                "rm -f two",
                "rm -f migrations/a.sql migrations/b.sql",
                "path",
                ["migrations/a.sql", "migrations/b.sql"],
                FILES,
            ),
            case("rm src", "rm src/app.py", "path", ["src/app.py"], FILES),
        ],
    },
]


async def evaluate(rule, existing):
    fields = extractor_author.rule_fields(rule["dsl"])
    started = time.perf_counter()
    authored = await extractor_author.author_extractors(
        dsl_source=rule["dsl"], examples=rule["examples"], existing=existing, fields=fields
    )
    seconds = time.perf_counter() - started
    merged = existing.merged(authored.additions) if authored.additions else existing
    held_out = run_tests(merged, rule["held_out"])
    return authored, merged, held_out, seconds


async def learn(existing):
    """A rule published before anyone thought of gh: learn it from a held call."""
    rule = RULES[0]
    held = {"command": "gh pr merge 9 --base main"}
    authored = await extractor_author.learn_from_call(
        dsl_source=rule["dsl"],
        examples=rule["examples"],
        existing=existing,
        fields=["target_branch"],
        tool_name="Bash",
        tool_args=held,
        action_types=GIT,
    )
    merged = existing.merged(authored.additions) if authored.additions else existing
    check = [case("the held call", held["command"], "target_branch", ["main"])]
    return authored, run_tests(merged, check)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["openai", "anthropic"])
    parser.add_argument("--show", action="store_true", help="print the additions")
    opts = parser.parse_args()
    keys = {"openai": os.getenv("OPENAI_API_KEY"), "anthropic": os.getenv("ANTHROPIC_API_KEY")}
    provider = opts.provider or ("openai" if keys["openai"] else "anthropic")
    if not keys[provider]:
        print(f"Set {provider.upper()}_API_KEY", file=sys.stderr)
        return 2
    extractor_author.configure(
        openai_api_key=keys["openai"] if provider == "openai" else None,
        anthropic_api_key=keys["anthropic"] if provider == "anthropic" else None,
    )
    model = (
        extractor_author.OPENAI_MODEL if provider == "openai" else extractor_author.ANTHROPIC_MODEL
    )
    print(f"model: {model}\n")

    ok = True
    existing: ExtractorSpec = builtin_spec()
    for rule in RULES:
        authored, merged, held_out, seconds = await evaluate(rule, existing)
        passed = authored.status == "ok" and not held_out
        ok &= passed
        print(
            f"{'PASS' if passed else 'FAIL'}  {rule['name']}  ({seconds:.1f}s, {authored.status})"
        )
        for line in [*authored.failures, *held_out]:
            print(f"      - {line}")
        if opts.show and authored.additions:
            print(json.dumps(authored.additions, indent=1))
        # Rules accumulate, as in an organization: the next one sees these additions.
        existing = merged

    authored, missed = await learn(builtin_spec())
    passed = authored.status == "ok" and not missed
    ok &= passed
    print(f"{'PASS' if passed else 'FAIL'}  learn from a held gh call  ({authored.status})")
    for line in [*authored.failures, *missed]:
        print(f"      - {line}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
