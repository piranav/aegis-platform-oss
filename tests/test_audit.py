"""Tests for the RDF audit trail and SPARQL queries."""

from __future__ import annotations

from datetime import UTC, datetime

from aegis.audit import AuditTrail
from aegis.types import (
    ActionContext,
    ClassifiedAction,
    DecisionVerdict,
    GovernanceDecision,
)


def _decision(
    *,
    tool: str = "some_tool",
    agent: str = "test-agent",
    verdict: DecisionVerdict = DecisionVerdict.ALLOW,
    violations: list[str] | None = None,
    risk: str = "aegis:LowRisk",
    action_types: list[str] | None = None,
) -> GovernanceDecision:
    ctx = ActionContext(
        agent_name=agent,
        tool_name=tool,
        tool_args={"key": "value"},
        user_id="user-1",
        timestamp=datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC),
    )
    classified = ClassifiedAction(
        context=ctx,
        action_types=action_types or ["aegis:Action"],
        risk_level=risk,
        reasoning="test reasoning",
    )
    return GovernanceDecision(
        action=classified,
        allowed=verdict == DecisionVerdict.ALLOW,
        violations=violations or [],
        decision=verdict,
    )


class TestRecordAndQuery:
    async def test_independent_trails_do_not_reuse_persistent_action_ids(self, audit_trail):
        other = AuditTrail(audit_trail.storage_backend, audit_trail.tenant_id)
        first = await audit_trail.record(_decision(tool="first"))
        second = await other.record(_decision(tool="second"))
        assert first != second
        rows = await audit_trail.query(
            "PREFIX aegis: <http://aegis.dev/ontology#> "
            "SELECT ?a WHERE { ?a aegis:toolName ?tool }"
        )
        assert len(rows) == 2

    async def test_query_tool_name(self, audit_trail: AuditTrail):
        await audit_trail.record(_decision(tool="send_email"))

        rows = await audit_trail.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?tool WHERE { ?a aegis:toolName ?tool }
            """
        )

        assert len(rows) == 1
        assert rows[0]["tool"] == "send_email"

    async def test_query_agent_name(self, audit_trail: AuditTrail):
        await audit_trail.record(_decision(agent="finance-bot"))

        rows = await audit_trail.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?agent WHERE { ?a aegis:performedBy ?agent }
            """
        )

        assert len(rows) == 1
        assert rows[0]["agent"] == "finance-bot"


class TestQueryViolations:
    async def test_denied_action_appears_in_violations(self, audit_trail: AuditTrail):
        await audit_trail.record(
            _decision(
                tool="delete_all",
                verdict=DecisionVerdict.DENY,
                violations=["Destructive action denied"],
            )
        )

        rows = await audit_trail.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?tool ?violation
            WHERE {
                ?a aegis:toolName ?tool ;
                   aegis:violatesPolicy ?violation ;
                   aegis:hasDecision aegis:Deny .
            }
            """
        )

        assert len(rows) == 1
        assert rows[0]["tool"] == "delete_all"
        assert "denied" in rows[0]["violation"].lower()

    async def test_escalated_action_appears(self, audit_trail: AuditTrail):
        await audit_trail.record(
            _decision(
                tool="modify_account",
                verdict=DecisionVerdict.ESCALATE,
                violations=["Requires human approval"],
            )
        )

        rows = await audit_trail.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?tool
            WHERE {
                ?a aegis:toolName ?tool ;
                   aegis:hasDecision aegis:Escalate .
            }
            """
        )

        assert len(rows) == 1
        assert rows[0]["tool"] == "modify_account"


class TestExportAndCounting:
    async def test_export_turtle(self, audit_trail: AuditTrail):
        await audit_trail.record(_decision(tool="tool_a"))
        await audit_trail.record(_decision(tool="tool_b"))

        turtle = await audit_trail.export_turtle()

        assert isinstance(turtle, str)
        assert "tool_a" in turtle
        assert "tool_b" in turtle

    async def test_multiple_decisions_counted(self, audit_trail: AuditTrail):
        await audit_trail.record(_decision(tool="t1", verdict=DecisionVerdict.ALLOW))
        await audit_trail.record(
            _decision(tool="t2", verdict=DecisionVerdict.DENY, violations=["v1"])
        )
        await audit_trail.record(
            _decision(tool="t3", verdict=DecisionVerdict.ESCALATE, violations=["v2"])
        )

        assert len(audit_trail) == 3

        rows = await audit_trail.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?tool WHERE { ?a aegis:toolName ?tool }
            """
        )
        assert len(rows) == 3

    async def test_only_violations_returned(self, audit_trail: AuditTrail):
        await audit_trail.record(_decision(tool="ok_tool", verdict=DecisionVerdict.ALLOW))
        await audit_trail.record(
            _decision(
                tool="bad_tool",
                verdict=DecisionVerdict.DENY,
                violations=["Policy X violated"],
            )
        )

        rows = await audit_trail.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?tool ?violation
            WHERE {
                ?a aegis:toolName ?tool ;
                   aegis:violatesPolicy ?violation ;
                   aegis:hasDecision aegis:Deny .
            }
            """
        )

        assert len(rows) == 1
        assert rows[0]["tool"] == "bad_tool"
