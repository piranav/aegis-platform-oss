"""Email delivery for verification codes, invitations, and subscription notices.

Backends, in ``auto`` order: Resend (``RESEND_API_KEY``), SMTP (``AEGIS_SMTP_HOST``), and
console logging when ``AEGIS_ALLOW_CONSOLE_EMAIL`` is set for local development.
"""

# ruff: noqa: E501  (the inline-styled HTML email template is clearer unwrapped)

from __future__ import annotations

import asyncio
import base64
import logging
import smtplib
from email.message import EmailMessage
from html import escape
from pathlib import Path

import httpx

from aegis.api.settings import ApiSettings

logger = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"
# Brand images travel inside the message as inline (CID) parts: email clients can't load
# images from a private dashboard URL, and Gmail blocks data: URIs.
_ASSETS = Path(__file__).with_name("email_assets")
BRAND_IMAGES = {
    "aegis-symbol": (_ASSETS / "aegis-symbol.png").read_bytes(),
}


def _inline_images(html: str | None) -> dict[str, bytes]:
    return {cid: data for cid, data in BRAND_IMAGES.items() if html and f"cid:{cid}" in html}


class EmailDeliveryError(RuntimeError):
    """The configured provider refused or failed to accept a message."""


class EmailService:
    def __init__(
        self, settings: ApiSettings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport

    @property
    def backend(self) -> str | None:
        s = self._settings
        if s.email_provider == "resend" or (s.email_provider == "auto" and s.resend_api_key):
            return "resend" if s.resend_api_key else None
        if s.email_provider == "smtp" or (s.email_provider == "auto" and s.smtp_host):
            return "smtp" if s.smtp_host else None
        if s.email_provider in {"console", "auto"} and s.allow_console_email:
            return "console"
        return None

    @property
    def configured(self) -> bool:
        return self.backend is not None

    @property
    def sender(self) -> str:
        return self._settings.email_from or self._settings.smtp_from

    async def send_verification_code(self, *, email: str, code: str) -> None:
        if self.backend == "console":
            logger.warning("Aegis verification code for %s: %s", email, code)
            return
        subject, text, html = verification_message(code)
        await self.send(to=email, subject=subject, body=text, html=html)

    async def send_signup_code(self, *, to: str, code: str, link: str, expires_at=None) -> None:
        subject, text, html = signup_code_message(code=code, link=link, expires_at=expires_at)
        await self.send(to=to, subject=subject, body=text, html=html)

    async def send_invitation(
        self,
        *,
        to: str,
        organization: str,
        access: str,
        link: str,
        invited_by: str | None = None,
        name: str | None = None,
        expires_hours: int = 168,
    ) -> str | None:
        subject, text, html = invitation_message(
            organization=organization,
            access=access,
            link=link,
            invited_by=invited_by,
            name=name,
            expires_hours=expires_hours,
        )
        return await self.send(to=to, subject=subject, body=text, html=html)

    async def send(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        cc: str | None = None,
        html: str | None = None,
    ) -> str | None:
        """Send one message and return the provider message id when there is one."""

        backend = self.backend
        if backend is None:
            raise RuntimeError(
                "No email provider is configured: set RESEND_API_KEY or AEGIS_SMTP_HOST"
            )
        if backend == "console":
            logger.warning("Aegis email to %s (cc %s): %s\n%s", to, cc, subject, body)
            return None
        if backend == "resend":
            return await self._send_resend(to, subject, body, cc, html)
        await asyncio.to_thread(self._send_smtp, to, subject, body, cc, html)
        return None

    async def _send_resend(
        self, to: str, subject: str, body: str, cc: str | None, html: str | None
    ) -> str | None:
        payload: dict = {"from": self.sender, "to": [to], "subject": subject, "text": body}
        if self._settings.email_reply_to:
            payload["reply_to"] = [self._settings.email_reply_to]
        if html:
            payload["html"] = html
        if images := _inline_images(html):
            payload["attachments"] = [
                {
                    "filename": f"{cid}.png",
                    "content": base64.b64encode(data).decode(),
                    "content_id": cid,
                    "content_type": "image/png",
                }
                for cid, data in images.items()
            ]
        if cc:
            payload["cc"] = [cc]
        async with httpx.AsyncClient(transport=self._transport, timeout=15) as client:
            response = await client.post(
                RESEND_URL,
                json=payload,
                headers={"authorization": f"Bearer {self._settings.resend_api_key}"},
            )
        if response.status_code >= 300:
            # Resend error bodies describe the problem (unverified domain, bad key) without
            # echoing the key, so they're safe to surface to the administrator.
            raise EmailDeliveryError(f"Resend rejected the message: {response.text[:300]}")
        return response.json().get("id")

    def _send_smtp(
        self, to: str, subject: str, body: str, cc: str | None, html: str | None
    ) -> None:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self.sender
        message["To"] = to
        if cc:
            message["Cc"] = cc
        if self._settings.email_reply_to:
            message["Reply-To"] = self._settings.email_reply_to
        message.set_content(body)
        if html:
            message.add_alternative(html, subtype="html")
            html_part = message.get_payload()[-1]
            for cid, data in _inline_images(html).items():
                html_part.add_related(
                    data, maintype="image", subtype="png", cid=f"<{cid}>", filename=f"{cid}.png"
                )

        with smtplib.SMTP(self._settings.smtp_host, self._settings.smtp_port) as smtp:
            if self._settings.smtp_use_tls:
                smtp.starttls()
            if self._settings.smtp_username and self._settings.smtp_password:
                smtp.login(self._settings.smtp_username, self._settings.smtp_password)
            smtp.send_message(message)


PRODUCT = "AEGIS"
ACCENT = "#2f7d6d"


def verification_message(code: str) -> tuple[str, str, str]:
    """Return ``(subject, text, html)`` for a signup verification code."""

    subject = f"Your {PRODUCT} verification code: {code}"
    text = (
        f"Your {PRODUCT} verification code is {code}. It expires in 15 minutes.\n\n"
        f"If you didn't try to sign up, you can ignore this email.\n\n{PRODUCT}"
    )
    body = f"""<h1 style="margin:0 0 12px;font-size:22px">Confirm your email</h1>
<p style="margin:0 0 20px;line-height:1.5">Enter this code to finish creating your {PRODUCT} account:</p>
<p style="margin:0 0 20px;font:600 32px/1 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.3em">{escape(code)}</p>
<p style="margin:0;font-size:13px;line-height:1.5;color:#78716c">The code expires in 15 minutes. If you didn't try to sign up, you can ignore this email.</p>"""
    return subject, text, _layout(body)


def signup_code_message(*, code: str, link: str, expires_at=None) -> tuple[str, str, str]:
    """Return ``(subject, text, html)`` for an invite to create an organization."""

    expiry = f" It expires on {expires_at:%B %-d, %Y}." if expires_at else ""
    subject = f"You're invited to {PRODUCT}"
    text = (
        f"You've been invited to set up your organization on {PRODUCT}.\n\n"
        f"Your invite code: {code}\n\nSign up here: {link}\n\n"
        f"The code works once, for this email address.{expiry}\n\n{PRODUCT}"
    )
    e = escape
    body = f"""<h1 style="margin:0 0 12px;font-size:22px">You&rsquo;re invited to {PRODUCT}</h1>
<p style="margin:0 0 20px;line-height:1.5">Set up your organization and start governing your AI agents. Your invite code:</p>
<p style="margin:0 0 24px;font:600 22px/1 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.08em">{e(code)}</p>
<a href="{e(link, quote=True)}" style="display:inline-block;background:{ACCENT};color:#fff;text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600">Create your organization</a>
<p style="margin:24px 0 0;font-size:13px;line-height:1.5;color:#78716c">The code works once, for this email address.{e(expiry)}</p>"""
    return subject, text, _layout(body)


def invitation_message(
    *,
    organization: str,
    access: str,
    link: str,
    invited_by: str | None,
    name: str | None,
    expires_hours: int,
) -> tuple[str, str, str]:
    """Return ``(subject, text, html)`` for an organization invitation."""

    expiry = f"{expires_hours // 24} days" if expires_hours >= 48 else f"{expires_hours} hours"
    greeting = f"Hi {name}," if name else "Hi,"
    inviter = f"{invited_by} invited you" if invited_by else "You've been invited"
    subject = f"Join {organization} on {PRODUCT}"
    text = (
        f"{greeting}\n\n{inviter} to join {organization} on {PRODUCT}.\n"
        f"Your access: {access}.\n\n"
        f"Accept the invitation: {link}\n\n"
        f"This link expires in {expiry}. If you weren't expecting it, you can ignore this email."
        f"\n\n{PRODUCT}"
    )
    e = escape
    body = f"""<h1 style="margin:0 0 20px;font-size:22px">Join {e(organization)}</h1>
<p style="margin:0 0 12px;line-height:1.5">{e(greeting)}</p>
<p style="margin:0 0 12px;line-height:1.5">{e(inviter)} to join <strong>{e(organization)}</strong> on {PRODUCT}.</p>
<p style="margin:0 0 24px;line-height:1.5;font-size:14px;color:#57534e">Your access: <strong>{e(access)}</strong>.</p>
<a href="{e(link, quote=True)}" style="display:inline-block;background:{ACCENT};color:#fff;text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600">Accept invitation</a>
<p style="margin:24px 0 0;font-size:13px;line-height:1.5;color:#78716c">This link expires in {expiry}. If you weren't expecting it, you can ignore this email.<br>Button not working? Paste this into your browser:<br><span style="word-break:break-all">{e(link)}</span></p>"""
    return subject, text, _layout(body)


def _layout(body: str) -> str:
    """Render the AEGIS email header and body."""

    font = "-apple-system,Segoe UI,Roboto,sans-serif"
    return f"""<!doctype html><html><body style="margin:0;background:#f5f5f4;font-family:{font};color:#1c1917">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:32px 16px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#fff;border-radius:12px;border:1px solid #e7e5e4">
<tr><td style="padding:28px 32px 0"><table role="presentation" cellpadding="0" cellspacing="0"><tr>
<td style="vertical-align:middle"><img src="cid:aegis-symbol" width="32" height="28" alt="" style="display:block;border:0"></td>
<td style="vertical-align:middle;padding-left:10px;font:700 16px/1 {font};letter-spacing:.2em;color:{ACCENT}">{PRODUCT}</td>
</tr></table></td></tr>
<tr><td style="padding:24px 32px 32px">
{body}
</td></tr>
</table></td></tr></table></body></html>"""
