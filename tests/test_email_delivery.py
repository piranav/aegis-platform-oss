"""Email backend selection, Resend payloads, and the invitation template."""

import asyncio
import json

import httpx
import pytest

from aegis.api.email import EmailDeliveryError, EmailService, invitation_message
from aegis.api.settings import ApiSettings


def test_backend_selection_prefers_resend_then_smtp_then_console():
    assert EmailService(ApiSettings()).backend is None
    assert EmailService(ApiSettings(allow_console_email=True)).backend == "console"
    assert EmailService(ApiSettings(smtp_host="smtp", allow_console_email=True)).backend == "smtp"
    both = ApiSettings(smtp_host="smtp", resend_api_key="re_x")
    assert EmailService(both).backend == "resend"
    assert EmailService(ApiSettings(email_provider="smtp", resend_api_key="re_x")).backend is None
    assert EmailService(ApiSettings(email_provider="resend")).configured is False


def test_resend_payload_and_errors():
    seen = []

    def handler(request):
        seen.append((request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"id": "abc"})

    settings = ApiSettings(
        resend_api_key="re_key",
        email_from="Acme <hi@acme.test>",
        email_reply_to="support@acme.test",
    )
    service = EmailService(settings, transport=httpx.MockTransport(handler))
    message_id = asyncio.run(
        service.send_invitation(
            to="a@acme.test",
            organization="Acme <Corp>",
            access="View rules (company-wide)",
            link="https://app/invite#t",
            invited_by="it@acme.test",
            expires_hours=168,
        )
    )
    assert message_id == "abc"
    auth, payload = seen[0]
    assert auth == "Bearer re_key"
    assert payload["from"] == "Acme <hi@acme.test>" and payload["to"] == ["a@acme.test"]
    assert payload["reply_to"] == ["support@acme.test"]
    assert payload["subject"] == "Join Acme <Corp> on AEGIS" and "AEGIS" in payload["text"]
    assert "it@acme.test invited you" in payload["text"] and "7 days" in payload["text"]
    assert "Acme &lt;Corp&gt;" in payload["html"], "organization names are HTML-escaped"

    failing = EmailService(
        settings,
        transport=httpx.MockTransport(lambda r: httpx.Response(422, json={"message": "bad"})),
    )
    with pytest.raises(EmailDeliveryError, match="bad"):
        asyncio.run(failing.send(to="a@acme.test", subject="s", body="b"))


def test_invitation_message_short_expiry():
    _, text, _ = invitation_message(
        organization="Acme",
        access="View activity (company-wide)",
        link="https://x",
        invited_by=None,
        name="Ana",
        expires_hours=24,
    )
    assert text.startswith("Hi Ana,") and "24 hours" in text and "You've been invited" in text


def test_verification_email_is_branded_html():
    sent = []
    service = EmailService(
        ApiSettings(resend_api_key="re_key"),
        transport=httpx.MockTransport(
            lambda r: sent.append(json.loads(r.content)) or httpx.Response(200, json={"id": "x"})
        ),
    )
    asyncio.run(service.send_verification_code(email="a@acme.test", code="123456"))
    assert sent[0]["subject"] == "Your AEGIS verification code: 123456"
    assert "123456" in sent[0]["html"] and "AEGIS" in sent[0]["html"]
    assert "reply_to" not in sent[0]
    images = {a["content_id"]: a for a in sent[0]["attachments"]}
    assert set(images) == {"aegis-symbol"}
    assert images["aegis-symbol"]["content_type"] == "image/png"
    assert 'src="cid:aegis-symbol"' in sent[0]["html"]


def test_smtp_message_embeds_brand_images(monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr("aegis.api.email.smtplib.SMTP", FakeSMTP)
    service = EmailService(ApiSettings(smtp_host="localhost", smtp_use_tls=False))
    asyncio.run(service.send_verification_code(email="a@acme.test", code="123456"))
    parts = {p.get("Content-ID"): p for p in sent[0].walk() if p.get_content_maintype() == "image"}
    assert set(parts) == {"<aegis-symbol>"}
