"""Audit graph includes the same governance literals used in validation."""

from __future__ import annotations

from tests.conftest import classified_factory


async def test_audit_records_user_context_and_code_fields(validator, audit_trail) -> None:
    ca = classified_factory(
        action_types=["aegis:FileAccessAction"],
        risk_level="aegis:LowRisk",
        tool_args={"path": "/docs/readme.md"},
        user_id="u1",
        involves_amount=None,
    )
    decision = await validator.validate_action(ca)

    await audit_trail.record(decision)
    ttl = await audit_trail.export_turtle()
    assert "hasUserContext" in ttl
    assert "targetPath" in ttl
