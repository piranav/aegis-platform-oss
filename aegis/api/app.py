"""FastAPI application factory for the Aegis gateway."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from aegis import extractor_author
from aegis.api.audit_events import (
    AuditEventBus,
    AuditEventStore,
    AuditFanout,
    InMemoryAuditEventBus,
    NatsAuditEventBus,
    SQLAlchemyAuditCacheWriter,
    SQLAlchemyAuditEventStore,
)
from aegis.api.auth import AuthService
from aegis.api.cache import CacheBackend, InMemoryCache, ValkeyCache
from aegis.api.chat_agent import ChatAgentService
from aegis.api.db import create_gateway_engine
from aegis.api.email import EmailService
from aegis.api.engine import EngineProvider
from aegis.api.metrics import ApiMetrics
from aegis.api.middleware import gateway_middleware
from aegis.api.routes import router
from aegis.api.secrets import SecretCipher
from aegis.api.settings import ApiSettings
from aegis.api.stores import (
    AgentStore,
    ApiKeyStore,
    SQLAlchemyAgentStore,
    SQLAlchemyApiKeyStore,
)
from aegis.db.session import create_session_factory
from aegis.kernel.types import KernelError
from aegis.observability import configure_tracing
from aegis.observability.instrumentation import apply_instrumentation

logger = logging.getLogger(__name__)


def create_app(
    *,
    settings: ApiSettings | None = None,
    cache: CacheBackend | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    api_key_store: ApiKeyStore | None = None,
    agent_store: AgentStore | None = None,
    engine_provider: EngineProvider | None = None,
    auth_service: AuthService | None = None,
    audit_event_bus: AuditEventBus | None = None,
    audit_event_store: AuditEventStore | None = None,
) -> FastAPI:
    settings = settings or ApiSettings.from_env()
    configure_tracing(settings)
    extractor_author.configure(
        openai_api_key=settings.openai_api_key, anthropic_api_key=settings.anthropic_api_key
    )
    owned_engine = None
    resolved_session_factory = session_factory
    if resolved_session_factory is None and settings.database_url:
        owned_engine = create_gateway_engine(settings.database_url)
        resolved_session_factory = create_session_factory(owned_engine)

    resolved_cache = cache or (
        ValkeyCache(settings.valkey_url) if settings.valkey_url else InMemoryCache()
    )
    resolved_api_key_store = api_key_store
    if resolved_api_key_store is None and resolved_session_factory is not None:
        resolved_api_key_store = SQLAlchemyApiKeyStore(resolved_session_factory)
    resolved_agent_store = agent_store or SQLAlchemyAgentStore()
    resolved_secret_cipher = None
    if settings.secret_encryption_key:
        resolved_secret_cipher = SecretCipher(settings.secret_encryption_key)
    resolved_metrics = ApiMetrics(pool_engine=owned_engine)
    resolved_audit_event_bus = audit_event_bus or (
        NatsAuditEventBus(url=settings.nats_url, stream_name=settings.nats_audit_stream)
        if settings.nats_url
        else InMemoryAuditEventBus()
    )
    audit_fanout = AuditFanout(
        cache_writer=SQLAlchemyAuditCacheWriter(resolved_session_factory),
        event_bus=resolved_audit_event_bus,
        metrics=resolved_metrics,
    )
    resolved_engine_provider = engine_provider or EngineProvider(
        settings,
        audit_sink=audit_fanout,
    )
    resolved_auth_service = auth_service or AuthService(
        settings=settings,
        cache=resolved_cache,
        api_key_store=resolved_api_key_store,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        monitor = None
        directory_sync = None
        try:
            await resolved_audit_event_bus.connect()
            if settings.subscription_monitor_interval_seconds > 0 and resolved_session_factory:
                from aegis.jobs.subscription_monitor import monitor_forever

                monitor = asyncio.create_task(monitor_forever(resolved_session_factory, settings))
            if (
                settings.directory_sync_interval_seconds > 0
                and resolved_session_factory
                and resolved_secret_cipher
            ):
                from aegis.jobs.directory_sync import sync_forever

                directory_sync = asyncio.create_task(
                    sync_forever(
                        resolved_session_factory,
                        settings,
                        resolved_secret_cipher,
                        app.state.email_service,
                    )
                )
            yield
        finally:
            if monitor is not None:
                monitor.cancel()
            if directory_sync is not None:
                directory_sync.cancel()
            await resolved_engine_provider.aclose()
            await resolved_audit_event_bus.aclose()
            await resolved_cache.aclose()
            if owned_engine is not None:
                await owned_engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.cache = resolved_cache
    app.state.session_factory = resolved_session_factory
    app.state.api_key_store = resolved_api_key_store
    app.state.agent_store = resolved_agent_store
    app.state.secret_cipher = resolved_secret_cipher
    app.state.email_service = EmailService(settings)
    # Tests inject a mock transport for Google, Microsoft, and Resend HTTP calls.
    app.state.directory_transport = None
    app.state.audit_event_store = audit_event_store or SQLAlchemyAuditEventStore()
    app.state.audit_event_bus = resolved_audit_event_bus
    app.state.engine_provider = resolved_engine_provider
    app.state.auth_service = resolved_auth_service
    app.state.chat_agent = ChatAgentService(
        audit_event_store=app.state.audit_event_store,
        agent_store=resolved_agent_store,
        auth_service=resolved_auth_service,
        engine_provider=resolved_engine_provider,
        platform_api_keys={
            name: key
            for name, key in (
                ("openai", settings.openai_api_key),
                ("anthropic", settings.anthropic_api_key),
            )
            if key
        },
        sdk_session_engine=owned_engine,
        debug_stream=settings.chat_debug,
    )
    if settings.chat_debug:
        logging.getLogger("uvicorn.error").info(
            "[chat-debug] enabled: LLM prompts, outputs, and stream events will be logged"
        )
    app.state.metrics = resolved_metrics
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )
    app.middleware("http")(gateway_middleware)
    from aegis.api.governance import router as governance_router

    app.include_router(governance_router)
    from aegis.api.directory import router as directory_router
    from aegis.api.scim import router as scim_router

    app.include_router(directory_router)
    from aegis.api.signup_codes import router as signup_codes_router

    app.include_router(signup_codes_router)
    app.include_router(scim_router)
    from aegis.api.subscriptions import router as subscriptions_router

    app.include_router(subscriptions_router)
    from aegis.api.constraints import router as constraints_router

    app.include_router(constraints_router)
    from aegis.api.telemetry import router as telemetry_router

    app.include_router(telemetry_router)
    from aegis.api.inventory import router as inventory_router

    app.include_router(inventory_router)
    from aegis.api.tokenomics import router as tokenomics_router

    app.include_router(tokenomics_router)
    from aegis.api.confirmations import router as confirmations_router

    app.include_router(confirmations_router)
    app.include_router(router)

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(request: Request, exc: IntegrityError):
        return JSONResponse(
            {"detail": "Change conflicts with existing resources or scope constraints"},
            status_code=409,
        )

    @app.exception_handler(KernelError)
    async def kernel_error_handler(request: Request, exc: KernelError):
        request.app.state.metrics.kernel_errors.labels(status=str(exc.status)).inc()
        if hasattr(exc, "diagnostic"):
            request.app.state.metrics.constraint_rejections.labels(
                code=exc.diagnostic["code"]
            ).inc()
        return JSONResponse(
            {
                "detail": exc.message,
                **({"diagnostics": [exc.diagnostic]} if hasattr(exc, "diagnostic") else {}),
            },
            status_code=exc.status,
        )

    from aegis.compiler import DSLParseError

    @app.exception_handler(DSLParseError)
    async def dsl_error_handler(request: Request, exc: DSLParseError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    apply_instrumentation(app, sqlalchemy_async_engine=owned_engine)
    return app


app = create_app()
