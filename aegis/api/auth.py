"""API-key and JWT authentication for the FastAPI gateway."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import math
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from secrets import randbelow, token_urlsafe
from typing import Any
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from starlette.requests import Request

from aegis.api.cache import CacheBackend
from aegis.api.principal import Principal
from aegis.api.settings import ApiSettings
from aegis.api.stores import ApiKeyCandidate, ApiKeyStore


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class AuthService:
    def __init__(
        self,
        *,
        settings: ApiSettings,
        cache: CacheBackend,
        api_key_store: ApiKeyStore | None,
        password_hasher: PasswordHasher | None = None,
    ) -> None:
        self._settings = settings
        self._cache = cache
        self._api_key_store = api_key_store
        self._hasher = password_hasher or PasswordHasher()

    async def authenticate(self, request: Request) -> Principal:
        api_key = request.headers.get("x-api-key")
        authorization = request.headers.get("authorization", "")
        if api_key:
            return await self.authenticate_api_key(api_key)
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
            if token.count(".") == 2:
                return self.authenticate_jwt(token)
            return await self.authenticate_api_key(token)
        raise AuthError(401, "Missing API key or bearer token")

    async def authenticate_api_key(self, key: str) -> Principal:
        if self._api_key_store is None:
            raise AuthError(401, "API-key authentication is not configured")
        if len(key) < 9:
            raise AuthError(401, "Invalid API key")

        prefix = key[:8]
        digest = _key_digest(key)
        cache_key = _auth_cache_key(prefix, digest)
        cached = await self._cache.get_json(cache_key)
        if cached is not None:
            return _principal_from_cache(cached)

        candidates = await self._api_key_store.lookup_active_by_prefix(prefix)
        for candidate in candidates:
            if self._verify_key(candidate, key):
                principal = Principal(
                    organization_id=candidate.organization_id,
                    kind="api_key",
                    scopes=candidate.scopes,
                    agent_id=candidate.agent_id,
                    api_key_id=candidate.id,
                )
                payload = _principal_to_cache(principal)
                await self._cache.set_json(
                    cache_key,
                    payload,
                    self._settings.auth_cache_ttl_seconds,
                )
                await self._cache.set_json(
                    _auth_key_index(candidate.id),
                    {"cache_key": cache_key},
                    self._settings.auth_cache_ttl_seconds,
                )
                asyncio.create_task(
                    self._api_key_store.touch_last_used(candidate.id, candidate.organization_id)
                )
                return principal

        raise AuthError(401, "Invalid API key")

    def authenticate_jwt(self, token: str, *, audience: str = "aegis-api") -> Principal:
        secret = self._settings.jwt_secret
        if not secret:
            raise AuthError(401, "JWT authentication is not configured")
        payload = _decode_hs256_jwt(token, secret)
        # Older dashboard tokens did not carry aud; accept those only for API
        # authentication. Query-string stream tokens must be explicitly scoped.
        token_audience = payload.get("aud")
        if token_audience != audience and not (token_audience is None and audience == "aegis-api"):
            raise AuthError(401, "Invalid JWT audience")
        issuer = self._settings.jwt_issuer
        if issuer is not None and payload.get("iss") != issuer:
            raise AuthError(401, "Invalid JWT issuer")
        now = int(time.time())
        exp = payload.get("exp")
        if not _is_numeric_date(exp):
            raise AuthError(401, "JWT is missing a valid exp")
        if exp <= now:
            raise AuthError(401, "JWT has expired")
        nbf = payload.get("nbf")
        if nbf is not None:
            if not _is_numeric_date(nbf):
                raise AuthError(401, "Invalid JWT nbf")
            if nbf > now:
                raise AuthError(401, "JWT is not active yet")

        org_id = payload.get("org_id") or payload.get("organization_id")
        if org_id is None:
            raise AuthError(401, "JWT is missing org_id")
        scopes = payload.get("scopes", ())
        if isinstance(scopes, str):
            scopes = tuple(scopes.split())
        if not isinstance(scopes, (list, tuple)) or not all(
            isinstance(scope, str) for scope in scopes
        ):
            raise AuthError(401, "Invalid JWT scopes")
        try:
            organization_id = UUID(str(org_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise AuthError(401, "Invalid JWT org_id") from exc
        return Principal(
            organization_id=organization_id,
            kind="jwt",
            scopes=tuple(scopes),
            subject=str(payload.get("sub")) if payload.get("sub") is not None else None,
            role=str(payload.get("role")) if payload.get("role") is not None else None,
            user_id=_optional_uuid(payload.get("user_id")),
            session_version=payload.get("session_version", 0),
        )

    async def invalidate_key(self, key_id: UUID) -> None:
        index_key = _auth_key_index(key_id)
        cached = await self._cache.get_json(index_key)
        if cached and isinstance(cached.get("cache_key"), str):
            await self._cache.delete(cached["cache_key"], index_key)
        else:
            await self._cache.delete(index_key)

    def hash_key(self, key: str) -> str:
        return self._hasher.hash(key)

    def _verify_key(self, candidate: ApiKeyCandidate, key: str) -> bool:
        try:
            return bool(self._hasher.verify(candidate.key_hash, key))
        except (VerificationError, VerifyMismatchError):
            return False


def generate_api_key() -> tuple[str, str]:
    """Return ``(plain_key, prefix)`` for a new agent key."""

    plain_key = f"aegk_{token_urlsafe(36)}"
    return plain_key, plain_key[:8]


def generate_verification_code() -> str:
    """Return a six digit email verification code."""

    return f"{randbelow(1_000_000):06d}"


def hash_password(password: str) -> str:
    return PasswordHasher().hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return bool(PasswordHasher().verify(password_hash, password))
    except (VerificationError, VerifyMismatchError):
        return False


def make_dashboard_jwt(
    *,
    org_id: UUID,
    user_id: UUID,
    email: str,
    role: str,
    secret: str,
    issuer: str | None = None,
    ttl_seconds: int = 86400,
    audience: str = "aegis-api",
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "org_id": str(org_id),
        "sub": email,
        "user_id": str(user_id),
        "session_version": 2,
        "role": role,
        "scopes": ["*"] if role == "admin" else [],
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
        "aud": audience,
    }
    if issuer is not None:
        payload["iss"] = issuer
    return make_test_jwt(payload, secret)


def make_test_jwt(payload: dict[str, Any], secret: str) -> str:
    """Build an HS256 token for tests and local bootstrap scripts."""

    header = {"alg": "HS256", "typ": "JWT"}
    signing_input = ".".join(
        [
            _b64url_encode(json.dumps(header, separators=(",", ":")).encode()),
            _b64url_encode(json.dumps(payload, separators=(",", ":"), default=str).encode()),
        ]
    )
    signature = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def _decode_hs256_jwt(token: str, secret: str) -> dict[str, Any]:
    try:
        encoded_header, encoded_payload, encoded_signature = token.split(".")
        header = json.loads(_b64url_decode(encoded_header))
        payload = json.loads(_b64url_decode(encoded_payload))
        signature = _b64url_decode(encoded_signature)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise AuthError(401, "Invalid JWT") from exc
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise AuthError(401, "Invalid JWT")
    if header.get("alg") != "HS256":
        raise AuthError(401, "Unsupported JWT algorithm")
    signing_input = f"{encoded_header}.{encoded_payload}".encode()
    expected = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        raise AuthError(401, "Invalid JWT signature")
    return payload


def _is_numeric_date(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _key_digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _auth_cache_key(prefix: str, digest: str) -> str:
    return f"auth:key:{prefix}:{digest}"


def _auth_key_index(key_id: UUID) -> str:
    return f"auth:key-id:{key_id}"


def _principal_to_cache(principal: Principal) -> dict[str, Any]:
    payload = asdict(principal)
    payload["organization_id"] = str(principal.organization_id)
    payload["agent_id"] = str(principal.agent_id) if principal.agent_id else None
    payload["api_key_id"] = str(principal.api_key_id) if principal.api_key_id else None
    payload["scopes"] = list(principal.scopes)
    return payload


def _principal_from_cache(payload: dict[str, Any]) -> Principal:
    return Principal(
        organization_id=UUID(str(payload["organization_id"])),
        kind=payload["kind"],
        scopes=tuple(payload.get("scopes") or ()),
        agent_id=UUID(str(payload["agent_id"])) if payload.get("agent_id") else None,
        api_key_id=UUID(str(payload["api_key_id"])) if payload.get("api_key_id") else None,
        subject=payload.get("subject"),
        role=payload.get("role"),
    )


def _optional_uuid(value):
    try:
        return UUID(str(value)) if value is not None else None
    except (ValueError, TypeError) as exc:
        raise AuthError(401, "Invalid user identity") from exc


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _b64url_decode(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode())
