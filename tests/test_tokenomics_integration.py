"""Database-backed token attribution: ingest links, reports, prices, and scoping.

Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

from datetime import UTC, datetime, timedelta

import pytest

from tests.test_kernel_integration import URL, platform, setup_teams  # noqa: F401
from tests.test_telemetry_integration import create_agent, ingest

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)


def llm(call_id, seconds, *, inp, cached=0, out=50, model="claude-opus-5-5", **extra):
    return {
        "type": "llm.call",
        "session_id": "run-1",
        "call_id": call_id,
        "model": model,
        "occurred_at": (T0 + timedelta(seconds=seconds)).isoformat(),
        "usage": {"input_tokens": inp, "cache_read_tokens": cached, "output_tokens": out},
        **extra,
    }


SESSION = [
    llm("m1", 1, inp=2_000, tool_calls=[{"id": "t1", "name": "mcp__github__search_code"}]),
    llm(
        "m2",
        2,
        inp=10_000,
        cached=8_000,
        tool_results=[{"id": "t1", "tokens": 6_000}],
        tool_calls=[{"id": "task1", "name": "Task", "target": "Explore"}],
    ),
    llm("s1", 3, inp=3_000, out=400, model="claude-haiku-4-5", parent_tool_call_id="task1"),
    llm("m3", 4, inp=12_000, cached=12_000, tool_results=[{"id": "task1", "tokens": 500}]),
]


def by_component(report):
    return {(d["component_path"], d["driver"], d["model"]): d for d in report["drivers"]}


def test_token_drivers_end_to_end(platform):  # noqa: F811
    c, admin, dev, a, b, *_ = setup_teams(platform)
    agent_id, key = create_agent(c, admin, "research-agent", a)
    ingest(c, key, SESSION[:2])  # links arrive across batches and in any order
    ingest(c, key, SESSION[2:])
    ingest(c, key, SESSION)  # a retried batch changes nothing

    session_id = c.get("/v1/sessions", headers=admin).json()["sessions"][0]["id"]
    report = c.get(f"/v1/sessions/{session_id}/token-drivers", headers=admin).json()
    rows = by_component(report)

    github = rows[("github / search_code", "tool_results", "claude-opus-5-5")]
    assert github["estimated"] and github["tool_calls"] == 1
    # Read by m2 (80% cached) and m3 (all cached), 6k each time.
    assert github["tokens"]["input_tokens"] == pytest.approx(12_000, abs=1)
    assert github["tokens"]["cached_input_tokens"] == pytest.approx(10_800, abs=1)
    assert float(github["cost_usd"]) > 0
    assert github["cheaper_model"] == "claude-sonnet-5-5"
    assert "long_lived_results" not in github["hints"]

    explore = rows[("Explore", "delegated", "claude-haiku-4-5")]
    assert not explore["estimated"]
    assert (explore["tokens"]["input_tokens"], explore["tokens"]["output_tokens"]) == (3_000, 400)
    assert "delegated" in explore["hints"]
    assert report["total_tokens"]["input_tokens"] == 27_000
    assert {r["model"] for r in report["unattributed"]} == {"claude-opus-5-5"}
    assert 0 < report["attributed_share"] < 1

    agent_view = c.get(f"/v1/telemetry/token-drivers?agent_id={agent_id}", headers=admin).json()
    assert by_component(agent_view).keys() == rows.keys()
    kind_view = c.get("/v1/telemetry/token-drivers?agent_kind=subscription", headers=admin).json()
    assert kind_view["drivers"] == []

    # Teams outside the reader's units see nothing; other units' sessions are 404.
    assert c.get(f"/v1/sessions/{session_id}/token-drivers", headers=dev).status_code == 200
    _, b_key = create_agent(c, admin, "team-b-agent", b)
    ingest(c, b_key, [dict(e, session_id="run-b") for e in SESSION])
    b_session = next(
        s["id"]
        for s in c.get("/v1/sessions", headers=admin).json()["sessions"]
        if s["external_id"] == "run-b"
    )
    assert c.get(f"/v1/sessions/{b_session}/token-drivers", headers=dev).status_code == 404


def test_models_missing_from_the_catalog_stay_unpriced(platform):  # noqa: F811
    c, admin, _dev, a, *_ = setup_teams(platform)
    agent_id, key = create_agent(c, admin, "codex-like", a)
    ingest(
        c,
        key,
        [
            llm(
                "x1",
                1,
                inp=1_000,
                model="gpt-5.2-codex",
                tool_calls=[{"id": "e1", "name": "exec"}],
            ),
            llm(
                "x2",
                2,
                inp=5_000,
                model="gpt-5.2-codex",
                tool_results=[{"id": "e1", "tokens": 4_000}],
            ),
        ],
    )
    view = c.get(f"/v1/telemetry/token-drivers?agent_id={agent_id}", headers=admin).json()
    assert view["unpriced_models"] == ["gpt-5.2-codex"] and view["total_cost_usd"] is None
    assert "unpriced" in view["drivers"][0]["hints"]

    # Prices come from AEGIS's catalog only; organizations can't set or remove them.
    assert c.put(
        "/v1/pricing/models/gpt-5.2-codex", headers=admin, json={"input": 1, "output": 8}
    ).status_code in (404, 405)
    assert c.delete("/v1/pricing/models/gpt-5.2-codex", headers=admin).status_code in (404, 405)
    prices = {p["model"]: p for p in c.get("/v1/pricing/models", headers=admin).json()}
    assert "gpt-5.2-codex" not in prices
    assert prices["claude-opus-5-5"]["source"] == "catalog"


def test_a_resumed_long_session_lists_and_counts_only_its_recent_calls(platform):  # noqa: F811
    """A Codex thread resumed months later: its old calls are history, not this month's
    spend, and its lifetime total passes the per-call token ceiling."""
    c, admin, _dev, a, *_ = setup_teams(platform)
    agent_id, key = create_agent(c, admin, "long-thread", a)
    old = T0 - timedelta(days=60)
    history = [
        {
            **llm(f"old{n}", 0, inp=90_000_000, cached=89_000_000, model="gpt-5.2-codex"),
            "session_id": "thread",
            "occurred_at": (old + timedelta(minutes=n)).isoformat(),
            **({"tool_calls": [{"id": f"e{n}", "name": "exec"}]} if n == 0 else {}),
            **({"tool_results": [{"id": "e0", "tokens": 4_000}]} if n == 1 else {}),
        }
        for n in range(3)
    ]
    recent = {
        **llm("new", 1, inp=20_000, model="gpt-5.2-codex"),
        "session_id": "thread",
        "tool_results": [{"id": "e0", "tokens": 4_000}],
    }
    ingest(c, key, [*history, recent])

    sessions = c.get(f"/v1/sessions?agent_id={agent_id}", headers=admin)
    assert sessions.status_code == 200, sessions.text
    assert sessions.json()["sessions"][0]["usage"]["input_tokens"] == 270_020_000

    month = c.get(f"/v1/telemetry/token-drivers?agent_id={agent_id}", headers=admin).json()
    assert month["total_tokens"]["input_tokens"] == 20_000
    usage = c.get(f"/v1/telemetry/usage?agent_id={agent_id}", headers=admin).json()
    assert usage["totals"]["usage"]["input_tokens"] == 20_000
    since = (old - timedelta(days=1)).isoformat()
    whole = c.get(
        f"/v1/telemetry/token-drivers?agent_id={agent_id}", params={"since": since}, headers=admin
    ).json()
    assert whole["total_tokens"]["input_tokens"] == 270_020_000
