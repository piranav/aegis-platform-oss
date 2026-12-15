"""Coding-assistant subscriptions: invite, connect, liveness, reminders, and rule scope.

Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.pool import NullPool

from aegis.api.settings import ApiSettings
from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.kernel.models import Subscription
from aegis.kernel.subscriptions import decode_connect_code, encode_connect_code, run_monitor
from tests.test_kernel_integration import URL, platform, setup_teams, unapply  # noqa: F401

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
DENY_ALL = 'policy "block"\n  when Action\n  then deny\n  reason "Subscription restriction"'
CLIENT = {"hostname": "dev-mbp", "tool_version": "2.1.300", "account_email": "dev@corp.test"}


class RecordingEmail:
    configured = True

    def __init__(self):
        self.sent = []

    async def send(self, *, to, subject, body, cc=None):
        self.sent.append({"to": to, "subject": subject, "body": body, "cc": cc})


def invite(c, admin, person, unit=None, tool="claude-code"):
    body = {"user_ids": [person], "tool": tool, "send_email": False}
    if unit:
        body["unit_id"] = unit
    response = c.post("/v1/subscriptions/invites", headers=admin, json=body)
    assert response.status_code == 201, response.text
    return response.json()["invites"][0]


def connect(c, code, tool="claude-code"):
    return c.post("/v1/subscriptions/connect", json={"code": code, "tool": tool, "client": CLIENT})


def subscription(c, admin, sub_id):
    response = c.get(f"/v1/subscriptions/{sub_id}", headers=admin)
    assert response.status_code == 200, response.text
    return response.json()


def run(coro):
    return asyncio.run(coro)


async def monitor(now, email, org_id):
    engine = create_async_engine_from_url(URL, poolclass=NullPool)
    try:
        factory = create_session_factory(engine)
        return await run_monitor(factory, email, ApiSettings(), now=now, org_ids={org_id})
    finally:
        await engine.dispose()


async def set_last_seen(org_id, sub_id, when):
    engine = create_async_engine_from_url(URL, poolclass=NullPool)
    try:
        async with create_session_factory(engine)() as session:
            async with session.begin():
                await set_current_org(session, org_id)
                await session.execute(
                    update(Subscription).where(Subscription.id == sub_id).values(last_seen_at=when)
                )
    finally:
        await engine.dispose()


def test_every_available_assistant_has_connect_steps():
    from aegis.kernel.assistants import ASSISTANTS

    for assistant in ASSISTANTS.values():
        steps = assistant.steps("aegc_x", "acme/plugins", "main")
        assert steps
        if steps:
            assert steps[-1].text == "aegis connect aegc_x"
    codex = [s.text for s in ASSISTANTS["codex"].steps("aegc_x", "acme/plugins", "dev")]
    assert codex[0] == "codex plugin marketplace add acme/plugins --ref dev"


def test_connect_code_round_trip():
    code = encode_connect_code("https://aegis.example.com/", "secret-token")
    assert code.startswith("aegc_")
    assert decode_connect_code(code) == ("https://aegis.example.com", "secret-token")
    with pytest.raises(ValueError):
        decode_connect_code("not-a-code")


def test_invite_connect_and_show_in_org_chart(platform):  # noqa: F811
    c, admin, dev, a, _, person, _ = setup_teams(platform)
    sent = invite(c, admin, person)
    assert sent["steps"][-1] == f"aegis connect {sent['code']}"
    assert sent["instructions"][-1] == {
        "where": "assistant",
        "text": f"aegis connect {sent['code']}",
        "note": "in a new session",
    }
    listed = c.get("/v1/subscriptions", headers=admin).json()
    assert [(s["status"], s["unit_id"]) for s in listed] == [("invited", a)]
    assert listed[0]["invite_expires_at"] is not None
    # Developers can't see or manage subscriptions; they're IT-managed.
    assert c.get("/v1/subscriptions", headers=dev).status_code == 403

    assert connect(c, sent["code"], tool="cursor").status_code == 422
    connected = connect(c, sent["code"])
    assert connected.status_code == 200, connected.text
    key = connected.json()["api_key"]
    assert connected.json()["email"] == f"{person}@example.test"
    assert connect(c, sent["code"]).status_code == 400, "codes are single-use"

    detail = subscription(c, admin, sent["subscription_id"])
    assert detail["status"] == "active"
    assert detail["client"]["hostname"] == "dev-mbp"
    assert detail["client"]["account_email"] == "dev@corp.test"
    assert detail["unit_name"] == "Team A"

    # `aegis status` proves the key works, not that the plugin runs in the assistant.
    status = c.post(
        "/v1/subscriptions/heartbeat",
        headers={"x-api-key": key},
        json={"event": "heartbeat", "client": {"plugin_version": "0.3.0"}},
    )
    assert status.status_code == 200 and status.json()["status"] == "active"
    checked = subscription(c, admin, sent["subscription_id"])
    assert (checked["last_event"], checked["last_seen_at"]) == ("connect", detail["last_seen_at"])
    assert checked["client"]["plugin_version"] == "0.3.0"

    beat = c.post(
        "/v1/subscriptions/heartbeat",
        headers={"x-api-key": key},
        json={"event": "session_start", "client": {"plugin_version": "0.1.0"}},
    )
    assert beat.status_code == 200 and beat.json()["failure_mode"] == "open"
    assert subscription(c, admin, sent["subscription_id"])["last_event"] == "session_start"

    evaluated = c.post(
        "/v1/evaluate",
        headers={"x-api-key": key},
        json={"agent_name": "claude-code", "tool_name": "Bash", "tool_args": {"command": "ls"}},
    )
    assert evaluated.status_code == 200, evaluated.text
    # Subscriptions are separate from agents in the product.
    assert c.get("/v1/agents", headers=admin).json() == []
    agent_id = detail["agent_id"]
    assert c.post(f"/v1/agents/{agent_id}/keys", headers=admin, json={}).status_code == 409


def test_person_and_narrowed_team_rules_apply_only_to_subscriptions(platform):  # noqa: F811
    c, admin, dev, a, _, person, _ = setup_teams(platform)
    rule = c.post("/v1/rules", headers=admin, json={"name": "No tools", "dsl_source": DENY_ALL})
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]
    unapply(c, admin, rule_id)
    custom = c.post(
        "/v1/agents", headers=dev, json={"name": "own-agent", "unit_id": a, "owner_id": person}
    )
    assert custom.status_code == 201
    custom_key = custom.json()["key"]["api_key"]
    sent = invite(c, admin, person)
    sub_key = connect(c, sent["code"]).json()["api_key"]
    call = {"agent_name": "x", "tool_name": "lookup", "tool_args": {}}

    def decision(key):
        response = c.post("/v1/evaluate", headers={"x-api-key": key}, json=call)
        assert response.status_code == 200, response.text
        return response.json()["decision"]

    assert decision(sub_key) == decision(custom_key) == "allow"
    bad = c.post(
        "/v1/rule-assignments",
        headers=admin,
        json={"rule_id": rule_id, "user_id": person, "applies_to": "agents"},
    )
    assert bad.status_code == 422, "only team assignments can be narrowed"
    assert (
        c.post(
            "/v1/rule-assignments", headers=dev, json={"rule_id": rule_id, "user_id": person}
        ).status_code
        == 403
    )
    by_person = c.post(
        "/v1/rule-assignments", headers=admin, json={"rule_id": rule_id, "user_id": person}
    )
    assert by_person.status_code == 201, by_person.text
    assert decision(sub_key) == "deny"
    assert decision(custom_key) == "allow", "person rules govern subscriptions only"
    policies = subscription(c, admin, sent["subscription_id"])["policies"]
    assert [(p["user_id"], p["inherited"]) for p in policies] == [(person, True)]

    assert c.delete(f"/v1/rule-assignments/{by_person.json()['id']}", headers=admin).json()["ok"]
    assert decision(sub_key) == "allow"
    narrowed = c.post(
        "/v1/rule-assignments",
        headers=admin,
        json={"rule_id": rule_id, "unit_id": a, "applies_to": "subscriptions"},
    )
    assert narrowed.status_code == 201, narrowed.text
    assert decision(sub_key) == "deny"
    assert decision(custom_key) == "allow"


def test_new_company_and_team_rules_apply_without_a_separate_step(platform):  # noqa: F811
    c, admin, _, a, b, person, _ = setup_teams(platform)
    sub_key = connect(c, invite(c, admin, person, unit=b)["code"]).json()["api_key"]

    def decision(tool):
        call = {"agent_name": "x", "tool_name": tool, "tool_args": {}}
        response = c.post("/v1/evaluate", headers={"x-api-key": sub_key}, json=call)
        assert response.status_code == 200, response.text
        return response.json()["decision"]

    no_lookups = 'policy "no-lookups"\n  when Action\n  where tool_name = "lookup"\n  then deny'
    team_rule = c.post(
        "/v1/rules",
        headers=admin,
        json={"name": "Team A only", "dsl_source": no_lookups, "scope": "team", "unit_id": a},
    )
    assert team_rule.status_code == 201, team_rule.text
    assert decision("lookup") == "allow", "a team rule governs only its own team"
    company_rule = c.post(
        "/v1/rules", headers=admin, json={"name": "Everyone", "dsl_source": DENY_ALL}
    )
    assert company_rule.status_code == 201, company_rule.text
    assert decision("lookup") == "deny", "a company rule governs every coding assistant at once"


def test_codex_subscription_connects_and_unavailable_tools_are_refused(platform):  # noqa: F811
    c, admin, _, _, _, person, _ = setup_teams(platform)
    tools = {
        t["key"]: t["available"] for t in c.get("/v1/subscriptions/tools", headers=admin).json()
    }
    assert tools == {"claude-code": True, "codex": True}
    refused = c.post(
        "/v1/subscriptions/invites",
        headers=admin,
        json={"user_ids": [person], "tool": "cursor", "send_email": False},
    )
    assert refused.status_code == 422
    sent = invite(c, admin, person, tool="codex")
    assert sent["instructions"][0]["where"] == "terminal"
    assert connect(c, sent["code"], tool="claude-code").status_code == 400
    assert connect(c, sent["code"], tool="codex").status_code == 200
    subs = {s["tool"]: s["status"] for s in c.get("/v1/subscriptions", headers=admin).json()}
    assert subs == {"codex": "active"}


def test_inactivity_disconnect_reminders_and_automatic_reconnect(platform):  # noqa: F811
    c, admin, _, _, _, person, _ = setup_teams(platform)
    org_id = platform[5]
    c.put("/v1/organization/it-contact", headers=admin, json={"email": "it@corp.test"})
    sent = invite(c, admin, person)
    key = connect(c, sent["code"]).json()["api_key"]
    now = datetime.now(UTC)
    email = RecordingEmail()

    run(monitor(now, email, org_id))
    assert subscription(c, admin, sent["subscription_id"])["status"] == "active"
    assert email.sent == []

    run(set_last_seen(org_id, sent["subscription_id"], now - timedelta(hours=80)))
    summary = run(monitor(now, email, org_id))
    assert summary["disconnected"] >= 1
    detail = subscription(c, admin, sent["subscription_id"])
    assert (detail["status"], detail["disconnect_reason"]) == ("disconnected", "inactive")
    mine = [m for m in email.sent if m["to"] == f"{person}@example.test"]
    assert len(mine) == 1 and mine[0]["cc"] == "it@corp.test"
    assert "aegis connect aegc_" in mine[0]["body"]

    run(monitor(now + timedelta(hours=1), email, org_id))
    assert len([m for m in email.sent if m["to"] == f"{person}@example.test"]) == 1
    run(monitor(now + timedelta(hours=73), email, org_id))
    later = [m for m in email.sent if m["to"] == f"{person}@example.test"]
    assert len(later) == 2 and later[1]["cc"] is None
    for step in (146, 219, 292):
        run(monitor(now + timedelta(hours=step), email, org_id))
    assert len([m for m in email.sent if m["to"] == f"{person}@example.test"]) == 3

    # The original key still works; using it again is proof the plugin is back.
    beat = c.post(
        "/v1/subscriptions/heartbeat",
        headers={"x-api-key": key},
        json={"event": "session_start", "client": {}},
    )
    assert beat.json()["status"] == "active"
    detail = subscription(c, admin, sent["subscription_id"])
    assert (detail["status"], detail["reminder_count"]) == ("active", 0)


def test_explicit_disconnect_suspend_and_revoke(platform):  # noqa: F811
    c, admin, _, _, b, person, _ = setup_teams(platform)
    sent = invite(c, admin, person)
    key = connect(c, sent["code"]).json()["api_key"]
    call = {"agent_name": "x", "tool_name": "lookup", "tool_args": {}}
    gone = c.post(
        "/v1/subscriptions/heartbeat",
        headers={"x-api-key": key},
        json={"event": "disconnect", "client": {}},
    )
    assert gone.json()["status"] == "disconnected"
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=call).status_code == 401
    detail = subscription(c, admin, sent["subscription_id"])
    assert detail["disconnect_reason"] == "disconnected_by_user"

    again = invite(c, admin, person, unit=b)
    key = connect(c, again["code"]).json()["api_key"]
    assert subscription(c, admin, sent["subscription_id"])["unit_id"] == b

    sid = sent["subscription_id"]
    suspended = c.patch(f"/v1/subscriptions/{sid}", headers=admin, json={"status": "suspended"})
    assert suspended.json()["status"] == "suspended"
    # Key lookup only matches active agents, as for suspended custom agents.
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=call).status_code == 401
    assert (
        c.patch(f"/v1/subscriptions/{sid}", headers=admin, json={"status": "active"}).json()[
            "status"
        ]
        == "active"
    )
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=call).status_code == 200

    members = c.get("/v1/memberships", headers=admin).json()
    membership = next(m for m in members if m["user_id"] == person)
    assert (
        c.patch(
            f"/v1/memberships/{membership['id']}", headers=admin, json={"active": False}
        ).status_code
        == 200
    )
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=call).status_code == 403
    c.patch(f"/v1/memberships/{membership['id']}", headers=admin, json={"active": True})

    revoked = c.patch(f"/v1/subscriptions/{sid}", headers=admin, json={"status": "revoked"})
    assert revoked.json()["status"] == "revoked"
    assert c.post("/v1/evaluate", headers={"x-api-key": key}, json=call).status_code == 401
    blocked = c.post(
        "/v1/subscriptions/invites",
        headers=admin,
        json={"user_ids": [person], "tool": "claude-code", "send_email": False},
    )
    assert blocked.status_code == 409, "reinstate before inviting again"
    resumed = c.patch(f"/v1/subscriptions/{sid}", headers=admin, json={"status": "active"})
    assert resumed.json()["status"] == "invited"
    fresh = invite(c, admin, person)
    assert connect(c, fresh["code"]).status_code == 200


def facts(tool, action, paths=(), commands=()):
    """The ``_aegis`` facts the assistant plugin adds to every tool call."""
    observed = {"tool": tool, "action": action, "paths": list(paths)}
    if commands:
        observed["commands"] = list(commands)
    return observed


SECRET_READS = [
    ("claude-code", "Read", {"file_path": "/repo/.env"}, ["/repo/.env"], []),
    ("claude-code", "Bash", {"command": "cat .env | grep KEY"}, [".env"], ["cat .env | grep KEY"]),
    # Codex code mode: the read happens inside one exec script.
    (
        "codex",
        "exec",
        {"input": 'await tools.exec_command({cmd: "cat .env"});'},
        [".env"],
        ["cat .env"],
    ),
    # Several files: one secret among them is enough.
    (
        "codex",
        "exec",
        {"input": "..."},
        ["src/app.py", "config/.env"],
        ["cp src/app.py config/.env"],
    ),
]


@pytest.mark.parametrize(("tool", "name", "args", "paths", "commands"), SECRET_READS)
def test_assistants_are_their_owner_and_secret_files_stay_off_limits(
    platform,  # noqa: F811
    tool,
    name,
    args,
    paths,
    commands,
):
    c, admin, _dev, _a, _b, person, _ = setup_teams(platform)
    key = {
        "x-api-key": connect(c, invite(c, admin, person, tool=tool)["code"], tool=tool).json()[
            "api_key"
        ]
    }
    action = "shell.exec" if commands else "file.read"

    def evaluate(tool_name, tool_args):
        response = c.post(
            "/v1/evaluate",
            headers=key,
            # A claimed user is ignored: the subscription key says who this is.
            json={
                "agent_name": tool,
                "tool_name": tool_name,
                "tool_args": tool_args,
                "user_id": "someone-else",
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    harmless = evaluate(
        "Bash", {"command": "ls src", "_aegis": facts(tool, "shell.exec", ["src"], ["ls src"])}
    )
    assert harmless["decision"] == "allow", harmless["violations"]
    assert harmless["action"]["context"]["user_id"] == person

    secret = evaluate(name, {**args, "_aegis": facts(tool, action, paths, commands)})
    assert secret["decision"] == "deny"
    assert secret["violations"] == [
        "Deny access to secret and credential files: .env files, SSH and cloud credentials, "
        "private keys."
    ]


def test_assistant_sessions_filter_by_assistant_and_person(platform):  # noqa: F811
    c, admin, _dev, a, _b, person, _ = setup_teams(platform)
    keys = {}
    for tool in ("claude-code", "codex"):
        sent = invite(c, admin, person, tool=tool)
        keys[tool] = {"x-api-key": connect(c, sent["code"], tool=tool).json()["api_key"]}
        call = {
            "type": "llm.call",
            "session_id": f"{tool}-run",
            "call_id": f"{tool}-1",
            "model": "gpt-6.1-sol" if tool == "codex" else "claude-opus-5-5",
            "occurred_at": datetime.now(UTC).isoformat(),
            "usage": {"input_tokens": 100 if tool == "codex" else 300, "output_tokens": 5},
        }
        response = c.post("/v1/telemetry/events", headers=keys[tool], json={"events": [call]})
        assert response.status_code == 202, response.text
    agent = c.post("/v1/agents", headers=admin, json={"name": "built", "unit_id": a})
    assert agent.status_code == 201

    def sessions(**params):
        response = c.get("/v1/sessions", headers=admin, params=params)
        assert response.status_code == 200, response.text
        return response.json()["sessions"]

    (codex,) = sessions(agent_kind="subscription", tool="codex")
    assert (codex["external_id"], codex["tool"], codex["agent_kind"]) == (
        "codex-run",
        "codex",
        "subscription",
    )
    assert codex["owner_id"] == person
    assert {s["tool"] for s in sessions(agent_kind="subscription", owner_id=person)} == {
        "claude-code",
        "codex",
    }
    assert sessions(agent_kind="subscription", owner_id=a) == []

    usage = c.get(
        "/v1/telemetry/usage",
        headers=admin,
        params={"agent_kind": "subscription", "tool": "codex"},
    ).json()
    assert usage["totals"]["usage"]["input_tokens"] == 100


def test_assistants_are_tracked_only_from_when_they_connected(platform):  # noqa: F811
    c, admin, _dev, _a, _b, person, _ = setup_teams(platform)
    key = {"x-api-key": connect(c, invite(c, admin, person)["code"]).json()["api_key"]}
    now = datetime.now(UTC)

    def llm(call_id, at):
        return {
            "type": "llm.call",
            "session_id": "resumed",
            "call_id": call_id,
            "model": "claude-opus-5-5",
            "occurred_at": at.isoformat(),
            "usage": {"input_tokens": 1000, "output_tokens": 10},
        }

    response = c.post(
        "/v1/telemetry/events",
        headers=key,
        json={"events": [llm("from-august", now - timedelta(days=60)), llm("today", now)]},
    )
    assert response.status_code == 202, response.text
    assert [r["index"] for r in response.json()["rejected"]] == [0]
    (session,) = c.get("/v1/sessions?agent_kind=subscription", headers=admin).json()["sessions"]
    assert (session["llm_call_count"], session["usage"]["input_tokens"]) == (1, 1000)

    # Reconnecting (a new machine, a new code) keeps tracking from the first connection.
    between = datetime.now(UTC)
    again = connect(c, invite(c, admin, person)["code"])
    assert again.status_code == 200, again.text
    key = {"x-api-key": again.json()["api_key"]}
    response = c.post(
        "/v1/telemetry/events", headers=key, json={"events": [llm("before-reconnect", between)]}
    )
    assert response.json()["rejected"] == []
    detail = subscription(c, admin, again.json()["subscription_id"])
    assert detail["first_connected_at"] < detail["connected_at"]
    assert again.json()["tracked_since"] == detail["first_connected_at"]


def test_an_ok_in_the_assistants_permission_prompt_approves_the_held_call(platform):  # noqa: F811
    c, admin, _dev, _a, _, person, _ = setup_teams(platform)
    review = (
        'constraint "Confirm deploys"\n  when Action\n  where tool_name = "deploy"\n'
        '  then escalate\n  reason "Deploys reach customers"'
    )
    rule = c.post(
        "/v1/rules", headers=admin, json={"name": "Confirm deploys", "dsl_source": review}
    )
    assert rule.status_code == 201, rule.text
    by_person = c.post(
        "/v1/rule-assignments",
        headers=admin,
        json={"rule_id": rule.json()["id"], "user_id": person},
    )
    assert by_person.status_code == 201, by_person.text
    key = {"x-api-key": connect(c, invite(c, admin, person)["code"]).json()["api_key"]}
    call = {"agent_name": "claude-code", "tool_name": "deploy", "tool_args": {"env": "prod"}}

    held = c.post("/v1/evaluate", headers=key, json=call).json()
    assert held["decision"] == "escalate", held
    reply = c.post(
        f"/v1/confirmations/{held['confirmation']['id']}/reply",
        headers=key,
        json={"message": "approved", "source": "assistant_prompt"},
    )
    assert reply.json()["status"] == "approved", reply.text
    allowed = c.post(
        "/v1/evaluate", headers=key, json={**call, "confirmation_id": held["confirmation"]["id"]}
    ).json()
    assert allowed["decision"] == "allow", allowed
    events = c.get("/v1/audit/events?decision=allow", headers=admin).json()["events"]
    recorded = next(
        e["full_payload"]["request"]["confirmation"]
        for e in events
        if (e["full_payload"].get("request") or {}).get("confirmation")
    )
    assert recorded["source"] == "assistant_prompt"
    assert recorded["confirmed_by"] == f"{person}@example.test"
