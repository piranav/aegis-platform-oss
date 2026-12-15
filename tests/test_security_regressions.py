"""Regression coverage for authentication and policy enforcement boundaries."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from aegis.api import routes
from aegis.api.auth import AuthError, AuthService, make_dashboard_jwt, make_test_jwt
from aegis.api.cache import InMemoryCache
from aegis.api.email import EmailService
from aegis.api.principal import Principal
from aegis.api.schemas import SignupVerifyRequest
from aegis.api.settings import ApiSettings
from aegis.classifiers import ActionClassification, OpenAIActionClassifier
from aegis.types import ActionContext


def test_stream_token_cannot_authenticate_as_dashboard_admin():
    auth = AuthService(
        settings=ApiSettings(jwt_secret="secret"), cache=InMemoryCache(), api_key_store=None
    )
    token = make_dashboard_jwt(
        org_id=uuid4(),
        user_id=uuid4(),
        email="u@test",
        role="admin",
        secret="secret",
        audience="aegis-audit-stream",
    )
    with pytest.raises(AuthError, match="audience"):
        auth.authenticate_jwt(token)
    assert auth.authenticate_jwt(token, audience="aegis-audit-stream").is_admin


@pytest.mark.asyncio
async def test_reading_rules_does_not_modify_policy_storage():
    session = SimpleNamespace(
        scalars=AsyncMock(return_value=[]), execute=AsyncMock(), flush=AsyncMock()
    )
    # No storage backend is available: a read must not access one or run cleanup.
    request = Request({"type": "http", "app": SimpleNamespace(state=SimpleNamespace())})
    result = await routes.list_rules(request, session, Principal(uuid4(), kind="api_key"))
    assert result == []
    session.execute.assert_not_called()
    session.flush.assert_not_called()


@pytest.mark.asyncio
async def test_missing_smtp_does_not_log_verification_secrets(caplog):
    with pytest.raises(RuntimeError, match="SMTP"):
        await EmailService(ApiSettings()).send_verification_code(email="u@test", code="123456")
    assert "123456" not in caplog.text


@pytest.mark.asyncio
async def test_console_email_requires_explicit_development_opt_in(caplog):
    await EmailService(ApiSettings(allow_console_email=True)).send_verification_code(
        email="u@test", code="123456"
    )
    assert "123456" in caplog.text


@pytest.mark.parametrize(
    "claims",
    [
        {},
        {"exp": "bad"},
        {"exp": None},
        {"exp": float("nan")},
        {"exp": True},
        {"nbf": []},
        {"org_id": "invalid"},
        {"scopes": 42},
    ],
)
def test_invalid_jwt_claims_are_rejected(claims):
    payload = {"org_id": str(uuid4()), "exp": datetime.now(UTC).timestamp() + 300}
    payload.update(claims)
    if not claims:
        payload.pop("exp")
    auth = AuthService(
        settings=ApiSettings(jwt_secret="test-secret"), cache=InMemoryCache(), api_key_store=None
    )
    with pytest.raises(AuthError) as error:
        auth.authenticate_jwt(make_test_jwt(payload, "test-secret"))
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_verification_attempts_commit_and_lockout(monkeypatch):
    row = SimpleNamespace(id=uuid4(), organization_id=uuid4())
    code = SimpleNamespace(attempts=0, expires_at=datetime.now(UTC) + timedelta(minutes=15))
    commits = []

    class Session:
        @asynccontextmanager
        async def begin(self):
            attempts = code.attempts
            try:
                yield
            except Exception:
                code.attempts = attempts
                raise
            else:
                commits.append(code.attempts)

        async def scalar(self, query):
            assert query._for_update_arg is not None
            return code

        async def flush(self):
            pass

    @asynccontextmanager
    async def session_factory():
        yield Session()

    monkeypatch.setattr(routes, "_lookup_dashboard_user", AsyncMock(return_value=row))
    monkeypatch.setattr(routes, "set_current_org", AsyncMock())
    monkeypatch.setattr(routes, "verify_password", lambda *args: False)
    code.code_hash = "hash"
    request = Request(
        {
            "type": "http",
            "app": SimpleNamespace(state=SimpleNamespace(session_factory=session_factory)),
        }
    )
    for _ in range(5):
        with pytest.raises(HTTPException) as error:
            await routes.signup_verify(
                SignupVerifyRequest(email="user@test", code="000000"), request
            )
        assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        await routes.signup_verify(SignupVerifyRequest(email="user@test", code="000000"), request)
    assert error.value.status_code == 429
    assert commits == [1, 2, 3, 4, 5]


@pytest.mark.asyncio
async def test_shell_command_cache_cannot_reuse_safe_classification():
    client = SimpleNamespace(
        responses=SimpleNamespace(
            parse=AsyncMock(
                side_effect=[
                    SimpleNamespace(
                        output_parsed=ActionClassification(
                            action_types=["aegis:ShellCommandAction"],
                            risk_level="aegis:LowRisk",
                            reasoning="read directory",
                        )
                    ),
                    SimpleNamespace(
                        output_parsed=ActionClassification(
                            action_types=["aegis:DestructiveAction"],
                            risk_level="aegis:CriticalRisk",
                            reasoning="delete files",
                        )
                    ),
                ]
            )
        )
    )
    classifier = OpenAIActionClassifier(client=client)
    await classifier.classify(
        ActionContext(agent_name="a", tool_name="Bash", tool_args={"command": "ls"})
    )
    result = await classifier.classify(
        ActionContext(agent_name="a", tool_name="Bash", tool_args={"command": "rm -rf /"})
    )
    assert result.risk_level == "aegis:CriticalRisk"
    assert client.responses.parse.await_count == 2
