"""Fine-grained access at Company / Team / Own scope, through real invitations.

The people mirror how companies describe access: a VP, an IT admin, a senior developer who
owns their team's rules, and a junior developer who only writes rules for their own agents.
Organization-wide rules belong to admins alone.
Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

from dataclasses import replace

import pytest

from tests.test_kernel_integration import (  # noqa: F401
    URL,
    company_grants,
    platform,
    set_access,
    team_grants,
)

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
BLOCK = 'constraint "{name}"\n  when Action\n  where tool_name = "{name}"\n  then deny'


def own(*permissions):
    return [{"permission": p, "scope": "own", "unit_id": None} for p in permissions]


def join(c, admin, email, grants):
    invited = c.post("/v1/invitations", headers=admin, json={"email": email, "grants": grants})
    assert invited.status_code == 201, invited.text
    accepted = c.post(
        "/v1/invitations/accept",
        json={"token": invited.json()["token"], "email": email, "password": "Str0ng-pass!"},
    )
    assert accepted.status_code == 200, accepted.text
    session = accepted.json()
    return {"authorization": f"Bearer {session['token']}"}, session["user"]["id"]


def rule(c, headers, name, scope="company", unit_id=None):
    return c.post(
        "/v1/rules",
        headers=headers,
        json={
            "name": name,
            "dsl_source": BLOCK.format(name=name),
            "scope": scope,
            "unit_id": unit_id,
        },
    )


@pytest.fixture
def company(platform):  # noqa: F811
    c, admin, *_ = platform
    root = next(u["id"] for u in c.get("/v1/org-units", headers=admin).json())
    eng = c.post("/v1/org-units", headers=admin, json={"name": "Engineering", "parent_id": root})
    pay = c.post("/v1/org-units", headers=admin, json={"name": "Payments", "parent_id": root})
    eng, pay = eng.json()["id"], pay.json()["id"]
    vp, _ = join(
        c,
        admin,
        "vp@corp.test",
        company_grants(
            "rules.view",
            "subscriptions.view",
            "subscriptions.manage",
            "subscriptions.rules",
            "sessions.view",
            "inventory.view",
            "agents.view",
        ),
    )
    senior, senior_id = join(
        c,
        admin,
        "senior@corp.test",
        company_grants("rules.view")
        + team_grants(
            eng, ("rules.create", "rules.edit", "rules.delete", "rules.assign", "agents.create")
        ),
    )
    junior, junior_id = join(
        c,
        admin,
        "junior@corp.test",
        company_grants("rules.view")
        + team_grants(eng, ("agents.create",))
        + own("rules.create", "rules.edit", "rules.delete", "rules.assign", "agents.manage"),
    )
    return c, admin, root, eng, pay, vp, senior, senior_id, junior, junior_id


def test_senior_developer_owns_team_rules_but_not_company_rules(company):
    c, admin, root, eng, pay, vp, senior, _, junior, _ = company
    company_rule = rule(c, admin, "Company: no deletes")
    assert company_rule.status_code == 201, company_rule.text
    company_id = company_rule.json()["id"]

    assert rule(c, senior, "Senior: company attempt").status_code == 403
    assert rule(c, vp, "VP: company attempt").status_code == 403
    assert rule(c, senior, "Payments rule", "team", pay).status_code == 403
    team_rule = rule(c, senior, "Eng: no prod writes", "team", eng)
    assert team_rule.status_code == 201, team_rule.text
    team_id = team_rule.json()["id"]

    listed = {r["name"]: r for r in c.get("/v1/rules", headers=senior).json()}
    assert listed["Company: no deletes"]["can_edit"] is False
    assert listed["Company: no deletes"]["can_delete"] is False
    assert listed["Eng: no prod writes"]["can_edit"] is True
    assert listed["Eng: no prod writes"]["scope"] == "team"

    edit = {"name": "Company: no deletes", "dsl_source": BLOCK.format(name="changed")}
    assert c.post(f"/v1/rules/{company_id}/versions", headers=senior, json=edit).status_code == 403
    assert c.delete(f"/v1/rules/{company_id}", headers=senior).status_code == 403
    # Only admins make an organization-wide rule mandatory for a team, or lift it.
    to_team = {"rule_id": company_id, "unit_id": eng}
    assert c.post("/v1/rule-assignments", headers=senior, json=to_team).status_code == 403
    applied = c.post("/v1/rule-assignments", headers=admin, json=to_team)
    assert applied.status_code == 201, applied.text
    lift = f"/v1/rule-assignments/{applied.json()['id']}"
    assert c.delete(lift, headers=senior).status_code == 403
    assert c.delete(lift, headers=admin).status_code == 200
    # Adding one to an agent they manage is fine: it only makes that agent stricter.
    bot = c.post("/v1/agents", headers=senior, json={"name": "eng-bot", "unit_id": eng})
    assert bot.status_code == 201, bot.text
    extra = {"rule_id": company_id, "agent_id": bot.json()["agent"]["id"]}
    assert c.post("/v1/rule-assignments", headers=senior, json=extra).status_code == 201
    # Team rules apply only inside their team.
    assert (
        c.post(
            "/v1/rule-assignments", headers=senior, json={"rule_id": team_id, "unit_id": eng}
        ).status_code
        == 201
    )
    assert (
        c.post(
            "/v1/rule-assignments", headers=admin, json={"rule_id": team_id, "unit_id": pay}
        ).status_code
        == 422
    )
    assert c.delete(f"/v1/rules/{team_id}", headers=senior).status_code == 200
    assert "Eng: no prod writes" not in {
        r["name"] for r in c.get("/v1/rules", headers=admin).json()
    }


def test_junior_developer_reads_shared_rules_and_writes_only_for_own_agents(company):
    c, admin, root, eng, pay, vp, senior, senior_id, junior, junior_id = company
    company_id = rule(c, admin, "Company: no exfiltration").json()["id"]
    team_id = rule(c, senior, "Eng: review deploys", "team", eng).json()["id"]

    visible = {r["name"]: r for r in c.get("/v1/rules", headers=junior).json()}
    assert {"Company: no exfiltration", "Eng: review deploys"} <= set(visible)
    assert not any(r["can_edit"] or r["can_delete"] for r in visible.values())
    for rule_id in (company_id, team_id):
        assert c.delete(f"/v1/rules/{rule_id}", headers=junior).status_code == 403
    assert rule(c, junior, "Junior: team attempt", "team", eng).status_code == 403
    assert rule(c, junior, "Junior: company attempt").status_code == 403

    mine = rule(c, junior, "Junior: my agent only", "own")
    assert mine.status_code == 201, mine.text
    mine_id = mine.json()["id"]
    agent = c.post("/v1/agents", headers=junior, json={"name": "junior-bot", "unit_id": eng})
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["agent"]["id"]
    senior_agent = c.post(
        "/v1/agents", headers=senior, json={"name": "senior-bot", "unit_id": eng}
    )
    assert senior_agent.status_code == 201, senior_agent.text

    applied = c.post(
        "/v1/rule-assignments", headers=junior, json={"rule_id": mine_id, "agent_id": agent_id}
    )
    assert applied.status_code == 201, applied.text
    others = c.post(
        "/v1/rule-assignments",
        headers=junior,
        json={"rule_id": mine_id, "agent_id": senior_agent.json()["agent"]["id"]},
    )
    assert others.status_code == 403
    # Personal rules stay personal: the senior developer can't see or change them.
    assert "Junior: my agent only" not in {
        r["name"] for r in c.get("/v1/rules", headers=senior).json()
    }
    assert c.delete(f"/v1/rules/{mine_id}", headers=senior).status_code == 403
    # Admins can.
    assert "Junior: my agent only" in {r["name"] for r in c.get("/v1/rules", headers=admin).json()}
    assert c.delete(f"/v1/rules/{mine_id}", headers=junior).status_code == 200


def test_vp_manages_subscriptions_and_sees_sessions_but_admins_own_company_rules(company):
    c, admin, root, eng, pay, vp, senior, _, junior, junior_id = company
    rule_id = rule(c, admin, "Coding assistants: no secrets").json()["id"]
    team_body = {"rule_id": rule_id, "unit_id": eng, "applies_to": "subscriptions"}
    person_body = {"rule_id": rule_id, "user_id": junior_id}
    # Making an organization-wide rule mandatory is an admin's call, even for the VP.
    assert c.post("/v1/rule-assignments", headers=vp, json=team_body).status_code == 403
    assert c.post("/v1/rule-assignments", headers=vp, json=person_body).status_code == 403
    to_subscriptions = c.post("/v1/rule-assignments", headers=admin, json=team_body)
    assert to_subscriptions.status_code == 201, to_subscriptions.text
    to_person = c.post("/v1/rule-assignments", headers=admin, json=person_body)
    assert to_person.status_code == 201, to_person.text
    assert c.get("/v1/subscriptions", headers=vp).status_code == 200
    assert c.get("/v1/subscriptions", headers=senior).status_code == 403
    access = c.get("/v1/organization/permissions", headers=vp).json()
    assert access["can_view_subscriptions"] and access["can_read_sessions"]
    assert not access["can_administer"] and not access["can_manage_people"]
    # The senior developer can't lift a company rule from their own team.
    assert (
        c.delete(
            f"/v1/rule-assignments/{to_subscriptions.json()['id']}", headers=senior
        ).status_code
        == 403
    )


def test_people_managers_cannot_grant_beyond_their_own_access(company):
    c, admin, root, eng, pay, vp, senior, senior_id, junior, junior_id = company
    it, it_id = join(
        c,
        admin,
        "it@corp.test",
        company_grants("people.manage", "rules.view", "activity.view"),
    )
    assert c.get("/v1/memberships", headers=it).status_code == 200
    # Within their own access: fine.
    ok = set_access(c, it, junior_id, company_grants("rules.view", "activity.view"))
    assert ok.status_code == 200, ok.text
    # Beyond it, or admin: refused.
    assert set_access(c, it, junior_id, team_grants(eng, ("rules.edit",))).status_code == 403
    assert set_access(c, it, junior_id, company_grants("admin")).status_code == 403
    assert (
        c.post(
            "/v1/invitations",
            headers=it,
            json={"email": "new@corp.test", "grants": company_grants("admin")},
        ).status_code
        == 403
    )
    # Admins can make several admins, but the last one can't be removed.
    me = c.get("/v1/auth/me", headers=admin).json()["id"]
    assert set_access(c, admin, it_id, company_grants("admin")).status_code == 200
    assert set_access(c, admin, it_id, []).status_code == 200
    assert set_access(c, admin, me, []).status_code == 409


def test_permission_catalog_and_scope_validation(company):
    c, admin, root, eng, *_ = company
    catalog = {p["key"]: p for p in c.get("/v1/permissions", headers=admin).json()}
    assert catalog["admin"]["scopes"] == ["company"]
    for key in ("rules.create", "rules.edit", "rules.delete", "rules.assign"):
        assert catalog[key]["scopes"] == ["team", "own"]
    assert catalog["rules.view"]["scopes"] == ["company", "team"]
    junior_id = next(
        m["user_id"]
        for m in c.get("/v1/memberships", headers=admin).json()
        if m["email"] == "junior@corp.test"
    )
    # Organization-wide rule access is admin-only; people management is company-wide only.
    assert set_access(c, admin, junior_id, company_grants("rules.edit")).status_code == 422
    bad = set_access(c, admin, junior_id, team_grants(eng, ("people.manage",)))
    assert bad.status_code == 422
    assert (
        set_access(c, admin, junior_id, [{"permission": "nope", "scope": "company"}]).status_code
        == 422
    )


def test_rules_from_aegis_are_added_by_admins_and_never_rewritten(company):
    c, admin, root, eng, pay, vp, senior, *_ = company
    assert c.post("/v1/rule-catalog/block-destructive/publish", headers=senior).status_code == 403
    preset = c.post("/v1/rule-catalog/block-destructive/publish", headers=admin)
    assert preset.status_code == 201, preset.text
    preset_id = preset.json()["id"]
    listed = {r["id"]: r for r in c.get("/v1/rules", headers=admin).json()}
    assert listed[preset_id]["from_aegis"] is True
    assert all(r["from_aegis"] for r in listed.values() if r["name"].startswith("Platform: "))

    rewrite = {"dsl_source": BLOCK.format(name="loosened")}
    assert c.patch(f"/v1/rules/{preset_id}", headers=admin, json=rewrite).status_code == 409
    described = {"description": "Our words"}
    assert c.patch(f"/v1/rules/{preset_id}", headers=admin, json=described).status_code == 409
    # Admins can still turn it off and on.
    off = c.patch(f"/v1/rules/{preset_id}", headers=admin, json={"enabled": False})
    assert off.status_code == 200, off.text
    assert off.json()["enabled"] is False
    assert (
        c.patch(f"/v1/rules/{preset_id}", headers=senior, json={"enabled": True}).status_code
        == 403
    )


def test_rule_authors_use_the_assistant(company):
    c, admin, root, eng, pay, vp, senior, _, junior, _ = company
    for headers in (admin, senior, junior):
        assert c.get("/v1/chat/conversations", headers=headers).status_code == 200
        assert c.get("/v1/organization/permissions", headers=headers).json()["can_use_assistant"]
    # The VP manages subscriptions but writes no rules.
    assert c.get("/v1/chat/conversations", headers=vp).status_code == 403
    assert not c.get("/v1/organization/permissions", headers=vp).json()["can_use_assistant"]


def test_people_see_their_own_agents_and_what_their_rules_decided(company):
    c, admin, root, eng, pay, vp, senior, _, junior, _ = company

    def agent(headers, name, unit):
        created = c.post("/v1/agents", headers=headers, json={"name": name, "unit_id": unit})
        assert created.status_code == 201, created.text
        return {"x-api-key": created.json()["key"]["api_key"]}

    def act(key, name, tool):
        body = {"agent_name": name, "tool_name": tool, "tool_args": {}}
        evaluated = c.post("/v1/evaluate", headers=key, json=body)
        assert evaluated.status_code == 200, evaluated.text
        return evaluated.json()["audit_id"]

    # The senior developer's team rule blocks an Engineering agent they don't own.
    rule_id = rule(c, senior, "eng_prod_write", "team", eng).json()["id"]
    to_team = {"rule_id": rule_id, "unit_id": eng}
    assert c.post("/v1/rule-assignments", headers=senior, json=to_team).status_code == 201
    blocked = act(agent(admin, "eng-bot", eng), "eng-bot", "eng_prod_write")
    unrelated = act(agent(admin, "pay-bot", pay), "pay-bot", "lookup")
    # The junior developer's own agent.
    own = act(agent(junior, "junior-bot", eng), "junior-bot", "lookup")

    def seen(headers, mine=False):
        query = "?mine=true" if mine else ""
        response = c.get(f"/v1/audit/events{query}", headers=headers)
        assert response.status_code == 200, response.text
        return {e["audit_id"] for e in response.json()["events"]}

    # Neither developer can read team activity, yet each sees what is theirs.
    assert blocked in seen(senior) and unrelated not in seen(senior)
    assert seen(senior, mine=True) == {blocked}
    assert own in seen(junior) and blocked not in seen(junior) and unrelated not in seen(junior)
    assert seen(junior, mine=True) == {own}
    # The Assistant answers activity questions from the same view, nothing wider.
    ids = {
        e["audit_id"]: e["id"] for e in c.get("/v1/audit/events", headers=admin).json()["events"]
    }
    # Activity questions never reach a model, but a chat needs one configured.
    c.app.state.settings = replace(c.app.state.settings, openai_api_key="unused-test-key")
    chat = c.post("/v1/chat/conversations", headers=junior, json={})
    assert chat.status_code == 201, chat.text
    answer = c.post(
        f"/v1/chat/conversations/{chat.json()['id']}/messages/stream",
        headers=junior,
        json={"content": "Show recent activity"},
    ).text
    assert ids[own] in answer
    assert ids[blocked] not in answer and ids[unrelated] not in answer
    # "Mine" narrows an admin's view too: to the agents they own.
    assert own in seen(admin) and own not in seen(admin, mine=True)
    assert {blocked, unrelated} <= seen(admin, mine=True)
