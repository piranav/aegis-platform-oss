"""Gateway middleware chain."""

from __future__ import annotations

import time
from dataclasses import replace
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from aegis.api.auth import AuthError, AuthService
from aegis.api.cache import CacheBackend
from aegis.api.metrics import ApiMetrics
from aegis.api.request_context import attach_request_metrics
from aegis.api.settings import ApiSettings
from aegis.db.session import set_current_org
from aegis.kernel.service import Kernel
from aegis.kernel.types import KernelError
from aegis.observability import get_tracer
from aegis.observability.instrumentation import instrument_request_span

PUBLIC_PATHS = {
    "/healthz",
    "/readyz",
    "/metrics",
    "/docs",
    "/openapi.json",
    "/redoc",
}
PUBLIC_AUTH_PATHS = {
    "/v1/auth/signup/start",
    "/v1/auth/signup/verify",
    "/v1/auth/signup/resend",
    "/v1/auth/signup/config",
    "/v1/auth/login",
    "/v1/invitations/accept",
    "/v1/invitations/preview",
    "/v1/subscriptions/connect",
}


async def gateway_middleware(request: Request, call_next) -> Response:
    settings: ApiSettings = request.app.state.settings
    auth_service: AuthService = request.app.state.auth_service
    cache: CacheBackend = request.app.state.cache
    metrics: ApiMetrics = request.app.state.metrics
    session_factory = request.app.state.session_factory

    start = time.perf_counter()
    request_id = request.headers.get("x-request-id") or str(uuid4())
    request.state.request_id = request_id
    status_code = 500
    path = request.url.path

    try:
        if request.method == "OPTIONS" or _is_public(path):
            if (
                request.method != "OPTIONS"
                and path in PUBLIC_AUTH_PATHS
                and settings.enable_rate_limit
            ):
                # Use the transport peer, never an untrusted forwarded header.
                peer = request.client.host if request.client else "unknown"
                allowed = await cache.sliding_window(
                    f"rate:auth:{peer}",
                    settings.rate_limit_requests,
                    settings.rate_limit_window_seconds,
                )
                if not allowed:
                    status_code = 429
                    return _with_request_id(
                        JSONResponse({"detail": "Rate limit exceeded"}, status_code=429),
                        request_id,
                    )
            response = await call_next(request)
            status_code = response.status_code
            return _with_request_id(response, request_id)

        try:
            tracer = get_tracer()
            with tracer.start_as_current_span("aegis.auth.verify_key"):
                principal = await auth_service.authenticate(request)
        except AuthError as exc:
            status_code = exc.status_code
            return _with_request_id(
                JSONResponse({"detail": exc.detail}, status_code=exc.status_code),
                request_id,
            )

        request.state.principal = principal
        instrument_request_span(request, principal)

        rate_tracer = get_tracer()
        if settings.enable_rate_limit:
            limited_key = _rate_limit_key(principal.organization_id, request.method, path)
            with rate_tracer.start_as_current_span("aegis.rate_limit.check"):
                allowed = await cache.sliding_window(
                    limited_key,
                    settings.rate_limit_requests,
                    settings.rate_limit_window_seconds,
                )
            if not allowed:
                status_code = 429
                return _with_request_id(
                    JSONResponse({"detail": "Rate limit exceeded"}, status_code=429),
                    request_id,
                )

        tenant_id = str(principal.organization_id)
        if session_factory is None:
            request.state.db = None
            with attach_request_metrics(metrics, tenant_id):
                response = await call_next(request)
            status_code = response.status_code
            return _with_request_id(response, request_id)

        async with session_factory() as session:
            async with session.begin():
                await set_current_org(session, principal.organization_id)
                if principal.user_id is not None:
                    await session.execute(
                        text("SELECT set_config('app.current_user', :user, true)"),
                        {"user": str(principal.user_id)},
                    )
                kernel_start = time.perf_counter()
                kernel = await Kernel.identify(
                    session,
                    principal,
                    request.app.state.engine_provider,
                )
                metrics.kernel_identity_latency.observe(time.perf_counter() - kernel_start)
                request.state.kernel = kernel
                kernel.metrics = metrics
                session.info["audit_units"] = await kernel.allowed_units("audit.read")
                resolved_role = "admin" if kernel.is_admin else "member"
                request.state.principal = replace(
                    principal,
                    role=resolved_role,
                    scopes=() if principal.kind == "jwt" else principal.scopes,
                )
                request.state.db = session
                with attach_request_metrics(metrics, tenant_id):
                    response = await call_next(request)
                status_code = response.status_code
                if status_code >= 400:
                    await session.rollback()
                return _with_request_id(response, request_id)
    except SQLAlchemyError:
        metrics.kernel_errors.labels(status="503").inc()
        status_code = 503
        return _with_request_id(
            JSONResponse({"detail": "Governance database unavailable"}, status_code=503),
            request_id,
        )
    except KernelError as exc:
        metrics.kernel_errors.labels(status=str(exc.status)).inc()
        status_code = exc.status
        return _with_request_id(
            JSONResponse({"detail": exc.message}, status_code=exc.status), request_id
        )
    except HTTPException as exc:
        status_code = exc.status_code
        return _with_request_id(
            JSONResponse({"detail": exc.detail}, status_code=exc.status_code),
            request_id,
        )
    finally:
        elapsed = time.perf_counter() - start
        tenant_for_metrics = "-"
        principal = getattr(request.state, "principal", None)
        if principal is not None:
            tenant_for_metrics = str(principal.organization_id)
        metrics.record(
            request.method,
            path,
            status_code,
            elapsed,
            tenant_id=tenant_for_metrics,
        )


def _is_public(path: str) -> bool:
    # SCIM routes authenticate their own per-connection bearer tokens.
    return (
        path in PUBLIC_PATHS
        or path in PUBLIC_AUTH_PATHS
        or path.startswith("/docs/")
        or path.startswith("/scim/v2/")
    )


def _with_request_id(response: Response, request_id: str) -> Response:
    response.headers["x-request-id"] = request_id
    return response


def _rate_limit_key(org_id, method: str, path: str) -> str:
    return f"rate:{org_id}:{method}:{path}"
