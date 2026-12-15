"""Invite-only organization signup.

When ``AEGIS_SIGNUP_MODE=invite`` (the default), creating a new organization requires a signup
code. Platform administrators (``AEGIS_PLATFORM_ADMIN_EMAILS``) issue codes from the dashboard
or ``python -m scripts.signup_codes``. People joining an existing organization use that
organization's emailed invitation instead and never need a code.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from aegis.api.dependencies import get_principal
from aegis.api.principal import Principal
from aegis.db.models import SignupCode, SignupCodeRedemption

router = APIRouter(prefix="/v1")

# Crockford-style alphabet: no 0/O or 1/I/L confusion when codes are read aloud or retyped.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
INVALID = "This invite code isn't valid. Check it, or ask for a new one."


def generate_code() -> str:
    groups = ["".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3)]
    return "AEG-" + "-".join(groups)  # ~59 bits of randomness


def normalize(code: str) -> str:
    cleaned = "".join(ch for ch in code.upper() if ch.isalnum())
    return cleaned[3:] if cleaned.startswith("AEG") else cleaned


def code_hash(code: str) -> str:
    return sha256(normalize(code).encode()).hexdigest()


def hint(code: str) -> str:
    return code[:8] + "…"


async def redeem(session, code: str | None, email: str, organization_id: UUID | None) -> None:
    """Check a code and record this email's use of it, inside the signup transaction.

    Every failure gives the same answer so codes can't be probed. Restarting signup with the
    same email doesn't use the code up twice.
    """

    if not code or not normalize(code):
        raise HTTPException(status_code=403, detail="An invite code is required to sign up")
    row = await session.scalar(
        select(SignupCode).where(SignupCode.code_hash == code_hash(code)).with_for_update()
    )
    now = datetime.now(UTC)
    if (
        row is None
        or row.revoked_at is not None
        or (row.expires_at is not None and row.expires_at <= now)
        or (row.email is not None and row.email != email)
    ):
        raise HTTPException(status_code=403, detail=INVALID)
    existing = await session.scalar(
        select(SignupCodeRedemption).where(
            SignupCodeRedemption.code_id == row.id, SignupCodeRedemption.email == email
        )
    )
    if existing is not None:
        return
    used = await session.scalar(select(func.count()).where(SignupCodeRedemption.code_id == row.id))
    if used >= row.max_uses:
        raise HTTPException(status_code=403, detail=INVALID)
    session.add(SignupCodeRedemption(code_id=row.id, email=email, organization_id=organization_id))


async def create_code(
    session,
    *,
    email: str | None = None,
    label: str | None = None,
    max_uses: int = 1,
    expires_in_days: int | None = 14,
    created_by: str | None = None,
) -> tuple[SignupCode, str]:
    code = generate_code()
    row = SignupCode(
        code_hash=code_hash(code),
        hint=hint(code),
        label=label,
        email=email.strip().lower() if email else None,
        max_uses=max_uses,
        expires_at=datetime.now(UTC) + timedelta(days=expires_in_days)
        if expires_in_days
        else None,
        created_by=created_by,
    )
    session.add(row)
    await session.flush()
    return row, code


def signup_link(settings, code: str) -> str:
    return f"{settings.dashboard_url}/signup?code={code}"


# ---------------------------------------------------------------------------------- routes


def require_platform_admin(request: Request) -> Principal:
    principal = get_principal(request)
    admins = request.app.state.settings.platform_admin_emails
    if principal.kind != "jwt" or (principal.subject or "").lower() not in admins:
        raise HTTPException(status_code=403, detail="Platform administrator access is required")
    return principal


def _factory(request: Request):
    factory = request.app.state.session_factory
    if factory is None:
        raise HTTPException(status_code=503, detail="Database is required")
    return factory


@router.get("/auth/signup/config")
async def signup_config(request: Request):
    """Public: tells the signup page whether an invite code is needed."""
    return {"signup_mode": request.app.state.settings.signup_mode}


@router.get("/platform/me")
async def platform_me(request: Request, principal: Principal = Depends(get_principal)):
    settings = request.app.state.settings
    return {
        "is_platform_admin": principal.kind == "jwt"
        and (principal.subject or "").lower() in settings.platform_admin_emails,
        "signup_mode": settings.signup_mode,
    }


def _payload(row: SignupCode, redemptions: list[SignupCodeRedemption]) -> dict:
    now = datetime.now(UTC)
    if row.revoked_at:
        status = "revoked"
    elif row.expires_at and row.expires_at <= now:
        status = "expired"
    elif len(redemptions) >= row.max_uses:
        status = "used"
    else:
        status = "active"
    return {
        "id": str(row.id),
        "hint": row.hint,
        "label": row.label,
        "email": row.email,
        "max_uses": row.max_uses,
        "uses": len(redemptions),
        "redeemed_by": [r.email for r in redemptions],
        "status": status,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/platform/signup-codes")
async def list_codes(request: Request, _: Principal = Depends(require_platform_admin)):
    async with _factory(request)() as session:
        rows = list(
            await session.scalars(select(SignupCode).order_by(SignupCode.created_at.desc()))
        )
        redemptions = list(await session.scalars(select(SignupCodeRedemption)))
    return [_payload(r, [x for x in redemptions if x.code_id == r.id]) for r in rows]


class CodeInput(BaseModel):
    email: str | None = Field(default=None, max_length=254)
    label: str | None = Field(default=None, max_length=120)
    max_uses: int = Field(default=1, ge=1, le=1000)
    expires_in_days: int | None = Field(default=14, ge=1, le=365)
    send_email: bool = True


@router.post("/platform/signup-codes", status_code=201)
async def issue_code(
    body: CodeInput, request: Request, principal: Principal = Depends(require_platform_admin)
):
    settings = request.app.state.settings
    email = body.email.strip().lower() if body.email else None
    if email is not None and "@" not in email:
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    async with _factory(request)() as session:
        async with session.begin():
            row, code = await create_code(
                session,
                email=email,
                label=body.label,
                max_uses=body.max_uses,
                expires_in_days=body.expires_in_days,
                created_by=principal.subject,
            )
            payload = _payload(row, [])
    emailed, error = False, None
    if email and body.send_email:
        try:
            await request.app.state.email_service.send_signup_code(
                to=email,
                code=code,
                link=signup_link(settings, code),
                expires_at=row.expires_at,
            )
            emailed = True
        except Exception as exc:  # the code still works; show it to the admin instead
            error = str(exc)[:300]
    return {
        **payload,
        "code": code,
        "link": signup_link(settings, code),
        "emailed": emailed,
        "delivery_error": error,
    }


@router.delete("/platform/signup-codes/{code_id}")
async def revoke_code(
    code_id: UUID, request: Request, _: Principal = Depends(require_platform_admin)
):
    async with _factory(request)() as session:
        async with session.begin():
            row = await session.get(SignupCode, code_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Signup code not found")
            row.revoked_at = row.revoked_at or datetime.now(UTC)
            redemptions = list(
                await session.scalars(
                    select(SignupCodeRedemption).where(SignupCodeRedemption.code_id == row.id)
                )
            )
            return _payload(row, redemptions)
