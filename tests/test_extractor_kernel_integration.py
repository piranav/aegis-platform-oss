"""Publishing a rule writes its field extractors; held calls extend them after review."""

import json
import os

import pytest

from aegis import extractor_author
from tests.test_extractors import GH_ADDITIONS, GH_MERGE
from tests.test_kernel_integration import platform as kernel_platform

platform = kernel_platform

pytestmark = pytest.mark.skipif(
    not os.getenv("KERNEL_TEST_DATABASE_URL"), reason="Requires isolated migrated PostgreSQL"
)
RULE = 'policy "no-main"\n  when GitCommitAction\n  where target_branch = "main"\n  then deny'


@pytest.fixture
def model(monkeypatch):
    replies: list[str] = []

    async def fake_complete(prompt: str) -> str:
        return replies.pop(0)

    monkeypatch.setattr(extractor_author, "_complete", fake_complete)
    monkeypatch.setitem(extractor_author._keys, "anthropic", "test-key")
    return replies


def test_publish_stores_checked_extractors_with_the_rule(platform, model):
    client, admin, _, _, _, _ = platform
    model.append(json.dumps(GH_ADDITIONS))
    response = client.post(
        "/v1/rules", headers=admin, json={"name": "no-main", "dsl_source": RULE}
    )
    assert response.status_code == 201, response.text
    stored = client.get(f"/v1/rules/{response.json()['id']}/extractors", headers=admin).json()
    assert stored["status"]["status"] == "ok"
    assert stored["extractors"]["fields"]["target_branch"]["sources"][0]["program"] == "gh"


def test_a_held_call_becomes_a_reviewed_addition(platform, model):
    client, admin, _, _, _, _ = platform
    model.append('{"tests": []}')
    model.append('{"tests": []}')  # nothing passes: published without additions
    rule = client.post(
        "/v1/rules", headers=admin, json={"name": "no-main", "dsl_source": RULE}
    ).json()
    assert (
        client.get(f"/v1/rules/{rule['id']}/extractors", headers=admin).json()["status"]["status"]
        == "failed"
    )

    held = {"command": GH_MERGE}
    learned = {**GH_ADDITIONS, "tests": [*GH_ADDITIONS["tests"]]}
    learned["tests"][0] = {**learned["tests"][0], "tool_args": held}
    model.append(json.dumps(learned))
    proposal = client.post(
        f"/v1/rules/{rule['id']}/extractors/proposals",
        headers=admin,
        json={"tool_name": "Bash", "tool_args": held, "action_types": ["ShellCommandAction"]},
    ).json()
    assert proposal["status"] == "ok"

    stored = client.post(
        f"/v1/rules/{rule['id']}/extractors",
        headers=admin,
        json={"additions": proposal["additions"]},
    )
    assert stored.status_code == 200, stored.text
    broken = {"fields": {"target_branch": {"sources": [{"program": "git", "none": True}]}}}
    rejected = client.post(
        f"/v1/rules/{rule['id']}/extractors", headers=admin, json={"additions": broken}
    )
    assert rejected.status_code == 422


LIMIT = (
    'policy "two emails"\n  when CommunicationAction\n'
    "  limit 2 per 1 hour by organization\n  then deny"
)


def test_limit_counts_are_kept_in_postgres_across_restarts(platform):
    from fastapi.testclient import TestClient

    from aegis.api.app import create_app
    from aegis.api.settings import ApiSettings
    from tests import test_kernel_integration as kernel

    client, admin, _, root, _, _ = platform
    rule = client.post(
        "/v1/rules", headers=admin, json={"name": "two emails", "dsl_source": LIMIT}
    )
    assert rule.status_code == 201, rule.text
    agent = client.post("/v1/agents", headers=admin, json={"name": "mailer", "unit_id": root})
    key = {"x-api-key": agent.json()["key"]["api_key"]}
    email = {
        "agent_name": "mailer",
        "tool_name": "gmail_send",
        "tool_args": {"to": "a@example.com", "body": "hi"},
        "user_id": "ann@example.com",
    }

    def decide(c):
        response = c.post("/v1/evaluate", headers=key, json=email)
        assert response.status_code == 200, response.text
        return response.json()["decision"]

    assert [decide(client), decide(client)] == ["allow", "allow"]
    restarted = create_app(
        settings=ApiSettings(
            database_url=kernel.URL,
            jwt_secret=kernel.SECRET,
            classifier_provider="pattern",
            enable_rate_limit=False,
        )
    )
    with TestClient(restarted) as fresh:
        assert decide(fresh) == "deny"
