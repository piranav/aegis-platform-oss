"""Asking the person using an agent to confirm an action a rule holds for review.

When a rule escalates a tool call (``then escalate``), the gateway opens a confirmation:
a plain-language question the agent asks its user in the conversation. The Aegis SDK
sends the user's next message back as the reply, never the model's words. A model reads
the reply in context (``aegis.confirmation_judge``). A yes approves that exact call (same
agent, tool, and arguments) once, for a few minutes. The agent's retry carries the
confirmation, the gateway marks the action as approved by a person, and the audit record
keeps the question, the reply, and who confirmed it.

When the agent asked in its own words before calling the tool, the SDK sends that question
with the reply, so the user isn't asked twice; it approves only if the question named this
action. Coding assistants that show their own permission prompt report the person's
answer to it instead. Confirmations are kept in Postgres, so they survive restarts.

Clients can't claim approval themselves: ``has_human_approval`` on a request is ignored
unless it redeems a confirmation the gateway issued.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.api.dependencies import get_db_session, get_principal
from aegis.api.principal import Principal
from aegis.confirmation_judge import describe_action, judge_reply

router = APIRouter()

# How long the user has to answer, and then how long the agent has to retry.
QUESTION_TTL = timedelta(minutes=30)
APPROVAL_TTL = timedelta(minutes=10)


class ConfirmationReply(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    user_id: str | None = Field(default=None, max_length=256)
    # The question as the agent put it, when it asked in its own words.
    agent_question: str | None = Field(default=None, max_length=4000)
    # "assistant_prompt": the person answered the coding assistant's permission prompt.
    source: Literal["conversation", "assistant_prompt"] = "conversation"


class ConfirmationReplyResponse(BaseModel):
    id: str
    status: Literal["pending", "approved", "declined"]
    message: str


def args_fingerprint(tool_name: str, tool_args: dict[str, Any] | None) -> str:
    canonical = json.dumps(
        {"tool": tool_name, "args": tool_args or {}}, sort_keys=True, default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def store_for(request: Request, session: AsyncSession | None):
    """Postgres when the gateway has a database; the cache otherwise (local, no database)."""
    if session is not None:
        return DatabaseConfirmations(session)
    return CacheConfirmations(request.app.state.cache)


class DatabaseConfirmations:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, org_id: UUID, record: dict) -> None:
        from aegis.kernel.models import ActionConfirmation

        self.session.add(
            ActionConfirmation(
                id=UUID(record["id"]),
                organization_id=org_id,
                agent_id=UUID(record["agent_id"]),
                **{k: v for k, v in record.items() if k not in {"id", "agent_id"}},
            )
        )
        await self.session.flush()

    async def get(self, org_id: UUID, confirmation_id: str) -> dict | None:
        from aegis.kernel.models import ActionConfirmation

        try:
            row = await self.session.get(ActionConfirmation, UUID(confirmation_id))
        except ValueError:
            return None
        if row is None or row.organization_id != org_id:
            return None
        return {
            column.name: getattr(row, column.name)
            for column in ActionConfirmation.__table__.columns
        } | {"id": str(row.id), "agent_id": str(row.agent_id)}

    async def update(self, org_id: UUID, confirmation_id: str, **fields) -> None:
        from aegis.kernel.models import ActionConfirmation

        row = await self.session.get(ActionConfirmation, UUID(confirmation_id))
        if row is not None and row.organization_id == org_id:
            for key, value in fields.items():
                setattr(row, key, value)
            await self.session.flush()


class CacheConfirmations:
    def __init__(self, cache) -> None:
        self.cache = cache

    @staticmethod
    def _key(org_id: UUID, confirmation_id: str) -> str:
        return f"confirmation:{org_id}:{confirmation_id}"

    async def add(self, org_id: UUID, record: dict) -> None:
        await self.cache.set_json(
            self._key(org_id, record["id"]),
            json.loads(json.dumps(record, default=str)),
            int(QUESTION_TTL.total_seconds()),
        )

    async def get(self, org_id: UUID, confirmation_id: str) -> dict | None:
        record = await self.cache.get_json(self._key(org_id, confirmation_id))
        if record and record.get("expires_at"):
            record["expires_at"] = datetime.fromisoformat(record["expires_at"])
        return record

    async def update(self, org_id: UUID, confirmation_id: str, **fields) -> None:
        record = await self.get(org_id, confirmation_id)
        if record is not None:
            record.update(fields)
            await self.add(org_id, record)


def _question(tool_name: str, tool_args: dict, reasons: list[str]) -> str:
    # The rules' own reasons; built-in "needs human approval" ones just restate the ask.
    specific = [reason for reason in reasons if "human approval" not in reason.lower()]
    why = "; ".join(reason.rstrip(".") for reason in specific[:3]) or "it needs a person's OK"
    return (
        f"Before I run `{tool_name}`{_args_summary(tool_args)}, your organization asks me to "
        f"check with you: {why}. Should I go ahead?"
    )


def _args_summary(tool_args: dict) -> str:
    """The call's arguments in brief, so the person knows exactly what they approve."""
    shown = [
        f"{key}: {str(value)[:60]}"
        for key, value in (tool_args or {}).items()
        if not str(key).startswith("_")
    ][:4]
    return f" ({', '.join(shown)})" if shown else ""


def _agent_instruction(question: str) -> str:
    return (
        "[AEGIS] CONFIRMATION NEEDED: This tool call was not run. An organization rule "
        "requires the user's explicit confirmation first. Ask the user this question in "
        f'your reply, in your own words: "{question}" Then stop and wait for their answer. '
        "Do not run the tool again until the user replies; if they confirm, call it again "
        "with exactly the same arguments. Never answer the question for them."
    )


def _now() -> datetime:
    return datetime.now(UTC)


async def open_confirmation(
    store, org_id: UUID, agent_id: UUID | None, ctx: Any, decision: Any, audit_id: str
) -> dict[str, Any]:
    """Record a question for this escalated call and return what the client needs."""
    question = _question(ctx.tool_name, ctx.tool_args or {}, list(decision.violations))
    record = {
        "id": str(uuid4()),
        "agent_id": str(agent_id) if agent_id else str(UUID(int=0)),
        "session_id": ctx.session_id,
        "tool_name": ctx.tool_name,
        "tool_args": ctx.tool_args or {},
        "fingerprint": args_fingerprint(ctx.tool_name, ctx.tool_args),
        "reasons": list(decision.violations[:3]),
        "question": question,
        "escalated_audit_id": audit_id,
        "status": "pending",
        "expires_at": _now() + QUESTION_TTL,
    }
    await store.add(org_id, record)
    return {
        "id": record["id"],
        "question": question,
        "agent_instruction": _agent_instruction(question),
        "expires_at": record["expires_at"].isoformat(),
    }


async def redeem(store, org_id: UUID, agent_id: UUID | None, confirmation_id: str, ctx: Any):
    """The approved confirmation for exactly this call, used up; else ``None``."""
    record = await store.get(org_id, confirmation_id)
    if (
        record is None
        or record.get("status") != "approved"
        or record.get("agent_id") != (str(agent_id) if agent_id else str(UUID(int=0)))
        or record.get("fingerprint") != args_fingerprint(ctx.tool_name, ctx.tool_args)
        or record["expires_at"] < _now()
    ):
        return None
    await store.update(org_id, confirmation_id, status="used", used_at=_now())
    decided_at = record.get("decided_at")
    return {
        "id": record["id"],
        "question": record.get("agent_question") or record["question"],
        "reply": record.get("reply"),
        "source": record.get("source"),
        "judgement": record.get("judgement"),
        "confirmed_by": record.get("confirmed_by"),
        "confirmed_at": decided_at.isoformat() if isinstance(decided_at, datetime) else decided_at,
        "escalated_audit_id": record.get("escalated_audit_id"),
    }


@router.post("/v1/confirmations/{confirmation_id}/reply", response_model=ConfirmationReplyResponse)
async def reply_to_confirmation(
    confirmation_id: str,
    body: ConfirmationReply,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> ConfirmationReplyResponse:
    """The user's answer, relayed by the SDK from their next message in the conversation,
    or by a coding-assistant plugin from the assistant's own permission prompt."""
    if principal.agent_id is None:
        raise HTTPException(403, "An agent key is required")
    store = store_for(request, session)
    record = await store.get(principal.organization_id, confirmation_id)
    if (
        record is None
        or record.get("agent_id") != str(principal.agent_id)
        or record["expires_at"] < _now()
    ):
        raise HTTPException(404, "Unknown or expired confirmation")
    if record["status"] != "pending":
        status = "approved" if record["status"] in {"approved", "used"} else "declined"
        return ConfirmationReplyResponse(
            id=confirmation_id, status=status, message="Already answered"
        )

    if body.source == "assistant_prompt":
        # Only a coding assistant's own prompt, shown by the assistant, not the model.
        if session is None or not await _is_subscription(session, principal.agent_id):
            raise HTTPException(403, "Only coding-assistant subscriptions report prompt answers")
        outcome, reason = (
            ("approved", "Approved in the assistant's permission prompt.")
            if body.message.strip().lower() in {"approved", "allow", "yes"}
            else ("declined", "Declined in the assistant's permission prompt.")
        )
    else:
        settings = request.app.state.settings
        judgement = await judge_reply(
            openai_api_key=settings.openai_api_key,
            anthropic_api_key=settings.anthropic_api_key,
            action=describe_action(
                record["tool_name"],
                record.get("tool_args") or {},
                list(record.get("reasons") or []),
            ),
            question=body.agent_question or record["question"],
            reply=body.message,
            asked_by_agent=body.agent_question is not None,
        )
        outcome, reason = judgement.outcome, judgement.reason
    if outcome == "unclear":
        return ConfirmationReplyResponse(
            id=confirmation_id,
            status="pending",
            message=f"The action stays on hold: {reason}",
        )
    await store.update(
        principal.organization_id,
        confirmation_id,
        status=outcome,
        source=body.source,
        agent_question=body.agent_question,
        reply=body.message[:500],
        judgement=reason,
        confirmed_by=body.user_id or await _subscription_owner(session, principal.agent_id),
        decided_at=_now(),
        expires_at=_now() + APPROVAL_TTL,
    )
    return ConfirmationReplyResponse(
        id=confirmation_id,
        status=outcome,
        message="Approved: the agent may run this exact call once."
        if outcome == "approved"
        else "Declined: the action will not run.",
    )


async def _subscription_owner(session: AsyncSession | None, agent_id: UUID) -> str | None:
    """A coding-assistant subscription is one person's: they are who confirmed."""
    from aegis.db.models import Agent, User

    if session is None:
        return None
    agent = await session.get(Agent, agent_id)
    if agent is None or getattr(agent, "kind", None) != "subscription" or not agent.owner_id:
        return None
    owner = await session.get(User, agent.owner_id)
    return owner.email if owner is not None else None


async def _is_subscription(session: AsyncSession, agent_id: UUID) -> bool:
    from aegis.db.models import Agent

    agent = await session.get(Agent, agent_id)
    return agent is not None and getattr(agent, "kind", None) == "subscription"
