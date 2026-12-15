"""Environment-backed settings for the Aegis API gateway."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ApiSettings:
    database_url: str | None = None
    maintenance_database_url: str | None = None
    fuseki_url: str | None = None
    valkey_url: str | None = None
    nats_url: str | None = None
    nats_audit_stream: str = "AEGIS_AUDIT"
    jwt_secret: str | None = None
    jwt_issuer: str | None = None
    jwt_ttl_seconds: int = 86400
    secret_encryption_key: str | None = None
    classifier_provider: Literal["auto", "openai", "anthropic", "gemini", "pattern", "jev"] = (
        "auto"
    )
    classifier_model: str | None = None
    output_classifier_model: str = "gpt-4.1-nano"
    # Second, semantic layer of tool-result screening after the deterministic detectors:
    # "auto": Jev when the classifier provider is "jev", none for "pattern", else the LLM.
    output_semantic_classifier: Literal["auto", "llm", "typesafe", "none"] = "auto"
    typesafe_api_key: str | None = None
    # Platform-owned model keys used for every tenant (evaluation and the Assistant).
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    typesafe_model: str = "jev-latest"
    auth_cache_ttl_seconds: int = 60
    eval_cache_ttl_seconds: int = 3600
    rate_limit_requests: int = 120
    rate_limit_window_seconds: int = 60
    enable_rate_limit: bool = True
    cors_origins: tuple[str, ...] = (
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    )
    app_name: str = "Aegis API"
    otel_exporter_endpoint: str | None = None
    otel_service_name: str = "aegis-api"
    otel_environment: str = "development"
    otel_resource_attributes: str | None = None
    audit_retention_days: int = 30
    audit_archive_s3_bucket: str | None = None
    audit_archive_s3_endpoint_url: str | None = None
    audit_archive_s3_region: str | None = None
    audit_archive_s3_prefix: str = "audit-log-cache"
    audit_archive_s3_access_key_id: str | None = None
    audit_archive_s3_secret_access_key: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "Aegis <noreply@aegis.dev>"
    smtp_use_tls: bool = True
    allow_console_email: bool = False
    # "auto" uses Resend when RESEND_API_KEY is set, then SMTP, then console (if allowed).
    email_provider: Literal["auto", "resend", "smtp", "console"] = "auto"
    resend_api_key: str | None = None
    email_from: str | None = None
    email_reply_to: str | None = None
    invitation_ttl_hours: int = 168
    # "invite": creating a new organization requires a signup code. "open": anyone can.
    signup_mode: Literal["invite", "open"] = "invite"
    # Platform administrators (by email) can issue signup codes from the dashboard.
    platform_admin_emails: tuple[str, ...] = ()
    google_client_id: str | None = None
    google_client_secret: str | None = None
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    directory_sync_interval_seconds: int = 0
    chat_debug: bool = False
    dashboard_url: str = "http://localhost:3000"
    public_api_url: str | None = None
    plugin_marketplace: str = "piranav/aegis-sdk"
    plugin_marketplace_ref: str = ""
    subscription_inactivity_hours: int = 72
    subscription_reminder_interval_hours: int = 72
    subscription_max_reminders: int = 3
    subscription_monitor_interval_seconds: int = 0

    @classmethod
    def from_env(cls) -> ApiSettings:
        return cls(
            database_url=os.getenv("DATABASE_URL"),
            maintenance_database_url=os.getenv("AEGIS_MAINTENANCE_DATABASE_URL"),
            fuseki_url=os.getenv("FUSEKI_URL"),
            valkey_url=os.getenv("VALKEY_URL") or os.getenv("REDIS_URL"),
            nats_url=os.getenv("NATS_URL"),
            nats_audit_stream=os.getenv("AEGIS_NATS_AUDIT_STREAM", "AEGIS_AUDIT"),
            jwt_secret=os.getenv("AEGIS_JWT_SECRET"),
            jwt_issuer=os.getenv("AEGIS_JWT_ISSUER"),
            jwt_ttl_seconds=_int_env("AEGIS_JWT_TTL_SECONDS", 86400),
            secret_encryption_key=os.getenv("AEGIS_SECRET_ENCRYPTION_KEY"),
            classifier_provider=_literal_provider(os.getenv("AEGIS_CLASSIFIER_PROVIDER", "auto")),
            classifier_model=os.getenv("AEGIS_CLASSIFIER_MODEL"),
            output_classifier_model=os.getenv(
                "AEGIS_OUTPUT_CLASSIFIER_MODEL",
                "gpt-4.1-nano",
            ),
            output_semantic_classifier=_semantic_layer(
                os.getenv("AEGIS_OUTPUT_SEMANTIC_CLASSIFIER", "auto")
            ),
            typesafe_api_key=os.getenv("TYPESAFE_API_KEY") or None,
            openai_api_key=os.getenv("OPENAI_API_KEY") or None,
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
            typesafe_model=os.getenv("AEGIS_TYPESAFE_MODEL", "jev-latest"),
            auth_cache_ttl_seconds=_int_env("AEGIS_AUTH_CACHE_TTL_SECONDS", 60),
            eval_cache_ttl_seconds=_int_env("AEGIS_EVAL_CACHE_TTL_SECONDS", 3600),
            rate_limit_requests=_int_env("AEGIS_RATE_LIMIT_REQUESTS", 120),
            rate_limit_window_seconds=_int_env("AEGIS_RATE_LIMIT_WINDOW_SECONDS", 60),
            enable_rate_limit=_bool_env("AEGIS_ENABLE_RATE_LIMIT", True),
            cors_origins=_tuple_env(
                "AEGIS_CORS_ORIGINS",
                ("http://127.0.0.1:3000", "http://localhost:3000"),
            ),
            app_name=os.getenv("AEGIS_API_NAME", "Aegis API"),
            otel_exporter_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"),
            otel_service_name=os.getenv("OTEL_SERVICE_NAME", "aegis-api"),
            otel_environment=os.getenv("OTEL_DEPLOYMENT_ENVIRONMENT", "development"),
            otel_resource_attributes=os.getenv("OTEL_RESOURCE_ATTRIBUTES"),
            audit_retention_days=_int_env("AEGIS_AUDIT_RETENTION_DAYS", 30),
            audit_archive_s3_bucket=os.getenv("AEGIS_AUDIT_ARCHIVE_S3_BUCKET"),
            audit_archive_s3_endpoint_url=os.getenv("AEGIS_AUDIT_ARCHIVE_S3_ENDPOINT_URL"),
            audit_archive_s3_region=os.getenv("AEGIS_AUDIT_ARCHIVE_S3_REGION"),
            audit_archive_s3_prefix=os.getenv(
                "AEGIS_AUDIT_ARCHIVE_S3_PREFIX",
                "audit-log-cache",
            ),
            audit_archive_s3_access_key_id=os.getenv("AEGIS_AUDIT_ARCHIVE_S3_ACCESS_KEY_ID"),
            audit_archive_s3_secret_access_key=os.getenv(
                "AEGIS_AUDIT_ARCHIVE_S3_SECRET_ACCESS_KEY",
            ),
            smtp_host=os.getenv("AEGIS_SMTP_HOST"),
            smtp_port=_int_env("AEGIS_SMTP_PORT", 587),
            smtp_username=os.getenv("AEGIS_SMTP_USERNAME"),
            smtp_password=os.getenv("AEGIS_SMTP_PASSWORD"),
            smtp_from=os.getenv("AEGIS_SMTP_FROM", "Aegis <noreply@aegis.dev>"),
            smtp_use_tls=_bool_env("AEGIS_SMTP_USE_TLS", True),
            allow_console_email=_bool_env("AEGIS_ALLOW_CONSOLE_EMAIL", False),
            email_provider=_email_provider(os.getenv("AEGIS_EMAIL_PROVIDER", "auto")),
            resend_api_key=os.getenv("RESEND_API_KEY") or None,
            email_from=os.getenv("AEGIS_EMAIL_FROM") or None,
            email_reply_to=os.getenv("AEGIS_EMAIL_REPLY_TO") or None,
            invitation_ttl_hours=_int_env("AEGIS_INVITATION_TTL_HOURS", 168),
            signup_mode=_signup_mode(os.getenv("AEGIS_SIGNUP_MODE", "invite")),
            platform_admin_emails=tuple(
                e.lower() for e in _tuple_env("AEGIS_PLATFORM_ADMIN_EMAILS", ())
            ),
            google_client_id=os.getenv("AEGIS_GOOGLE_CLIENT_ID") or None,
            google_client_secret=os.getenv("AEGIS_GOOGLE_CLIENT_SECRET") or None,
            microsoft_client_id=os.getenv("AEGIS_MICROSOFT_CLIENT_ID") or None,
            microsoft_client_secret=os.getenv("AEGIS_MICROSOFT_CLIENT_SECRET") or None,
            directory_sync_interval_seconds=_int_env("AEGIS_DIRECTORY_SYNC_INTERVAL_SECONDS", 0),
            dashboard_url=os.getenv("AEGIS_DASHBOARD_URL", "http://localhost:3000").rstrip("/"),
            public_api_url=os.getenv("AEGIS_PUBLIC_API_URL"),
            plugin_marketplace=os.getenv(
                "AEGIS_PLUGIN_MARKETPLACE",
                os.getenv("AEGIS_CLAUDE_PLUGIN_MARKETPLACE", "piranav/aegis-sdk"),
            ),
            plugin_marketplace_ref=os.getenv("AEGIS_PLUGIN_MARKETPLACE_REF", ""),
            subscription_inactivity_hours=_int_env("AEGIS_SUBSCRIPTION_INACTIVITY_HOURS", 72),
            subscription_reminder_interval_hours=_int_env(
                "AEGIS_SUBSCRIPTION_REMINDER_INTERVAL_HOURS", 72
            ),
            subscription_max_reminders=_int_env("AEGIS_SUBSCRIPTION_MAX_REMINDERS", 3),
            subscription_monitor_interval_seconds=_int_env(
                "AEGIS_SUBSCRIPTION_MONITOR_INTERVAL_SECONDS", 0
            ),
            chat_debug=_bool_env("AEGIS_CHAT_DEBUG", _bool_env("AEGIS_DEBUG", False)),
        )


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    return int(value)


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _tuple_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = os.getenv(name)
    if value is None:
        return default
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _literal_provider(
    value: str,
) -> Literal["auto", "openai", "anthropic", "gemini", "pattern", "jev"]:
    if value not in {"auto", "openai", "anthropic", "gemini", "pattern", "jev"}:
        raise ValueError(f"Unsupported AEGIS_CLASSIFIER_PROVIDER: {value!r}")
    return value  # type: ignore[return-value]


def _signup_mode(value: str) -> Literal["invite", "open"]:
    if value not in {"invite", "open"}:
        raise ValueError(f"Unsupported AEGIS_SIGNUP_MODE: {value!r}")
    return value  # type: ignore[return-value]


def _email_provider(value: str) -> Literal["auto", "resend", "smtp", "console"]:
    if value not in {"auto", "resend", "smtp", "console"}:
        raise ValueError(f"Unsupported AEGIS_EMAIL_PROVIDER: {value!r}")
    return value  # type: ignore[return-value]


def _semantic_layer(value: str) -> Literal["auto", "llm", "typesafe", "none"]:
    if value not in {"auto", "llm", "typesafe", "none"}:
        raise ValueError(f"Unsupported AEGIS_OUTPUT_SEMANTIC_CLASSIFIER: {value!r}")
    return value  # type: ignore[return-value]
