"""Constraint-selection provenance must follow its own request, not the shared validator."""

from __future__ import annotations

import asyncio
from uuid import UUID

import pytest
from rdflib import Graph

from aegis.compiler import compile_dsl
from aegis.engine import PolicyEngine
from aegis.kernel.constraints import normalize, selector_metadata
from aegis.kernel.service import ProvenanceSink, ScopedValidator
from aegis.types import ActionContext, ClassifiedAction

AGENT_ID = UUID("30000000-0000-0000-0000-000000000002")
ACTION_TYPES = {"database_query": "aegis:DatabaseQuery", "payments": "aegis:MoneyTransfer"}
CONSTRAINTS = {
    "db-rule": 'constraint "db"\n when DatabaseQuery\n then deny',
    "pay-rule": 'constraint "pay"\n when MoneyTransfer\n then deny',
}


class ToolClassifier:
    async def classify(self, ctx: ActionContext) -> ClassifiedAction:
        return ClassifiedAction(
            context=ctx,
            action_types=[ACTION_TYPES[ctx.tool_name]],
            risk_level="aegis:LowRisk",
        )


class RecordingSink:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event) -> None:
        self.events.append(event)


@pytest.mark.asyncio
async def test_concurrent_evaluations_publish_their_own_selection(memory_backend, tenant_id):
    turtles = {rule_id: compile_dsl(source) for rule_id, source in CONSTRAINTS.items()}
    manifest = [
        {
            "rule_id": rule_id,
            "version": 1,
            "normalized": selector_metadata(normalize(Graph().parse(data=ttl, format="turtle"))),
        }
        for rule_id, ttl in turtles.items()
    ]

    async def load_selected(selected):
        return [turtles[item["rule_id"]] for item in selected]

    # One validator shared by both requests, as for a single tenant.
    validator = ScopedValidator(memory_backend, tenant_id)
    await validator.load()
    validator.configure_registry(manifest, load_selected)

    # Hold the database request's audit write until the payments request has made its
    # own selection, so the database event is published after the shared validator has
    # moved on to the other request.
    payments_selected = asyncio.Event()
    select_constraints = validator.select_constraints

    async def select_and_signal(classified, data_graph, phase):
        selection = await select_constraints(classified, data_graph, phase)
        if classified.context.tool_name == "payments":
            payments_selected.set()
        return selection

    validator.select_constraints = select_and_signal

    sink = RecordingSink()
    engine = PolicyEngine(
        classifier=ToolClassifier(),
        validator=validator,
        audit_sink=ProvenanceSink(sink, {"unit_id": "unit"}),
    )
    record = engine.audit.record

    async def gated_record(decision):
        if decision.action.context.tool_name == "database_query":
            await asyncio.wait_for(payments_selected.wait(), timeout=10)
        return await record(decision)

    engine.audit.record = gated_record

    def ctx(tool_name):
        return ActionContext(agent_name="agent", tool_name=tool_name, tool_args={})

    await asyncio.gather(
        engine.evaluate(ctx("database_query"), audit_agent_id=AGENT_ID),
        engine.evaluate(ctx("payments"), audit_agent_id=AGENT_ID),
    )

    assert payments_selected.is_set()
    assert sorted(event.tool_name for event in sink.events) == ["database_query", "payments"]
    selected = {
        event.tool_name: [
            item["id"] for item in event.full_payload["kernel"]["constraint_selection"]["selected"]
        ]
        for event in sink.events
    }
    assert selected == {"database_query": ["db-rule"], "payments": ["pay-rule"]}
    assert all(
        event.full_payload["kernel"]["constraint_selection"]["phase"] == "input"
        for event in sink.events
    )
