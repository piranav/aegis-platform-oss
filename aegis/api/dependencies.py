"""FastAPI dependency helpers."""

from __future__ import annotations

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.api.principal import Principal


def get_principal(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return principal


def require_admin(request: Request) -> Principal:
    principal = get_principal(request)
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        if kernel.is_admin:
            return principal
        raise HTTPException(status_code=403, detail="Admin access is required")
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Admin role is required")
    return principal


async def require_rule_author(request: Request) -> Principal:
    """The Assistant drafts rules, so anyone who may write or edit rules can use it."""
    principal = get_principal(request)
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        if await kernel.can_author_rules():
            return principal
        raise HTTPException(status_code=403, detail="Rule authoring access is required")
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Admin role is required")
    return principal


def get_db_session(request: Request) -> AsyncSession | None:
    return getattr(request.state, "db", None)
