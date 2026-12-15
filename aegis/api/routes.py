"""HTTP route registration for the API gateway."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket
from sqlalchemy import desc, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse, StreamingResponse

from aegis.api.audit_events import AuditEventFilters, AuditEventStore
from aegis.api.auth import (
    AuthError,
    AuthService,
    generate_api_key,
    generate_verification_code,
    hash_password,
    make_dashboard_jwt,
    verify_password,
)
from aegis.api.chat_agent import (
    SanitizedEvent,
    conversation_effort,
    default_model,
    edits_rule,
    sse,
)
from aegis.api.chat_models import CHAT_MODELS, chat_model
from aegis.api.confirmations import open_confirmation
from aegis.api.confirmations import redeem as redeem_confirmation
from aegis.api.confirmations import store_for as confirmation_store
from aegis.api.dependencies import (
    get_db_session,
    get_principal,
    require_admin,
    require_rule_author,
)
from aegis.api.engine import cache_input_decision, load_input_decision
from aegis.api.inventory import record_tool_dependency
from aegis.api.kernel import authorize_agent
from aegis.api.passwords import password_error
from aegis.api.principal import Principal
from aegis.api.rule_authoring import RuleExample
from aegis.api.rules_service import apply_rule_metadata
from aegis.api.schemas import (
    AgentCreateRequest,
    AgentCreateResponse,
    AgentDecisionResponse,
    AgentDecisionsResponse,
    AgentKeyCreateRequest,
    AgentResponse,
    AgentUpdateRequest,
    ApiKeyCreatedResponse,
    ApiKeyResponse,
    AuditEventResponse,
    AuditEventsResponse,
    AuditSparqlRequest,
    AuditSparqlResponse,
    ChatActionApproveRequest,
    ChatActionResponse,
    ChatConversationCreateRequest,
    ChatConversationDetailResponse,
    ChatConversationResponse,
    ChatMessageCreateRequest,
    ChatMessageResponse,
    ChatModelOption,
    DashboardSessionResponse,
    DashboardUserResponse,
    EvaluateRequest,
    EvaluateResultRequest,
    EvaluationResponse,
    KeyRevokeResponse,
    LoginRequest,
    OnboardingCompleteRequest,
    OnboardingCompleteResponse,
    RuleCatalogResponse,
    RuleCreateRequest,
    RuleResponse,
    RuleUpdateRequest,
    SignupResendRequest,
    SignupResendResponse,
    SignupStartRequest,
    SignupStartResponse,
    SignupVerifyRequest,
    ViolationBreakdownItem,
)
from aegis.api.stores import (
    AgentCreate,
    AgentDecisionSummary,
    AgentStore,
    AgentUpdate,
)
from aegis.api.telemetry import ingest_service
from aegis.compiler import DSLParseError
from aegis.db.models import (
    Agent,
    ApiKey,
    ChatAction,
    ChatConversation,
    ChatMessage,
    EmailVerificationCode,
    Organization,
    Rule,
    User,
)
from aegis.db.session import set_current_org
from aegis.kernel.catalog import PLATFORM_PREFIX, from_aegis
from aegis.kernel.models import Membership, RuleAssignment, RuleVersion
from aegis.kernel.service import Kernel, provision_organization
from aegis.kernel.types import KernelError, Resource, permits
from aegis.rule_catalog import catalog_payload

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/v1/auth/signup/start", response_model=SignupStartResponse, status_code=201)
async def signup_start(body: SignupStartRequest, request: Request) -> SignupStartResponse:
    session_factory = request.app.state.session_factory
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is required for signup")
    if not request.app.state.settings.jwt_secret:
        raise HTTPException(status_code=503, detail="AEGIS_JWT_SECRET is required for signup")
    if not request.app.state.email_service.configured:
        raise HTTPException(
            status_code=503, detail="Verification email delivery is not configured"
        )

    email = _normalize_email(body.email)
    organization_name = " ".join(body.organization_name.split())
    if len(organization_name) < 2:
        raise HTTPException(status_code=422, detail="Enter your organization's name")
    if problem := password_error(body.password, email):
        raise HTTPException(status_code=422, detail=problem)
    existing = await _lookup_dashboard_user(session_factory, email)
    if existing is not None and existing.email_verified_at is not None:
        raise HTTPException(status_code=409, detail="An account already exists for this email")

    org_id = existing.organization_id if existing is not None else uuid4()
    user_id = existing.id if existing is not None else uuid4()
    code = generate_verification_code()
    code_hash = hash_password(code)

    async with session_factory() as session:
        async with session.begin():
            await set_current_org(session, org_id)
            if request.app.state.settings.signup_mode == "invite":
                from aegis.api.signup_codes import redeem

                await redeem(session, body.invite_code, email, org_id)
            if existing is None:
                slug = await _unique_org_slug(session, organization_name)
                organization = Organization(
                    id=org_id,
                    name=organization_name,
                    slug=slug,
                    fuseki_dataset=f"tenant-{org_id}",
                    tier="free",
                    settings={"onboarding_complete": False},
                )
                user = User(
                    id=user_id,
                    organization_id=org_id,
                    email=email,
                    password_hash=hash_password(body.password),
                    role="admin",
                )
                session.add_all([organization, user])
                await session.flush()
                await provision_organization(session, org_id, user_id)
            else:
                user = await session.get(User, user_id)
                if user is None:
                    raise HTTPException(status_code=404, detail="Signup record not found")
                user.password_hash = hash_password(body.password)
                await _consume_open_verification_codes(session, user_id)

            session.add(
                EmailVerificationCode(
                    organization_id=org_id,
                    user_id=user_id,
                    email=email,
                    code_hash=code_hash,
                    expires_at=datetime.now(UTC) + timedelta(minutes=15),
                )
            )

    await _deliver_verification_code(request, email, code)
    return SignupStartResponse(email=email, organization_id=org_id)


RESEND_COOLDOWN_SECONDS = 60
MAX_CODES_PER_HOUR = 6


@router.post("/v1/auth/signup/resend", response_model=SignupResendResponse)
async def signup_resend(body: SignupResendRequest, request: Request) -> SignupResendResponse:
    """Send a fresh verification code to an unverified signup, at most once a minute."""

    session_factory = request.app.state.session_factory
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is required for signup")
    email = _normalize_email(body.email)
    row = await _lookup_dashboard_user(session_factory, email)
    if row is None or row.email_verified_at is not None:
        # Same answer either way, so this endpoint doesn't reveal which emails have accounts.
        return SignupResendResponse(email=email, retry_after_seconds=RESEND_COOLDOWN_SECONDS)
    now = datetime.now(UTC)
    code = generate_verification_code()
    async with session_factory() as session:
        async with session.begin():
            await set_current_org(session, row.organization_id)
            recent = list(
                await session.scalars(
                    select(EmailVerificationCode.created_at).where(
                        EmailVerificationCode.user_id == row.id,
                        EmailVerificationCode.created_at > now - timedelta(hours=1),
                    )
                )
            )
            if recent:
                wait = RESEND_COOLDOWN_SECONDS - int((now - max(recent)).total_seconds())
                if wait > 0:
                    raise HTTPException(
                        status_code=429,
                        detail=f"Wait {wait} seconds before requesting another code",
                        headers={"Retry-After": str(wait)},
                    )
            if len(recent) >= MAX_CODES_PER_HOUR:
                raise HTTPException(
                    status_code=429, detail="Too many codes requested. Try again in an hour."
                )
            await _consume_open_verification_codes(session, row.id)
            session.add(
                EmailVerificationCode(
                    organization_id=row.organization_id,
                    user_id=row.id,
                    email=email,
                    code_hash=hash_password(code),
                    expires_at=now + timedelta(minutes=15),
                )
            )
    await _deliver_verification_code(request, email, code)
    return SignupResendResponse(email=email, retry_after_seconds=RESEND_COOLDOWN_SECONDS)


async def _deliver_verification_code(request: Request, email: str, code: str) -> None:
    from aegis.api.email import EmailDeliveryError

    try:
        await request.app.state.email_service.send_verification_code(email=email, code=code)
    except EmailDeliveryError as exc:
        logger.warning("Verification email to %s failed: %s", email, exc)
        raise HTTPException(
            status_code=502,
            detail="We couldn't send the verification email. Check the address and try again.",
        ) from exc


@router.post("/v1/auth/signup/verify", response_model=DashboardSessionResponse)
async def signup_verify(body: SignupVerifyRequest, request: Request) -> DashboardSessionResponse:
    session_factory = request.app.state.session_factory
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is required for signup")
    row = await _lookup_dashboard_user(session_factory, _normalize_email(body.email))
    if row is None:
        raise HTTPException(status_code=404, detail="Signup record not found")

    verification_error = None
    async with session_factory() as session:
        async with session.begin():
            await set_current_org(session, row.organization_id)
            code = await session.scalar(
                select(EmailVerificationCode)
                .where(
                    EmailVerificationCode.user_id == row.id,
                    EmailVerificationCode.consumed_at.is_(None),
                )
                .order_by(desc(EmailVerificationCode.created_at))
                .limit(1)
                .with_for_update()
            )
            if code is None or code.expires_at <= datetime.now(UTC):
                raise HTTPException(status_code=400, detail="Verification code expired")
            if code.attempts >= 5:
                raise HTTPException(status_code=429, detail="Too many verification attempts")
            code.attempts += 1
            if not verify_password(code.code_hash, body.code):
                # Commit the failed attempt before returning an error. Raising
                # inside session.begin() would roll back the attempt counter.
                verification_error = HTTPException(
                    status_code=400, detail="Invalid verification code"
                )
            else:
                code.consumed_at = datetime.now(UTC)
                user = await session.get(User, row.id)
                if user is None:
                    raise HTTPException(status_code=404, detail="Signup record not found")
                user.email_verified_at = datetime.now(UTC)
            await session.flush()

    if verification_error is not None:
        raise verification_error

    refreshed = await _lookup_dashboard_user(session_factory, row.email)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Signup record not found")
    return _dashboard_session(request, refreshed)


@router.post("/v1/auth/login", response_model=DashboardSessionResponse)
async def login(body: LoginRequest, request: Request) -> DashboardSessionResponse:
    session_factory = request.app.state.session_factory
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is required for login")
    row = await _lookup_dashboard_user(session_factory, _normalize_email(body.email))
    if row is None or not verify_password(row.password_hash, body.password):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if row.email_verified_at is None:
        raise HTTPException(status_code=403, detail="Email verification required")
    if row.organization_id is None:
        raise HTTPException(403, "An active organization membership is required")
    return _dashboard_session(request, row)


@router.get("/v1/auth/me", response_model=DashboardUserResponse)
async def me(
    request: Request,
    principal: Principal = Depends(get_principal),
) -> DashboardUserResponse:
    session_factory = request.app.state.session_factory
    if session_factory is None or principal.subject is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    row = await _lookup_dashboard_user(session_factory, principal.subject)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        org = await kernel.session.get(Organization, principal.organization_id)
        response = _dashboard_user_response(row)
        return response.model_copy(
            update={
                "role": principal.role,
                "organization_id": org.id,
                "organization_name": org.name,
                "organization_slug": org.slug,
                "onboarding_complete": bool(org.settings.get("onboarding_complete")),
            }
        )
    return _dashboard_user_response(row)


@router.post("/v1/auth/logout")
async def logout() -> dict[str, bool]:
    return {"ok": True}


@router.post("/v1/auth/audit-stream-token", response_model=DashboardSessionResponse)
async def audit_stream_token(request: Request, principal: Principal = Depends(get_principal)):
    session_factory = request.app.state.session_factory
    if session_factory is None or principal.subject is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    row = await _lookup_dashboard_user(session_factory, principal.subject)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None and not await kernel.allowed_units("audit.read"):
        raise HTTPException(403, "Audit access is required")
    token = make_dashboard_jwt(
        org_id=principal.organization_id,
        user_id=principal.user_id or row.id,
        email=row.email,
        role=principal.role or "viewer",
        secret=request.app.state.settings.jwt_secret,
        issuer=request.app.state.settings.jwt_issuer,
        ttl_seconds=300,
        audience="aegis-audit-stream",
    )
    return DashboardSessionResponse(token=token, user=_dashboard_user_response(row))


async def _touch_subscription(kernel, agent_id) -> None:
    """Evaluations count as plugin liveness; throttled so busy sessions write rarely."""
    await kernel.session.execute(
        text(
            """UPDATE subscriptions SET last_seen_at=now(), last_event='evaluate',
                status=CASE WHEN status IN ('invited', 'disconnected') THEN 'active'
                    ELSE status END,
                disconnected_at=CASE WHEN status='disconnected' THEN NULL
                    ELSE disconnected_at END,
                disconnect_reason=CASE WHEN status='disconnected' THEN NULL
                    ELSE disconnect_reason END,
                reminder_count=CASE WHEN status='disconnected' THEN 0 ELSE reminder_count END
            WHERE organization_id=:org AND agent_id=:agent
                AND (last_seen_at IS NULL OR last_seen_at < now() - interval '5 minutes')"""
        ),
        {"org": kernel.org_id, "agent": agent_id},
    )


async def _record_session_tool_call(request, kernel, agent_id, ctx: EvaluateRequest) -> None:
    """Count the tool call on its session. Telemetry must never fail a governance decision."""
    if not ctx.session_id:
        return
    try:
        async with kernel.session.begin_nested():
            await ingest_service(request, kernel).record_tool_call(
                agent_id, ctx.session_id, ctx.timestamp or datetime.now(UTC)
            )
    except (SQLAlchemyError, LookupError):
        logger.exception(
            "Failed to link tool call to session",
            extra={"tenant_id": str(kernel.org_id), "agent_id": str(agent_id)},
        )


@router.post("/v1/evaluate", response_model=EvaluationResponse)
async def evaluate(
    ctx: EvaluateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> dict:
    kernel = getattr(request.state, "kernel", None)
    if kernel is None and not principal.has_scope("evaluate"):
        raise HTTPException(status_code=403, detail="Missing evaluate scope")
    await _require_active_agent(request, session, principal)
    # Approval comes only from a confirmation the user gave, never from the client's say-so.
    confirmations = confirmation_store(request, session)
    confirmed = (
        await redeem_confirmation(
            confirmations,
            principal.organization_id,
            principal.agent_id,
            ctx.confirmation_id,
            ctx,
        )
        if ctx.confirmation_id
        else None
    )
    ctx = ctx.model_copy(
        update={"has_human_approval": confirmed is not None, "confirmation": confirmed}
    )
    engine = await request.app.state.engine_provider.get_engine(principal.organization_id)
    decision = (
        await kernel.evaluate(principal.agent_id, ctx)
        if kernel is not None
        else await engine.evaluate(ctx, audit_agent_id=principal.agent_id)
    )
    if kernel is not None:
        await _touch_subscription(kernel, principal.agent_id)
        await _record_session_tool_call(request, kernel, principal.agent_id, ctx)
        if ctx.prompt is None:  # Prompt checks are not tool calls; they use no component.
            await record_tool_dependency(
                request,
                kernel,
                principal.agent_id,
                ctx.tool_name,
                ctx.tool_args,
                ctx.timestamp or datetime.now(UTC),
            )
    audit_id = decision.action_id or ""
    if audit_id:
        await cache_input_decision(
            request.app.state.cache,
            request.app.state.settings,
            principal.organization_id,
            audit_id,
            decision,
        )
    if kernel is None and audit_id:
        await request.app.state.cache.set_json(
            f"eval-owner:{principal.organization_id}:{audit_id}",
            {"agent_id": str(principal.agent_id)},
            request.app.state.settings.eval_cache_ttl_seconds,
        )
    payload = decision.model_dump(mode="json")
    payload["audit_id"] = audit_id
    if confirmed is not None and audit_id:
        await confirmations.update(
            principal.organization_id, confirmed["id"], used_audit_id=audit_id
        )
    if decision.decision.value == "escalate" and ctx.prompt is None:
        payload["confirmation"] = await open_confirmation(
            confirmations,
            principal.organization_id,
            principal.agent_id,
            ctx,
            decision,
            audit_id,
        )
    if decision.decision.value != "allow":
        org = await kernel.session.get(Organization, kernel.org_id) if kernel else None
        payload["support_email"] = (org.settings or {}).get("it_contact_email") if org else None
        payload["support_message"] = (
            "This action was blocked by an organization rule. "
            "Contact IT and share this reference: "
            if decision.decision.value == "deny"
            else "This action needs the user's confirmation. If it can't be given, contact "
            "IT and share this reference: "
        ) + audit_id
    request.app.state.metrics.record_decision(principal, decision)
    return payload


@router.post("/v1/evaluate_result", response_model=EvaluationResponse)
async def evaluate_result(
    body: EvaluateResultRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> dict:
    kernel = getattr(request.state, "kernel", None)
    if kernel is None and not principal.has_scope("evaluate"):
        raise HTTPException(status_code=403, detail="Missing evaluate scope")
    await _require_active_agent(request, session, principal)
    if kernel is not None:
        decision = await kernel.evaluate_result(
            principal.agent_id, body.audit_id, body.result, body.result_metadata
        )
    else:
        binding = await request.app.state.cache.get_json(
            f"eval-owner:{principal.organization_id}:{body.audit_id}"
        )
        if binding is None or binding.get("agent_id") != str(principal.agent_id):
            raise HTTPException(404, "Unknown evaluation for this agent")
        input_decision = await load_input_decision(
            request.app.state.cache, principal.organization_id, body.audit_id
        )
        if input_decision is None:
            raise HTTPException(status_code=404, detail="Unknown or expired audit_id")
        engine = await request.app.state.engine_provider.get_engine(principal.organization_id)
        decision = await engine.evaluate_result(
            input_decision.action.context,
            body.result,
            input_decision,
            result_metadata=body.result_metadata,
            audit_agent_id=principal.agent_id,
        )
    audit_id = decision.action_id or body.audit_id
    payload = decision.model_dump(mode="json")
    payload["audit_id"] = audit_id
    if decision.decision.value != "allow":
        org = await kernel.session.get(Organization, kernel.org_id) if kernel else None
        payload["support_email"] = (org.settings or {}).get("it_contact_email") if org else None
        payload["support_message"] = (
            "This action was blocked by an organization rule. "
            "Contact IT and share this reference: "
            if decision.decision.value == "deny"
            else "This action needs review. Contact IT and share this reference: "
        ) + audit_id
    request.app.state.metrics.record_decision(principal, decision)
    return payload


@router.get("/v1/agents", response_model=list[AgentResponse])
async def list_agents(
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> list[AgentResponse]:
    store: AgentStore = request.app.state.agent_store
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        allowed = await kernel.allowed_units("agent.read")
        visible = Agent.unit_id.in_(allowed)
        if kernel.owns("agent.read"):
            visible = visible | (Agent.owner_id == kernel.context.user_id)
        agents = list(
            await session.scalars(
                select(Agent).where(
                    Agent.organization_id == principal.organization_id,
                    visible,
                    Agent.kind == "custom",
                )
            )
        )
    else:
        agents = await store.list_agents(session, principal.organization_id)
    summaries = {
        agent.id: await store.summarize_agent_decisions(
            session,
            principal.organization_id,
            agent.id,
            limit=0,
        )
        for agent in agents
    }
    return [
        await _scoped_agent_response(request, agent, summaries.get(agent.id)) for agent in agents
    ]


@router.post("/v1/agents", response_model=AgentCreateResponse, status_code=201)
async def create_agent(
    body: AgentCreateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> AgentCreateResponse:
    kernel = getattr(request.state, "kernel", None)
    unit_id = body.unit_id
    owner_id = body.owner_id
    if kernel is not None:
        if unit_id is None:
            raise HTTPException(422, "Select an organizational unit")
        await kernel.authorize("agent.create", Resource(principal.organization_id, unit_id))
        owner_id = owner_id or principal.user_id
        member = await session.scalar(
            select(Membership).where(
                Membership.organization_id == principal.organization_id,
                Membership.user_id == owner_id,
                Membership.active.is_(True),
            )
        )
        if member is None:
            raise HTTPException(422, "An active accountable owner is required")
        if owner_id != principal.user_id:
            # Making someone else accountable needs agent management in that team.
            await kernel.authorize("agent.configure", Resource(principal.organization_id, unit_id))
        if set(body.scopes) != {"evaluate"}:
            raise HTTPException(422, "Agent keys may only have evaluate scope")
        # Validate every selected rule before creating the agent.
        for rule_id in body.rule_ids:
            rule = await session.get(Rule, rule_id)
            if (
                rule is None
                or rule.organization_id != principal.organization_id
                or not rule.enabled
            ):
                raise HTTPException(422, "Choose active published rules")
    elif not principal.is_admin:
        raise HTTPException(403, "Admin role is required")
    store: AgentStore = request.app.state.agent_store
    auth_service: AuthService = request.app.state.auth_service
    plain_key, prefix = generate_api_key()
    key_hash = auth_service.hash_key(plain_key)
    agent, api_key = await store.create_agent_with_key(
        session,
        principal.organization_id,
        AgentCreate(
            unit_id=unit_id,
            owner_id=owner_id,
            name=body.name,
            description=body.description,
            framework=body.framework,
            authorized_by=body.authorized_by or principal.subject,
            metadata=body.metadata,
            scopes=tuple(body.scopes),
        ),
        prefix=prefix,
        key_hash=key_hash,
    )
    if kernel is not None:
        for rule_id in set(body.rule_ids):
            session.add(
                RuleAssignment(
                    organization_id=principal.organization_id,
                    rule_id=rule_id,
                    agent_id=agent.id,
                    assigned_by=principal.user_id,
                    mandatory=False,
                )
            )
        await kernel.record(
            "agent.register", agent.id, {"unit_id": str(unit_id), "owner_id": str(owner_id)}
        )
    return AgentCreateResponse(
        agent=_agent_response(agent),
        key=_api_key_created_response(api_key, plain_key),
    )


@router.post(
    "/v1/onboarding/complete",
    response_model=OnboardingCompleteResponse,
    status_code=201,
)
async def complete_onboarding(
    body: OnboardingCompleteRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_admin),
) -> OnboardingCompleteResponse:
    """Finish first-run setup, optionally creating the organization's first agent and key.

    AEGIS provides model access for every organization, so there is no provider step.
    """
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required for onboarding")
    organization = await session.get(Organization, principal.organization_id)
    if organization is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    organization.settings = {**(organization.settings or {}), "onboarding_complete": True}

    agent = api_key = plain_key = None
    if body.agent_name:
        store: AgentStore = request.app.state.agent_store
        auth_service: AuthService = request.app.state.auth_service
        plain_key, prefix = generate_api_key()
        agent, api_key = await store.create_agent_with_key(
            session,
            principal.organization_id,
            AgentCreate(
                unit_id=(await request.state.kernel.root()).id
                if getattr(request.state, "kernel", None)
                else None,
                owner_id=principal.user_id,
                name=body.agent_name,
                framework=body.agent_framework,
                authorized_by=principal.subject,
                metadata={"created_from": "onboarding"},
                scopes=("evaluate",),
            ),
            prefix=prefix,
            key_hash=auth_service.hash_key(plain_key),
        )
    await session.flush()
    user_row = await _lookup_dashboard_user(
        request.app.state.session_factory,
        principal.subject or "",
    )
    if user_row is None:
        raise HTTPException(status_code=404, detail="User not found")
    if getattr(request.state, "kernel", None) is not None:
        await request.state.kernel.record(
            "onboarding.complete", agent.id if agent else None, {"agent_created": bool(agent)}
        )
    return OnboardingCompleteResponse(
        user=_dashboard_user_response(user_row).model_copy(update={"onboarding_complete": True}),
        agent=_agent_response(agent) if agent else None,
        key=_api_key_created_response(api_key, plain_key) if agent else None,
    )


@router.get("/v1/chat/model-options", response_model=list[ChatModelOption])
async def chat_model_options(
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_rule_author),
) -> list[ChatModelOption]:
    return await _chat_model_options(request, session, principal.organization_id)


@router.get("/v1/chat/conversations", response_model=list[ChatConversationResponse])
async def list_chat_conversations(
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_rule_author),
) -> list[ChatConversationResponse]:
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    conversations = await request.app.state.chat_agent.list_conversations(
        session,
        principal.organization_id,
        _chat_user_id(principal),
    )
    return [_chat_conversation_response(conversation) for conversation in conversations]


@router.post(
    "/v1/chat/conversations",
    response_model=ChatConversationDetailResponse,
    status_code=201,
)
async def create_chat_conversation(
    body: ChatConversationCreateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_rule_author),
) -> ChatConversationDetailResponse:
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    await _ensure_chat_provider_available(
        request,
        session,
        principal.organization_id,
        body.provider,
        body.model,
        body.reasoning_effort,
    )
    conversation = await request.app.state.chat_agent.create_conversation(
        session,
        principal.organization_id,
        _chat_user_id(principal),
        title=body.title,
        provider=body.provider,
        model=body.model,
        initial_prompt=body.initial_prompt,
        reasoning_effort=body.reasoning_effort,
    )
    return await _chat_detail_response(request, session, principal.organization_id, conversation)


@router.get(
    "/v1/chat/conversations/{conversation_id}",
    response_model=ChatConversationDetailResponse,
)
async def get_chat_conversation(
    conversation_id: UUID,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_rule_author),
) -> ChatConversationDetailResponse:
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    conversation = await request.app.state.chat_agent.get_conversation(
        session,
        principal.organization_id,
        _chat_user_id(principal),
        conversation_id,
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return await _chat_detail_response(request, session, principal.organization_id, conversation)


@router.delete("/v1/chat/conversations/{conversation_id}", status_code=204)
async def delete_chat_conversation(
    conversation_id: UUID,
    request: Request,
    principal: Principal = Depends(require_rule_author),
) -> Response:
    session_factory = request.app.state.session_factory
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is required")
    async with session_factory() as session:
        async with session.begin():
            await set_current_org(session, principal.organization_id)
            deleted = await request.app.state.chat_agent.delete_conversation(
                session,
                principal.organization_id,
                _chat_user_id(principal),
                conversation_id,
            )
            if not deleted:
                raise HTTPException(status_code=404, detail="Conversation not found")
    return Response(status_code=204)


@router.post("/v1/chat/conversations/{conversation_id}/messages/stream")
async def stream_chat_message(
    conversation_id: UUID,
    body: ChatMessageCreateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_rule_author),
) -> StreamingResponse:
    session_factory = request.app.state.session_factory
    if session_factory is None or session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    if body.provider is not None:
        await _ensure_chat_provider_available(
            request,
            session,
            principal.organization_id,
            body.provider,
            body.model,
            body.reasoning_effort,
        )
    return StreamingResponse(
        _stream_chat_turn_events(
            request,
            principal,
            conversation_id,
            body,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/v1/chat/actions/{action_id}/approve", response_model=ChatActionResponse)
async def approve_chat_action(
    action_id: UUID,
    body: ChatActionApproveRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(require_rule_author),
) -> ChatActionResponse:
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    action = await request.app.state.chat_agent.approve_action(
        session,
        principal.organization_id,
        _chat_user_id(principal),
        action_id,
        approved=body.approved,
        scope=body.scope,
        unit_id=body.unit_id,
    )
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    await session.refresh(action)
    return _chat_action_response(action)


@router.get("/v1/agents/{agent_id}", response_model=AgentResponse)
async def get_agent(
    agent_id: UUID,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> AgentResponse:
    await authorize_agent(request, agent_id, "agent.read")
    store: AgentStore = request.app.state.agent_store
    agent = await store.get_agent(session, principal.organization_id, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    summary = await store.summarize_agent_decisions(
        session,
        principal.organization_id,
        agent_id,
        limit=0,
    )
    return await _scoped_agent_response(request, agent, summary)


@router.patch("/v1/agents/{agent_id}", response_model=AgentResponse)
async def update_agent(
    agent_id: UUID,
    body: AgentUpdateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> AgentResponse:
    if not body.model_fields_set:
        raise HTTPException(422, "Select fields to update")
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        await kernel.lock()
    if body.status is not None:
        await authorize_agent(request, agent_id, "agent.operate")
    if body.model_fields_set - {"status"}:
        await authorize_agent(request, agent_id, "agent.configure")
    store: AgentStore = request.app.state.agent_store
    agent = await store.get_agent(session, principal.organization_id, agent_id)
    if agent is not None:
        if body.status is not None:
            agent = await store.update_agent(
                session, principal.organization_id, agent_id, AgentUpdate(status=body.status)
            )
        for field in body.model_fields_set - {"status"}:
            setattr(agent, field, getattr(body, field))
        if session is not None:
            await session.flush()
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    keys = await store.list_agent_keys(session, principal.organization_id, agent_id)
    auth_service: AuthService = request.app.state.auth_service
    for key in keys:
        await auth_service.invalidate_key(key.id)
    summary = await store.summarize_agent_decisions(
        session,
        principal.organization_id,
        agent_id,
        limit=0,
    )
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        await kernel.record("update_agent", agent_id)
    return await _scoped_agent_response(request, agent, summary)


@router.get("/v1/agents/{agent_id}/keys", response_model=list[ApiKeyResponse])
async def list_agent_keys(
    agent_id: UUID,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> list[ApiKeyResponse]:
    await authorize_agent(request, agent_id, "agent.keys")
    store: AgentStore = request.app.state.agent_store
    if await store.get_agent(session, principal.organization_id, agent_id) is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    keys = await store.list_agent_keys(session, principal.organization_id, agent_id)
    return [_api_key_response(key) for key in keys]


@router.post(
    "/v1/agents/{agent_id}/keys",
    response_model=ApiKeyCreatedResponse,
    status_code=201,
)
async def create_agent_key(
    agent_id: UUID,
    body: AgentKeyCreateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> ApiKeyCreatedResponse:
    await authorize_agent(request, agent_id, "agent.keys")
    store: AgentStore = request.app.state.agent_store
    if getattr(request.state, "kernel", None) is not None and set(body.scopes) != {"evaluate"}:
        raise HTTPException(422, "Agent keys may only have evaluate scope")
    auth_service: AuthService = request.app.state.auth_service
    plain_key, prefix = generate_api_key()
    api_key = await store.create_agent_key(
        session,
        principal.organization_id,
        agent_id,
        prefix=prefix,
        key_hash=auth_service.hash_key(plain_key),
        scopes=tuple(body.scopes),
    )
    if api_key is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        await kernel.record("create_agent_key", agent_id)
    return _api_key_created_response(api_key, plain_key)


@router.get("/v1/agents/{agent_id}/decisions", response_model=AgentDecisionsResponse)
async def list_agent_decisions(
    agent_id: UUID,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> AgentDecisionsResponse:
    await authorize_agent(request, agent_id, "audit.read")
    store: AgentStore = request.app.state.agent_store
    if await store.get_agent(session, principal.organization_id, agent_id) is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    summary = await store.summarize_agent_decisions(
        session,
        principal.organization_id,
        agent_id,
    )
    return _decisions_response(summary)


@router.get("/v1/rules", response_model=list[RuleResponse])
async def list_rules(
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> list[RuleResponse]:
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    kernel = getattr(request.state, "kernel", None)
    visible = await kernel.visible_rule_ids() if kernel is not None else None
    if visible is not None and not visible and not await kernel.can_anywhere("rule.create"):
        raise HTTPException(403, "Rule access is required")
    query = select(Rule).where(
        Rule.organization_id == principal.organization_id, Rule.deleted_at.is_(None)
    )
    if visible is not None:
        query = query.where(Rule.id.in_(visible))
    result = await session.scalars(
        query.where(
            Rule.id.not_in(
                select(RuleVersion.rule_id).where(
                    RuleVersion.organization_id == principal.organization_id,
                    RuleVersion.normalized["platform"].as_boolean().is_(True),
                )
            )
        ).order_by(Rule.updated_at.desc())
    )
    rules = list(result)
    people = await _people_emails(session, rules)
    return [await _rule_response_for(kernel, rule, people) for rule in rules]


@router.get("/v1/rules/catalog", response_model=RuleCatalogResponse)
async def rule_catalog(principal: Principal = Depends(get_principal)) -> RuleCatalogResponse:
    """Plain-language descriptions of the mandatory platform rules, grouped."""
    del principal
    return RuleCatalogResponse.model_validate(catalog_payload())


@router.post("/v1/rules", response_model=RuleResponse, status_code=201)
async def create_rule(
    body: RuleCreateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> RuleResponse:
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    kernel = getattr(request.state, "kernel", None)
    if kernel is None:
        raise HTTPException(503, "Governance kernel is required")
    try:
        rule = await kernel.publish(
            body.name,
            body.dsl_source,
            enabled=body.enabled,
            scope=body.scope,
            unit_id=body.unit_id,
        )
    except DSLParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    apply_rule_metadata(
        rule, description=body.description, category=body.category, examples=body.examples
    )
    await session.flush()
    # The flush expires server-generated columns such as updated_at; reload them here,
    # because the response reads them synchronously.
    await session.refresh(rule)
    return await _rule_response_for(kernel, rule, await _people_emails(session, [rule]))


@router.patch("/v1/rules/{rule_id}", response_model=RuleResponse)
async def update_rule(
    rule_id: UUID,
    body: RuleUpdateRequest,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> RuleResponse:
    """Change a rule: its name or source publishes a new version, its description in place."""
    if session is None:
        raise HTTPException(status_code=503, detail="Database is required")
    kernel = getattr(request.state, "kernel", None)
    if kernel is None:
        raise HTTPException(503, "Governance kernel is required")
    rule = await session.get(Rule, rule_id)
    if rule is None or rule.organization_id != principal.organization_id or rule.deleted_at:
        raise HTTPException(404, "Rule not found")
    fields = body.model_dump(exclude_unset=True)
    name = (fields.get("name") or rule.name).strip()
    source = (fields.get("dsl_source") or rule.dsl_source).strip()
    enabled = rule.enabled if fields.get("enabled") is None else fields["enabled"]
    try:
        if (name, source) != (rule.name, rule.dsl_source):
            rule = await kernel.publish(name, source, rule.id, enabled)
        elif enabled != rule.enabled:
            rule = await kernel.set_constraint_enabled(rule.id, enabled)
        details = {k: fields[k] for k in ("description", "category", "examples") if k in fields}
        if details:
            if "examples" in details:
                details["examples"] = body.examples or []
            rule = await kernel.update_rule_details(rule.id, **details)
    except DSLParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    await session.flush()
    await session.refresh(rule)
    return await _rule_response_for(kernel, rule, await _people_emails(session, [rule]))


@router.get("/v1/audit/events", response_model=AuditEventsResponse)
async def list_audit_events(
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
    limit: int = Query(default=100, ge=1, le=10000),
    decision: str | None = Query(default=None, pattern="^(allow|deny|escalate)$"),
    agent_id: UUID | None = None,
    action_type: str | None = None,
    violated_shape: str | None = None,
    since: datetime | None = None,
    before: datetime | None = None,
    mine: bool = Query(
        default=False, description="Only your agents' actions and those your rules decided"
    ),
) -> AuditEventsResponse:
    store: AuditEventStore = request.app.state.audit_event_store
    kernel = getattr(request.state, "kernel", None)
    events = await store.list_events(
        session,
        principal.organization_id,
        AuditEventFilters(
            limit=limit,
            decision=decision,
            agent_id=agent_id,
            action_type=action_type,
            violated_shape=violated_shape,
            since=since,
            before=before,
            unit_ids=tuple(await kernel.allowed_units("audit.read")) if kernel else None,
            own_agent_ids=tuple(await kernel.own_agent_ids()) if kernel else (),
            own_rule_ids=tuple(await kernel.own_rule_ids()) if kernel else (),
            mine=mine,
        ),
    )
    return AuditEventsResponse(events=[_audit_event_response(event) for event in events])


@router.post("/v1/audit/sparql", response_model=AuditSparqlResponse)
async def query_audit_sparql(
    body: AuditSparqlRequest,
    request: Request,
    principal: Principal = Depends(require_admin),
) -> AuditSparqlResponse:
    _validate_readonly_sparql(body.query)
    engine = await request.app.state.engine_provider.get_engine(principal.organization_id)
    rows = await engine.query_audit(body.query)
    normalized_rows = [{str(key): str(value) for key, value in row.items()} for row in rows]
    columns: list[str] = []
    seen: set[str] = set()
    for row in normalized_rows:
        for column in row:
            if column not in seen:
                seen.add(column)
                columns.append(column)
    return AuditSparqlResponse(columns=columns, rows=normalized_rows)


@router.websocket("/v1/audit/stream")
async def audit_stream(websocket: WebSocket) -> None:
    try:
        principal = await _authenticate_websocket(websocket)
    except AuthError:
        await websocket.close(code=1008)
        return

    factory = websocket.app.state.session_factory
    if factory is None:
        await websocket.close(code=1008)
        return

    async def current_units():
        fresh = await _authenticate_websocket(websocket)
        async with factory() as session:
            async with session.begin():
                await set_current_org(session, fresh.organization_id)
                kernel = await Kernel.identify(session, fresh)
                allowed = await kernel.allowed_units("audit.read")
                if not allowed:
                    raise KernelError(403, "Audit access revoked")
                return allowed

    try:
        await current_units()
    except (KernelError, AuthError):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    subscription = await websocket.app.state.audit_event_bus.subscribe(principal.organization_id)
    pending = asyncio.create_task(subscription.next_event())
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=2)
            allowed = await current_units()
            if not done:
                continue
            event = pending.result()
            provenance = event.get("full_payload", {}).get("kernel", {})
            unit_id = provenance.get("unit_id")
            if unit_id and UUID(unit_id) in allowed:
                await websocket.send_json(event)
            pending = asyncio.create_task(subscription.next_event())
    except (KernelError, AuthError):
        await websocket.close(code=1008)
    except Exception:
        return
    finally:
        pending.cancel()
        await subscription.aclose()


@router.delete("/v1/keys/{key_id}", response_model=KeyRevokeResponse)
async def revoke_key(
    key_id: UUID,
    request: Request,
    session: AsyncSession | None = Depends(get_db_session),
    principal: Principal = Depends(get_principal),
) -> KeyRevokeResponse:
    if session is not None:
        key = await session.get(ApiKey, key_id)
        if key is None or key.organization_id != principal.organization_id or key.agent_id is None:
            raise HTTPException(404, "Key not found")
        await authorize_agent(request, key.agent_id, "agent.keys")
    elif not principal.is_admin:
        raise HTTPException(403, "Admin role is required")
    store: AgentStore = request.app.state.agent_store
    api_key = await store.revoke_key(session, principal.organization_id, key_id)
    if api_key is None:
        raise HTTPException(status_code=404, detail="API key not found")
    await request.app.state.auth_service.invalidate_key(api_key.id)
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        await kernel.record("revoke_key", key_id)
    return KeyRevokeResponse(id=api_key.id)


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    ready = bool(request.app.state.settings.database_url)
    payload: dict[str, object] = {
        "status": "ready" if ready else "not_ready",
        "database": bool(request.app.state.settings.database_url),
        "fuseki": bool(request.app.state.settings.fuseki_url),
        "valkey": request.app.state.settings.valkey_url is not None,
        "nats": request.app.state.settings.nats_url is not None,
        "classifier_provider": request.app.state.settings.classifier_provider,
    }
    return JSONResponse(payload, status_code=200 if ready else 503)


@router.get("/metrics")
async def metrics(request: Request) -> Response:
    return Response(
        content=request.app.state.metrics.render(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


async def _scoped_agent_response(request, agent, summary=None):
    response = _agent_response(agent, summary)
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        access = await kernel.effective_access(Resource(kernel.org_id, agent.unit_id, agent.id))
        response.capabilities = access["capabilities"]
    return response


def _agent_response(agent, summary: AgentDecisionSummary | None = None) -> AgentResponse:
    return AgentResponse(
        id=agent.id,
        organization_id=agent.organization_id,
        unit_id=getattr(agent, "unit_id", None),
        owner_id=getattr(agent, "owner_id", None),
        name=agent.name,
        description=agent.description,
        framework=agent.framework,
        authorized_by=agent.authorized_by,
        status=agent.status,
        metadata=getattr(agent, "metadata_", None) or {},
        created_at=agent.created_at,
        last_seen=summary.last_seen if summary else None,
        total_decisions=summary.total_decisions if summary else 0,
        violation_rate=summary.violation_rate if summary else 0.0,
        violation_breakdown=[
            ViolationBreakdownItem(label=item.label, count=item.count)
            for item in (summary.violation_breakdown if summary else ())
        ],
    )


def _api_key_response(api_key) -> ApiKeyResponse:
    return ApiKeyResponse(
        id=api_key.id,
        agent_id=api_key.agent_id,
        prefix=api_key.prefix,
        scopes=list(api_key.scopes or ()),
        created_at=api_key.created_at,
        last_used_at=api_key.last_used_at,
        expires_at=api_key.expires_at,
        revoked_at=api_key.revoked_at,
    )


def _api_key_created_response(api_key, plain_key: str) -> ApiKeyCreatedResponse:
    return ApiKeyCreatedResponse(
        id=api_key.id,
        prefix=api_key.prefix,
        scopes=list(api_key.scopes or ()),
        api_key=plain_key,
        created_at=api_key.created_at,
        last_used_at=api_key.last_used_at,
        expires_at=api_key.expires_at,
        revoked_at=api_key.revoked_at,
    )


async def _people_emails(session, rules) -> dict[UUID, str]:
    """Emails of the people who wrote or last changed these rules."""
    ids = {
        person
        for rule in rules
        for person in (getattr(rule, "created_by", None), getattr(rule, "updated_by", None))
        if person is not None
    }
    if not ids:
        return {}
    rows = await session.execute(select(User.id, User.email).where(User.id.in_(ids)))
    return {person: email for person, email in rows.all()}


def _rule_response(rule, people: dict[UUID, str] | None = None) -> RuleResponse:
    people = people or {}
    updated_by = getattr(rule, "updated_by", None)
    return RuleResponse(
        id=rule.id,
        name=rule.name,
        dsl_source=rule.dsl_source,
        shape_iri=rule.shape_iri,
        enabled=rule.enabled,
        version=rule.version,
        updated_at=rule.updated_at,
        scope=getattr(rule, "scope", None) or "company",
        unit_id=getattr(rule, "unit_id", None),
        from_aegis=from_aegis(rule),
        created_by=rule.created_by,
        created_by_email=people.get(rule.created_by),
        updated_by=updated_by,
        updated_by_email=people.get(updated_by),
        description=getattr(rule, "description", None),
        category=getattr(rule, "category", None) or "custom",
        examples=_stored_examples(getattr(rule, "examples", None)),
    )


def _stored_examples(raw) -> list[RuleExample]:
    examples = []
    for item in raw or []:
        try:
            examples.append(RuleExample.model_validate(item))
        except ValueError:
            continue
    return examples


async def _rule_response_for(kernel, rule, people=None) -> RuleResponse:
    response = _rule_response(rule, people)
    if kernel is None:
        return response
    resource = await kernel.rule_resource(rule)
    ancestors = await kernel.ancestors(resource.unit_id) if resource.unit_id else frozenset()

    def can(action):
        return permits(kernel.context, action, resource, ancestors)

    company = rule.scope == "company"
    return response.model_copy(
        update={
            "can_edit": await kernel.can_edit_rule(rule),
            "can_delete": can("rule.delete")
            and (kernel.is_admin or not company)
            and not rule.name.startswith(PLATFORM_PREFIX),
            "can_assign": await kernel.can_anywhere("rule.attach")
            or await kernel.can_anywhere("subscription.rules"),
        }
    )


def _chat_user_id(principal: Principal) -> UUID | None:
    return getattr(principal, "user_id", None) or _uuid_or_none(principal.subject)


def _chat_conversation_response(conversation: ChatConversation) -> ChatConversationResponse:
    return ChatConversationResponse(
        id=conversation.id,
        title=conversation.title,
        provider=conversation.provider,
        model=conversation.model,
        reasoning_effort=conversation_effort(conversation),
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


def _chat_message_response(message: ChatMessage) -> ChatMessageResponse:
    return ChatMessageResponse(
        id=message.id,
        conversation_id=message.conversation_id,
        role=message.role,
        content=message.content,
        created_at=message.created_at,
    )


def _chat_action_response(action: ChatAction) -> ChatActionResponse:
    return ChatActionResponse(
        id=action.id,
        conversation_id=action.conversation_id,
        kind=action.kind,
        status=action.status,
        public_summary=action.public_summary,
        edits_rule=edits_rule(action),
        result_payload=action.result_payload or {},
        created_at=action.created_at,
        updated_at=action.updated_at,
    )


async def _stream_chat_turn_events(
    request: Request,
    principal: Principal,
    conversation_id: UUID,
    body: ChatMessageCreateRequest,
) -> AsyncIterator[str]:
    session_factory = request.app.state.session_factory
    if session_factory is None:
        yield sse([SanitizedEvent("error", {"message": "Database is required"})])
        return
    try:
        async with session_factory() as session:
            async with session.begin():
                await set_current_org(session, principal.organization_id)
                if principal.user_id is not None:
                    kernel = await Kernel.identify(session, principal)
                    if not await kernel.can_author_rules():
                        raise KernelError(403, "Rule authoring access is required")

                conversation = await request.app.state.chat_agent.get_conversation(
                    session,
                    principal.organization_id,
                    _chat_user_id(principal),
                    conversation_id,
                )
                if conversation is None:
                    yield sse([SanitizedEvent("error", {"message": "Conversation not found"})])
                    return
                async for event in request.app.state.chat_agent.iter_turn_events(
                    session,
                    principal.organization_id,
                    _chat_user_id(principal),
                    conversation,
                    content=body.content,
                    provider=body.provider,
                    model=body.model,
                    reasoning_effort=body.reasoning_effort,
                ):
                    yield sse([event])
    except Exception as exc:
        logger.exception(
            "AEGIS chat stream failed",
            extra={
                "conversation_id": str(conversation_id),
                "tenant_id": str(principal.organization_id),
            },
        )
        yield sse([SanitizedEvent("error", {"message": _chat_stream_error_message(exc)})])


def _chat_stream_error_message(exc: Exception) -> str:
    message = str(exc).strip()
    if isinstance(exc, (RuntimeError, ValueError)) and message:
        return f"Chat stream failed: {message}"
    return f"Chat stream failed unexpectedly ({exc.__class__.__name__}); check AEGIS API logs"


async def _chat_detail_response(
    request: Request,
    session: AsyncSession,
    org_id: UUID,
    conversation: ChatConversation,
) -> ChatConversationDetailResponse:
    messages = await session.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.organization_id == org_id,
            ChatMessage.conversation_id == conversation.id,
        )
        .order_by(ChatMessage.created_at.asc())
    )
    actions = await session.scalars(
        select(ChatAction)
        .where(
            ChatAction.organization_id == org_id,
            ChatAction.conversation_id == conversation.id,
        )
        .order_by(ChatAction.created_at.asc())
    )
    base = _chat_conversation_response(conversation)
    return ChatConversationDetailResponse(
        **base.model_dump(),
        messages=[_chat_message_response(message) for message in messages],
        actions=[_chat_action_response(action) for action in actions],
        model_options=await _chat_model_options(request, session, org_id),
    )


async def _chat_model_options(
    request: Request,
    session: AsyncSession | None,
    org_id: UUID,
) -> list[ChatModelOption]:
    """Assistant models available on this deployment's own (platform) keys."""
    del session, org_id
    settings = request.app.state.settings
    keys = {"openai": settings.openai_api_key, "anthropic": settings.anthropic_api_key}
    return [
        ChatModelOption(
            provider=spec.provider,
            model=spec.model,
            label=spec.label,
            tier=spec.tier,
            reasoning_efforts=list(spec.efforts),
            default_reasoning_effort=spec.default_effort,
        )
        for spec in CHAT_MODELS
        if keys.get(spec.provider)
    ]


def _validate_chat_model(provider: str, model: str | None, effort: str | None = None) -> None:
    spec = chat_model(provider, model or default_model(provider))
    if spec is None:
        offered = ", ".join(m.model for m in CHAT_MODELS if m.provider == provider)
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported {provider} chat model {model!r}; choose one of: {offered}",
        )
    if effort is not None and effort not in spec.efforts:
        raise HTTPException(
            status_code=400,
            detail=f"{spec.label} supports reasoning effort {', '.join(spec.efforts)}",
        )


async def _ensure_chat_provider_available(
    request: Request,
    session: AsyncSession,
    org_id: UUID,
    provider: str,
    model: str | None,
    effort: str | None = None,
) -> None:
    _validate_chat_model(provider, model, effort)
    options = await _chat_model_options(request, session, org_id)
    if not any(option.provider == provider for option in options):
        raise HTTPException(
            status_code=400,
            detail=f"No encrypted {provider} LLM credential is available for chat",
        )


async def _lookup_dashboard_user(session_factory, email: str):
    async with session_factory() as session:
        result = await session.execute(
            text("SELECT * FROM lookup_dashboard_user(:email)"),
            {"email": email},
        )
        return result.first()


def _dashboard_session(request: Request, row) -> DashboardSessionResponse:
    token = _make_jwt(request, row)
    return DashboardSessionResponse(token=token, user=_dashboard_user_response(row))


def _make_jwt(
    request: Request, row, *, ttl_seconds: int | None = None, audience: str = "aegis-api"
) -> str:
    settings = request.app.state.settings
    if not settings.jwt_secret:
        raise HTTPException(status_code=503, detail="AEGIS_JWT_SECRET is required")
    return make_dashboard_jwt(
        org_id=row.organization_id,
        user_id=row.id,
        email=row.email,
        role=row.role,
        secret=settings.jwt_secret,
        issuer=settings.jwt_issuer,
        ttl_seconds=ttl_seconds or settings.jwt_ttl_seconds,
        audience=audience,
    )


def _dashboard_user_response(row) -> DashboardUserResponse:
    settings = row.organization_settings or {}
    return DashboardUserResponse(
        id=row.id,
        email=row.email,
        role=row.role,
        organization_id=row.organization_id,
        organization_name=row.organization_name,
        organization_slug=row.organization_slug,
        email_verified=row.email_verified_at is not None,
        onboarding_complete=bool(settings.get("onboarding_complete")),
    )


async def _consume_open_verification_codes(session: AsyncSession, user_id: UUID) -> None:
    result = await session.scalars(
        select(EmailVerificationCode).where(
            EmailVerificationCode.user_id == user_id,
            EmailVerificationCode.consumed_at.is_(None),
        )
    )
    now = datetime.now(UTC)
    for code in result:
        code.consumed_at = now


async def _unique_org_slug(session: AsyncSession, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tenant"
    return f"{base[:48]}-{uuid4().hex[:8]}"


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _uuid_or_none(value: str | None) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _decisions_response(summary: AgentDecisionSummary) -> AgentDecisionsResponse:
    return AgentDecisionsResponse(
        agent_id=summary.agent_id,
        last_seen=summary.last_seen,
        total_decisions=summary.total_decisions,
        violation_rate=summary.violation_rate,
        violation_breakdown=[
            ViolationBreakdownItem(label=item.label, count=item.count)
            for item in summary.violation_breakdown
        ],
        recent_decisions=[
            AgentDecisionResponse(
                id=event.id,
                tool_name=event.tool_name,
                action_types=list(event.action_types),
                risk_level=event.risk_level,
                decision=event.decision,
                violations=list(event.violations),
                timestamp=event.timestamp,
                full_payload=event.full_payload,
            )
            for event in summary.recent_decisions
        ],
    )


def _audit_event_response(event) -> AuditEventResponse:
    full_payload = event.full_payload or {}
    return AuditEventResponse(
        id=event.id,
        organization_id=event.organization_id,
        agent_id=event.agent_id,
        audit_id=full_payload.get("audit_id"),
        tool_name=event.tool_name,
        action_types=list(event.action_types or ()),
        risk_level=event.risk_level,
        decision=event.decision,
        violations=list(event.violations or ()),
        timestamp=event.timestamp,
        evaluation_phase=str(full_payload.get("evaluation_phase") or "input"),
        full_payload=full_payload,
    )


async def _require_active_agent(
    request: Request,
    session: AsyncSession | None,
    principal: Principal,
) -> None:
    if principal.agent_id is None:
        return
    store: AgentStore = request.app.state.agent_store
    agent = await store.get_agent(session, principal.organization_id, principal.agent_id)
    if agent is None or agent.status != "active":
        if principal.api_key_id is not None:
            await request.app.state.auth_service.invalidate_key(principal.api_key_id)
        raise HTTPException(status_code=401, detail="Invalid API key")


def _validate_readonly_sparql(query: str) -> None:
    cleaned = re.sub(r"(^|\s)#.*$", "", query, flags=re.MULTILINE).strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="SPARQL query cannot be empty")

    forbidden = re.compile(
        r"\b(INSERT|DELETE|LOAD|CLEAR|CREATE|DROP|MOVE|COPY|ADD|WITH|USING|SERVICE|CONSTRUCT|ASK|DESCRIBE)\b",
        re.IGNORECASE,
    )
    match = forbidden.search(cleaned)
    if match:
        raise HTTPException(
            status_code=400,
            detail=f"Only read-only SELECT queries are supported; found {match.group(1).upper()}",
        )

    for line in cleaned.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"^(PREFIX\s+\w*:\s*<[^>]+>|BASE\s+<[^>]+>)$", stripped, re.IGNORECASE):
            continue
        if not re.match(r"^SELECT\b", stripped, re.IGNORECASE):
            raise HTTPException(
                status_code=400, detail="Only read-only SELECT queries are supported"
            )
        return


async def _authenticate_websocket(websocket: WebSocket) -> Principal:
    auth_service: AuthService = websocket.app.state.auth_service
    token = websocket.query_params.get("token")
    if token:
        if token.count(".") == 2:
            return auth_service.authenticate_jwt(token, audience="aegis-audit-stream")
        return await auth_service.authenticate_api_key(token)

    api_key = websocket.headers.get("x-api-key")
    if api_key:
        return await auth_service.authenticate_api_key(api_key)

    authorization = websocket.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
        if bearer.count(".") == 2:
            return auth_service.authenticate_jwt(bearer)
        return await auth_service.authenticate_api_key(bearer)

    raise AuthError(401, "Missing API key or bearer token")
