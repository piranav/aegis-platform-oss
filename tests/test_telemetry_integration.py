"""Database-backed session telemetry: ingest, tool-call linkage, scoping, and RLS.

Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.pool import NullPool

from aegis.db.session import create_async_engine_from_url, create_session_factory, set_current_org
from aegis.telemetry.models import AgentSession, LlmCall
from tests.test_kernel_integration import URL, platform, setup_teams  # noqa: F401

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=10)


def at(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat()


def run_events(session_id, customer="acme"):
    return [
        {
            "type": "session.start",
            "session_id": session_id,
            "occurred_at": at(0),
            "customer_id": customer,
            "framework": "claude-agent",
            "input": "Summarise my last three invoices",
            "attributes": {"plan": "enterprise"},
        },
        {
            "type": "llm.call",
            "session_id": session_id,
            "call_id": f"{session_id}-msg-1",
            "model": "claude-sonnet-4-5",
            "occurred_at": at(2),
            "latency_ms": 1800,
            "usage": {"input_tokens": 1200, "output_tokens": 80, "cache_read_tokens": 1000},
        },
        {
            "type": "llm.call",
            "session_id": session_id,
            "call_id": f"{session_id}-msg-2",
            "model": "claude-sonnet-4-5",
            "occurred_at": at(6),
            "usage": {"input_tokens": 1500, "output_tokens": 300},
        },
        {
            "type": "session.end",
            "session_id": session_id,
            "occurred_at": at(8),
            "status": "completed",
            "output": "Three invoices totalling $4,210.",
            "cost_usd": "0.012345",
        },
    ]


def create_agent(c, headers, name, unit):
    created = c.post("/v1/agents", headers=headers, json={"name": name, "unit_id": unit})
    assert created.status_code == 201, created.text
    body = created.json()
    return body["agent"]["id"], {"x-api-key": body["key"]["api_key"]}


def ingest(c, key, events):
    response = c.post("/v1/telemetry/events", headers=key, json={"events": events})
    assert response.status_code == 202, response.text
    return response.json()


def test_session_telemetry_end_to_end(platform):  # noqa: F811
    c, admin, dev, a, b, person, _ = setup_teams(platform)
    agent_id, key = create_agent(c, admin, "billing-agent", a)

    first = ingest(c, key, run_events("run-1"))
    assert first == {"accepted": 4, "duplicates": 0, "rejected": []}
    tool = c.post(
        "/v1/evaluate",
        headers=key,
        json={
            "agent_name": "billing-agent",
            "tool_name": "lookup_invoices",
            "tool_args": {"customer": "acme"},
            "session_id": "run-1",
            "timestamp": at(4),
        },
    )
    assert tool.status_code == 200, tool.text
    # SDK retries are safe: calls are deduplicated and rollups do not double count.
    retry = ingest(c, key, run_events("run-1"))
    assert (retry["accepted"], retry["duplicates"]) == (2, 2)

    page = c.get("/v1/sessions", headers=admin).json()
    (summary,) = page["sessions"]
    assert page["next_cursor"] is None
    assert summary["agent_name"] == "billing-agent"
    assert summary["customer_id"] == "acme"
    assert summary["status"] == "completed"
    assert (summary["llm_call_count"], summary["tool_call_count"]) == (2, 1)
    assert summary["usage"]["input_tokens"] == 2700
    assert summary["usage"]["cache_read_tokens"] == 1000
    assert summary["duration_ms"] == 8000
    assert summary["reported_cost_usd"] == "0.012345"

    detail = c.get(f"/v1/sessions/{summary['id']}", headers=admin).json()
    assert detail["models"] == ["claude-sonnet-4-5"]
    assert detail["attributes"] == {"plan": "enterprise"}
    assert detail["output_preview"] == "Three invoices totalling $4,210."
    timeline = [(e["kind"], e.get("model") or e.get("tool_name")) for e in detail["timeline"]]
    assert timeline == [
        ("llm_call", "claude-sonnet-4-5"),
        ("tool_decision", "lookup_invoices"),
        ("llm_call", "claude-sonnet-4-5"),
    ]
    assert detail["timeline"][1]["phase"] == "input"
    assert detail["timeline"][0]["provider"] == "anthropic"

    by_customer = c.get("/v1/telemetry/usage?group_by=customer", headers=admin).json()
    assert [(r["key"], r["llm_calls"]) for r in by_customer["rows"]] == [("acme", 2)]
    assert by_customer["totals"]["usage"]["output_tokens"] == 380
    by_agent = c.get("/v1/telemetry/usage?group_by=agent", headers=admin).json()
    assert [(r["key"], r["label"]) for r in by_agent["rows"]] == [(agent_id, "billing-agent")]
    by_day = c.get("/v1/telemetry/usage?group_by=day", headers=admin).json()
    assert [r["key"] for r in by_day["rows"]] == [T0.strftime("%Y-%m-%d")]
    other = c.get("/v1/telemetry/usage?customer_id=globex", headers=admin).json()
    assert other["totals"]["llm_calls"] == 0


def test_multi_turn_session_reopens_and_keeps_latest_end(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    _, key = create_agent(c, admin, "chat-agent", a)
    ingest(c, key, run_events("conv"))
    ingest(
        c,
        key,
        [
            {"type": "session.start", "session_id": "conv", "occurred_at": at(30)},
            {
                "type": "session.end",
                "session_id": "conv",
                "occurred_at": at(5),
                "status": "failed",
            },
        ],
    )

    (summary,) = c.get("/v1/sessions", headers=admin).json()["sessions"]
    # The second turn reopened the session; the stale end from before it is ignored.
    assert (summary["status"], summary["ended_at"]) == ("active", None)
    assert summary["input_preview"] == "Summarise my last three invoices"


def test_new_turn_request_replaces_the_last_and_clears_its_answer(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    _, key = create_agent(c, admin, "chat-agent", a)
    ingest(c, key, run_events("conv"))
    turn = {"session_id": "conv", "occurred_at": at(30)}
    ingest(c, key, [{"type": "session.start", **turn, "input": "And the one before?"}])

    (summary,) = c.get("/v1/sessions", headers=admin).json()["sessions"]
    detail = c.get(f"/v1/sessions/{summary['id']}", headers=admin).json()
    assert summary["input_preview"] == "And the one before?"
    assert detail["output_preview"] is None

    ingest(
        c,
        key,
        [
            {
                "type": "session.end",
                "session_id": "conv",
                "occurred_at": at(35),
                "output": "One invoice for $900.",
            }
        ],
    )
    detail = c.get(f"/v1/sessions/{summary['id']}", headers=admin).json()
    assert detail["output_preview"] == "One invoice for $900."


def test_assistant_turns_update_request_and_answer_without_ending(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    _, key = create_agent(c, admin, "coding-assistant", a)

    def turn(seconds, request):
        return {
            "type": "session.turn",
            "session_id": "cc-1",
            "occurred_at": at(seconds),
            "input": request,
            "output": f"Done: {request}",
        }

    start = {"type": "session.start", "session_id": "cc-1", "occurred_at": at(0)}
    ingest(c, key, [start, turn(10, "second")])
    # A delayed report of an earlier turn doesn't overwrite the latest one.
    ingest(c, key, [turn(5, "first")])

    (summary,) = c.get("/v1/sessions", headers=admin).json()["sessions"]
    detail = c.get(f"/v1/sessions/{summary['id']}", headers=admin).json()
    assert summary["status"] == "active"
    assert summary["input_preview"] == "second"
    assert detail["output_preview"] == "Done: second"


def test_telemetry_reads_are_unit_scoped_and_ingest_needs_an_agent_key(platform):  # noqa: F811
    c, admin, dev, a, b, person, _ = setup_teams(platform)
    _, team_a = create_agent(c, admin, "team-a-agent", a)
    _, team_b = create_agent(c, admin, "team-b-agent", b)
    ingest(c, team_a, run_events("a-run"))
    ingest(c, team_b, run_events("b-run", customer="globex"))

    visible = c.get("/v1/sessions", headers=dev).json()["sessions"]
    assert [s["external_id"] for s in visible] == ["a-run"]
    hidden = next(
        s
        for s in c.get("/v1/sessions", headers=admin).json()["sessions"]
        if s["external_id"] == "b-run"
    )
    assert c.get(f"/v1/sessions/{hidden['id']}", headers=dev).status_code == 404
    usage = c.get("/v1/telemetry/usage?group_by=customer", headers=dev).json()
    assert [r["key"] for r in usage["rows"]] == ["acme"]

    assert (
        c.post("/v1/telemetry/events", headers=admin, json={"events": run_events("x")}).status_code
        == 403
    )
    assert c.get("/v1/sessions?cursor=bogus", headers=admin).status_code == 400
    assert (
        c.get(
            "/v1/telemetry/usage?since=2026-01-01T00:00:00Z&before=2025-01-01T00:00:00Z",
            headers=admin,
        ).status_code
        == 422
    )


def test_session_pagination_is_stable(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    _, key = create_agent(c, admin, "paged-agent", a)
    for index in range(5):
        ingest(
            c,
            key,
            [
                {
                    "type": "session.start",
                    "session_id": f"run-{index}",
                    "occurred_at": at(index),
                }
            ],
        )

    seen, cursor = [], None
    while True:
        query = "/v1/sessions?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = c.get(query, headers=admin).json()
        seen += [s["external_id"] for s in page["sessions"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == [f"run-{index}" for index in reversed(range(5))]


def test_rls_hides_telemetry_from_other_tenants(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    org_id = platform[5]
    _, key = create_agent(c, admin, "isolated-agent", a)
    ingest(c, key, run_events("tenant-run"))

    async def counts(tenant):
        engine = create_async_engine_from_url(URL, poolclass=NullPool)
        try:
            async with create_session_factory(engine)() as session:
                async with session.begin():
                    await set_current_org(session, tenant)
                    return (
                        await session.scalar(select(func.count()).select_from(AgentSession)),
                        await session.scalar(select(func.count()).select_from(LlmCall)),
                    )
        finally:
            await engine.dispose()

    assert asyncio.run(counts(org_id)) == (1, 2)
    assert asyncio.run(counts(uuid4())) == (0, 0)


def test_agent_and_assistant_sessions_are_reported_separately(platform):  # noqa: F811
    from tests.test_subscriptions import connect, invite

    c, admin, _dev, a, _b, person, _ = setup_teams(platform)
    _, agent_key = create_agent(c, admin, "billing-agent", a)
    ingest(c, agent_key, run_events("agent-run"))
    sent = invite(c, admin, person, tool="codex")
    assistant_key = {"x-api-key": connect(c, sent["code"], tool="codex").json()["api_key"]}
    ingest(
        c,
        assistant_key,
        [
            {
                "type": "llm.call",
                "session_id": "codex-thread",
                "call_id": "resp_1",
                "model": "gpt-5.2-codex",
                # Assistants are tracked from when they connected, so: after connecting.
                "occurred_at": datetime.now(UTC).isoformat(),
                "usage": {"input_tokens": 900, "output_tokens": 40},
            }
        ],
    )

    def sessions(kind):
        page = c.get(f"/v1/sessions?agent_kind={kind}", headers=admin).json()
        return [s["external_id"] for s in page["sessions"]]

    assert sessions("custom") == ["agent-run"]
    assert sessions("subscription") == ["codex-thread"]
    by_model = c.get("/v1/telemetry/usage?group_by=agent&agent_kind=subscription", headers=admin)
    (row,) = by_model.json()["rows"]
    assert row["label"].startswith("Codex") and row["usage"]["input_tokens"] == 900
    custom = c.get("/v1/telemetry/usage?group_by=model&agent_kind=custom", headers=admin).json()
    assert [r["key"] for r in custom["rows"]] == ["claude-sonnet-4-5"]
    assert c.get("/v1/sessions?agent_kind=robot", headers=admin).status_code == 422


def test_quiet_sessions_show_as_idle_and_empty_ones_can_be_hidden(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    _, key = create_agent(c, admin, "long-runner", a)
    old = datetime.now(UTC) - timedelta(hours=2)
    now = datetime.now(UTC)

    def llm(session_id, at):
        return {
            "type": "llm.call",
            "session_id": session_id,
            "call_id": f"{session_id}-1",
            "model": "claude-opus-5-5",
            "occurred_at": at.isoformat(),
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }

    def start(session_id, at):
        return {"type": "session.start", "session_id": session_id, "occurred_at": at.isoformat()}

    ingest(
        c,
        key,
        [
            start("quiet", old),
            llm("quiet", old + timedelta(minutes=5)),
            start("busy", now),
            llm("busy", now),
            start("empty", now),
        ],
    )

    def listed(**params):
        page = c.get("/v1/sessions", headers=admin, params=params).json()
        return {s["external_id"]: s for s in page["sessions"]}

    sessions = listed()
    assert sessions["quiet"]["status"] == "idle"
    assert sessions["quiet"]["duration_ms"] == 5 * 60 * 1000  # to its last activity
    assert sessions["busy"]["status"] == "active" and sessions["busy"]["duration_ms"] is None
    assert set(listed(status="active")) == {"busy", "empty"}
    assert set(listed(status="idle")) == {"quiet"}
    assert set(listed(include_empty="false")) == {"quiet", "busy"}

    # New activity makes an idle session active again.
    ingest(c, key, [{**llm("quiet", now), "call_id": "quiet-2"}])
    assert listed()["quiet"]["status"] == "active"
