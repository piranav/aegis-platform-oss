"""Token drivers per UTC day of the model calls, so usage windows count calls by when
they happened. Existing drivers are recomputed from the stored calls and tool links."""

import sqlalchemy as sa
from alembic import op

revision = "0021_token_driver_days"
down_revision = "0020_rule_descriptions"
branch_labels = None
depends_on = None

TABLE = "session_token_drivers"
OLD_KEY = ["organization_id", "session_id", "driver", "component_identity", "model"]


def upgrade():
    # Drivers are derived data: rebuild them rather than guess each row's day.
    op.execute(f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"DELETE FROM {TABLE}")
    # 0015 creates the table from the current model, so a fresh database has the column.
    op.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS day DATE NOT NULL")
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS uq_session_token_drivers_row")
    op.create_unique_constraint("uq_session_token_drivers_row", TABLE, [*OLD_KEY, "day"])
    _recompute(op.get_bind())
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade():
    op.execute(f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"DELETE FROM {TABLE}")
    op.drop_constraint("uq_session_token_drivers_row", TABLE, type_="unique")
    op.drop_column(TABLE, "day")
    op.create_unique_constraint("uq_session_token_drivers_row", TABLE, OLD_KEY)
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    # Rows come back the next time each session reports telemetry.


def _recompute(bind) -> None:
    from aegis.telemetry.models import AgentSession, LlmCall, LlmToolCall
    from aegis.tokenomics.attribution import CallRow, ToolRow, attribute
    from aegis.tokenomics.models import SessionTokenDriver
    from aegis.tokenomics.service import ComponentResolver

    calls_t, tools_t, sessions_t = LlmCall.__table__, LlmToolCall.__table__, AgentSession.__table__
    for table in (calls_t, tools_t, sessions_t):
        op.execute(f"ALTER TABLE {table.name} NO FORCE ROW LEVEL SECURITY")
    resolve = ComponentResolver()
    sessions = bind.execute(
        sa.select(
            sessions_t.c.organization_id,
            sessions_t.c.id,
            sessions_t.c.agent_id,
            sessions_t.c.unit_id,
        ).where(sessions_t.c.llm_call_count > 0)
    ).all()
    for org_id, session_id, agent_id, unit_id in sessions:
        calls = [
            CallRow(
                id=c.id,
                external_id=c.external_id,
                occurred_at=c.occurred_at,
                model=c.model,
                provider=c.provider,
                input_tokens=c.input_tokens,
                output_tokens=c.output_tokens,
                cache_read_tokens=c.cache_read_tokens,
                cache_write_tokens=c.cache_write_tokens,
                parent_tool_call_id=c.parent_tool_call_id,
            )
            for c in bind.execute(
                sa.select(calls_t).where(
                    calls_t.c.organization_id == org_id, calls_t.c.session_id == session_id
                )
            )
        ]
        tools = [
            ToolRow(
                external_id=t.external_id,
                name=t.name,
                target=t.target,
                component=t.component,
                requested_by=t.requested_by,
                consumed_by=t.consumed_by,
                result_tokens=t.result_tokens,
            )
            for t in bind.execute(
                sa.select(tools_t).where(
                    tools_t.c.organization_id == org_id, tools_t.c.session_id == session_id
                )
            )
        ]
        totals = attribute(calls, tools, resolve)
        if not totals:
            continue
        bind.execute(
            sa.insert(SessionTokenDriver.__table__),
            [
                {
                    "organization_id": org_id,
                    "session_id": session_id,
                    "agent_id": agent_id,
                    "unit_id": unit_id,
                    "driver": t.driver,
                    "component_identity": t.path.identity,
                    "component_kind": t.path.leaf.kind.value,
                    "component_path": t.path.display,
                    "model": t.model,
                    "day": t.day,
                    "provider": t.provider,
                    "tool_calls": t.tool_calls,
                    "model_calls": len(t.calls),
                    "result_tokens": t.result_tokens,
                    "input_tokens": t.input_tokens,
                    "cached_input_tokens": t.cached_input_tokens,
                    "cache_write_tokens": t.cache_write_tokens,
                    "output_tokens": t.output_tokens,
                }
                for t in totals
            ],
        )
    for table in (calls_t, tools_t, sessions_t):
        op.execute(f"ALTER TABLE {table.name} FORCE ROW LEVEL SECURITY")
