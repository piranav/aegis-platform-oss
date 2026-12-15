"""Google Workspace directory via OAuth admin consent and the Admin SDK Directory API.

The connecting person must be a Workspace administrator (super admin, or a delegated admin
with Users and Groups read privileges). Aegis stores only the encrypted refresh token.
"""

from __future__ import annotations

import base64
import json
from urllib.parse import urlencode

import httpx

from aegis.directory.sync import DirectoryRecord

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://admin.googleapis.com/admin/directory/v1"
SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/admin.directory.user.readonly",
    "https://www.googleapis.com/auth/admin.directory.group.readonly",
)


class DirectoryProviderError(Exception):
    """A provider call failed in a way the administrator can act on."""


def authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    return f"{AUTH_URL}?" + urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            # Always return a refresh token, even if this admin consented before.
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
    )


async def exchange_code(
    code: str, *, client_id: str, client_secret: str, redirect_uri: str, transport=None
) -> tuple[str, str]:
    """Return ``(refresh_token, workspace_domain)`` for an authorization code."""

    async with httpx.AsyncClient(transport=transport, timeout=20) as client:
        response = await client.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if response.status_code != 200:
        raise DirectoryProviderError(f"Google rejected the authorization: {_error(response)}")
    tokens = response.json()
    granted = set(tokens.get("scope", "").split())
    missing = [s for s in SCOPES[2:] if s not in granted]
    if missing:
        raise DirectoryProviderError(
            "Directory read access wasn't granted. Approve every requested permission."
        )
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise DirectoryProviderError("Google didn't return a refresh token. Try connecting again.")
    claims = _unverified_claims(tokens.get("id_token", ""))
    domain = claims.get("hd")
    if not domain:
        raise DirectoryProviderError(
            "Sign in with a Google Workspace administrator account, not a personal Gmail account."
        )
    return refresh, domain


async def fetch_directory(
    refresh_token: str, *, client_id: str, client_secret: str, transport=None
) -> list[DirectoryRecord]:
    async with httpx.AsyncClient(transport=transport, timeout=30) as client:
        response = await client.post(
            TOKEN_URL,
            data={
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
            },
        )
        if response.status_code != 200:
            raise DirectoryProviderError(
                f"Google access was revoked or expired ({_error(response)}). Reconnect Google."
            )
        client.headers["authorization"] = f"Bearer {response.json()['access_token']}"
        users = await _paged(client, f"{API}/users", "users", customer="my_customer")
        groups = await _paged(client, f"{API}/groups", "groups", customer="my_customer")
        memberships: dict[str, list[str]] = {}
        for group in groups:
            members = await _paged(
                client,
                f"{API}/groups/{group['id']}/members",
                "members",
                includeDerivedMembership="true",
            )
            for member in members:
                if member.get("type") == "USER" and member.get("id"):
                    memberships.setdefault(member["id"], []).append(group["email"])
    records = []
    for user in users:
        org = (user.get("organizations") or [{}])[0]
        records.append(
            DirectoryRecord(
                external_id=user["id"],
                email=user["primaryEmail"],
                name=(user.get("name") or {}).get("fullName"),
                active=not user.get("suspended") and not user.get("archived"),
                department=org.get("department"),
                title=org.get("title"),
                org_unit_path=user.get("orgUnitPath"),
                groups=sorted(memberships.get(user["id"], [])),
            )
        )
    return records


async def _paged(client: httpx.AsyncClient, url: str, key: str, **params) -> list[dict]:
    items: list[dict] = []
    token = None
    while True:
        query = {**params, "maxResults": 200 if key != "users" else 500}
        if token:
            query["pageToken"] = token
        response = await client.get(url, params=query)
        if response.status_code == 403:
            raise DirectoryProviderError(
                "The connected Google account can't read the directory. Reconnect with a "
                "Workspace administrator that has Users and Groups read privileges."
            )
        if response.status_code != 200:
            raise DirectoryProviderError(f"Google Directory API error: {_error(response)}")
        body = response.json()
        items.extend(body.get(key, []))
        token = body.get("nextPageToken")
        if not token:
            return items


def _unverified_claims(id_token: str) -> dict:
    # The token came straight from Google's token endpoint over TLS, so we only read it.
    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


def _error(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    error = body.get("error")
    if isinstance(error, dict):
        return error.get("message") or f"HTTP {response.status_code}"
    return body.get("error_description") or error or f"HTTP {response.status_code}"
