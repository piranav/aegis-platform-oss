"""Microsoft 365 / Entra ID directory via tenant admin consent and Microsoft Graph.

The Aegis app registration is multi-tenant with *application* permissions ``User.Read.All``
and ``GroupMember.Read.All``. A Global Administrator (or Privileged Role Administrator)
consents once for their tenant; Aegis then uses client credentials, so no per-tenant secret is
stored, only the tenant id.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

import httpx

from aegis.directory.google import DirectoryProviderError, _error
from aegis.directory.sync import DirectoryRecord

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
TENANT_ID = re.compile(r"^[0-9a-fA-F-]{36}$")


def authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    return f"{LOGIN}/organizations/v2.0/adminconsent?" + urlencode(
        {
            "client_id": client_id,
            "scope": "https://graph.microsoft.com/.default",
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )


def validate_tenant(tenant: str) -> str:
    if not TENANT_ID.match(tenant or ""):
        raise DirectoryProviderError("Microsoft didn't return a valid tenant id")
    return tenant.lower()


async def fetch_directory(
    tenant: str, *, client_id: str, client_secret: str, transport=None
) -> list[DirectoryRecord]:
    async with httpx.AsyncClient(transport=transport, timeout=30) as client:
        response = await client.post(
            f"{LOGIN}/{validate_tenant(tenant)}/oauth2/v2.0/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
        )
        if response.status_code != 200:
            raise DirectoryProviderError(
                f"Microsoft rejected Aegis for this tenant ({_error(response)}). "
                "An administrator may have removed consent; reconnect Microsoft 365."
            )
        client.headers["authorization"] = f"Bearer {response.json()['access_token']}"
        users = await _paged(
            client,
            f"{GRAPH}/users?$top=999&$select=id,displayName,mail,userPrincipalName,"
            "accountEnabled,department,jobTitle,userType",
        )
        groups = await _paged(client, f"{GRAPH}/groups?$top=999&$select=id,displayName")
        memberships: dict[str, list[str]] = {}
        for group in groups:
            members = await _paged(
                client,
                f"{GRAPH}/groups/{group['id']}/transitiveMembers/microsoft.graph.user"
                "?$top=999&$select=id",
            )
            for member in members:
                memberships.setdefault(member["id"], []).append(group["displayName"])
    records = []
    for user in users:
        email = user.get("mail") or user.get("userPrincipalName") or ""
        # Guests (B2B collaborators) aren't employees of this organization.
        if user.get("userType") == "Guest" or "#EXT#" in email:
            continue
        records.append(
            DirectoryRecord(
                external_id=user["id"],
                email=email,
                name=user.get("displayName"),
                active=bool(user.get("accountEnabled", True)),
                department=user.get("department"),
                title=user.get("jobTitle"),
                groups=sorted(memberships.get(user["id"], [])),
            )
        )
    return records


async def _paged(client: httpx.AsyncClient, url: str) -> list[dict]:
    items: list[dict] = []
    next_url: str | None = url
    while next_url:
        response = await client.get(next_url)
        if response.status_code == 403:
            raise DirectoryProviderError(
                "Microsoft Graph denied directory access. Ask a Global Administrator to "
                "grant admin consent for User.Read.All and GroupMember.Read.All."
            )
        if response.status_code != 200:
            raise DirectoryProviderError(f"Microsoft Graph error: {_error(response)}")
        body = response.json()
        items.extend(body.get("value", []))
        next_url = body.get("@odata.nextLink")
    return items
