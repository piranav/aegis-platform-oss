"""Registry activation, scoped packs and immutable snapshot acceptance tests."""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_kernel_integration import platform as kernel_platform

platform = kernel_platform

pytestmark = pytest.mark.skipif(
    not os.getenv("KERNEL_TEST_DATABASE_URL"), reason="Requires isolated migrated PostgreSQL"
)


def publish(client, admin, name, source, enabled=True):
    response = client.post(
        "/v1/constraints",
        headers=admin,
        json={"name": name, "dsl_source": source, "enabled": enabled},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_overlap_allowed_but_equivalence_blocks_publication_and_activation(platform):
    client, admin, _, _, _, _ = platform
    source = 'constraint "XYZ"\n when FinancialAction\n where amount > 1000\n then deny'
    original = publish(client, admin, "XYZ", source)
    response = client.post(
        "/v1/rules",
        headers=admin,
        json={"name": "XYZ-star-1", "dsl_source": source.replace("deny", "escalate")},
    )
    # Deny takes precedence over escalation when both apply.
    assert response.status_code == 201, response.text
    assert response.json()["id"] != original["id"]
    response = client.post(
        "/v1/constraints", headers=admin, json={"name": "renamed-copy", "dsl_source": source}
    )
    assert response.status_code == 409
    assert response.json()["diagnostics"][0]["code"] == "equivalent_constraint"
    draft = publish(client, admin, "draft", source.replace("deny", "escalate"), False)
    response = client.patch(
        f"/v1/constraints/{draft['id']}/activation", headers=admin, json={"enabled": True}
    )
    assert response.status_code == 409
    assert response.json()["diagnostics"][0]["code"] == "equivalent_constraint"
    versions = client.get(f"/v1/constraints/{original['id']}/versions", headers=admin).json()
    assert len(versions) == 1


@pytest.mark.parametrize("platform", ["unremediated"], indirect=True)
def test_shipped_baseline_passes_preflight_and_activates(platform):
    client, admin, _, _, _, _ = platform
    url = "/v1/constraint-registry"
    report = client.get(f"{url}/preflight", headers=admin).json()
    assert report["ok"] and not report["diagnostics"]
    assert report["constraint_count"] > 0
    assert client.post(f"{url}/activate", headers=admin).status_code == 200
    assert client.get(f"{url}/preflight", headers=admin).json()["registry_enforced"]


def test_pack_selection_refresh_and_original_snapshot(platform, monkeypatch):
    from aegis.types import ResultClassification

    class PublicOutputClassifier:
        async def classify_result(self, context):
            return ResultClassification(
                contains_pii=False,
                contains_phi=False,
                contains_credentials=False,
                data_categories=[],
                risk_assessment="Public fixture output",
            )

    monkeypatch.setattr(
        "aegis.engine.create_output_classifier", lambda *a, **k: PublicOutputClassifier()
    )
    client, admin, _, root, _, _ = platform
    assert client.post("/v1/constraint-registry/activate", headers=admin).status_code == 200
    database = publish(
        client,
        admin,
        "Database session",
        'constraint "db"\n when DatabaseQuery\n require user_context',
    )
    financial = publish(
        client,
        admin,
        "Financial ceiling",
        'constraint "finance"\n when FinancialAction\n where amount > 1000\n then deny',
    )
    response = client.post(
        "/v1/constraint-packs",
        headers=admin,
        json={"name": "Agent checks", "constraint_ids": [database["id"], financial["id"]]},
    )
    assert response.status_code == 201, response.text
    pack = response.json()
    assigned = client.post(
        "/v1/constraint-pack-assignments",
        headers=admin,
        json={"pack_id": pack["id"], "unit_id": root},
    )
    assert assigned.status_code == 201, assigned.text
    response = client.post(
        "/v1/agents", headers=admin, json={"name": "database agent", "unit_id": root}
    )
    assert response.status_code == 201, response.text
    agent = response.json()
    key = {"x-api-key": agent["key"]["api_key"]}
    request = {"agent_name": "spoofed", "tool_name": "database_query", "tool_args": {}}
    evaluated = client.post("/v1/evaluate", headers=key, json=request)
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()["decision"] == "deny"
    event = client.get("/v1/audit/events", headers=admin).json()["events"][0]
    selection = event["full_payload"]["kernel"]["constraint_selection"]
    assert selection["eligible_count"] == 2 and selection["selected_count"] == 1
    assert selection["selected"][0]["id"] == database["id"]
    request["user_id"] = client.get("/v1/auth/me", headers=admin).json()["id"]
    evaluated = client.post("/v1/evaluate", headers=key, json=request)
    assert evaluated.json()["decision"] == "allow"
    response = client.post(
        f"/v1/constraint-packs/{pack['id']}/versions",
        headers=admin,
        json={"name": "Agent checks", "constraint_ids": [financial["id"]]},
    )
    assert response.status_code == 201, response.text
    assert client.post("/v1/evaluate", headers=key, json=request).json()["decision"] == "allow"
    result = client.post(
        "/v1/evaluate_result",
        headers=key,
        json={"audit_id": evaluated.json()["audit_id"], "result": "public data"},
    )
    assert result.status_code == 200, result.text
    events = client.get("/v1/audit/events", headers=admin).json()["events"]
    assert any(
        database["id"]
        in {item["id"] for item in e["full_payload"]["kernel"]["constraint_selection"]["selected"]}
        for e in events
        if e["full_payload"].get("evaluation_phase") == "output"
    )


def test_concurrent_equivalent_publications_cannot_both_commit(platform):
    client, admin, _, _, _, _ = platform

    def create(name):
        return client.post(
            "/v1/constraints",
            headers=admin,
            json={
                "name": name,
                "dsl_source": (
                    f'constraint "{name}"\n when FinancialAction\n where amount > 1000\n then deny'
                ),
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(create, ["first", "second"]))
    assert sorted(response.status_code for response in responses) == [201, 409]


@pytest.mark.parametrize("platform", ["unremediated"], indirect=True)
def test_legacy_output_baseline_survives_registry_cutover(platform, monkeypatch):
    from aegis.types import ResultClassification

    class SecretOutputClassifier:
        async def classify_result(self, context):
            return ResultClassification(
                contains_pii=False,
                contains_phi=False,
                contains_credentials=True,
                data_categories=["credentials"],
                risk_assessment="Secret",
            )

    monkeypatch.setattr(
        "aegis.engine.create_output_classifier", lambda *a, **k: SecretOutputClassifier()
    )
    client, admin, _, root, _, _ = platform
    agent = client.post(
        "/v1/agents", headers=admin, json={"name": "cutover agent", "unit_id": root}
    ).json()
    key = {"x-api-key": agent["key"]["api_key"]}
    input_response = client.post(
        "/v1/evaluate",
        headers=key,
        json={"agent_name": "ignored", "tool_name": "lookup", "tool_args": {}},
    )
    assert input_response.json()["decision"] == "allow"
    for constraint in client.get("/v1/constraints", headers=admin).json():
        assert (
            client.patch(
                f"/v1/constraints/{constraint['id']}/activation",
                headers=admin,
                json={"enabled": False},
            ).status_code
            == 200
        )
    assert client.post("/v1/constraint-registry/activate", headers=admin).status_code == 200
    result = client.post(
        "/v1/evaluate_result",
        headers=key,
        json={"audit_id": input_response.json()["audit_id"], "result": "secret data"},
    )
    assert result.status_code == 200, result.text
    assert result.json()["decision"] == "deny"
