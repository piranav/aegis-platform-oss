"""SCIM 2.0 provisioning endpoint (RFC 7643/7644) for Okta, Entra ID, JumpCloud, OneLogin, etc.

Each SCIM connection has its own bearer token. Users and groups pushed here become directory
people, mapped and invited exactly like Google or Microsoft syncs.
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, text

from aegis.db.session import set_current_org
from aegis.directory.models import DirectoryConnection, DirectoryGroup, DirectoryUser
from aegis.directory.service import deliver_pending
from aegis.directory.sync import SyncResult, reconcile

router = APIRouter(prefix="/scim/v2")

USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
ENTERPRISE = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
MEDIA = "application/scim+json"
FILTER = re.compile(r'^\s*([\w.:\[\]" ]+?)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)


class ScimError(Exception):
    def __init__(self, status: int, detail: str, scim_type: str | None = None):
        self.status, self.detail, self.scim_type = status, detail, scim_type


def scim(body, status=200):
    return JSONResponse(body, status_code=status, media_type=MEDIA)


def error(exc: ScimError):
    body = {"schemas": [ERROR_SCHEMA], "status": str(exc.status), "detail": exc.detail}
    if exc.scim_type:
        body["scimType"] = exc.scim_type
    return scim(body, exc.status)


@asynccontextmanager
async def scim_session(request: Request):
    """Authenticate the bearer token and open a tenant-scoped transaction."""

    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise ScimError(401, "Bearer token required")
    digest = sha256(header[7:].strip().encode()).hexdigest()
    factory = request.app.state.session_factory
    if factory is None:
        raise ScimError(503, "Database is required")
    async with factory() as session:
        async with session.begin():
            row = (
                await session.execute(
                    text("SELECT organization_id, connection_id FROM lookup_scim_token(:h)"),
                    {"h": digest},
                )
            ).first()
            if row is None:
                raise ScimError(401, "Invalid SCIM token")
            await set_current_org(session, row.organization_id)
            connection = await session.get(DirectoryConnection, row.connection_id)
            yield session, connection


def _base(request: Request) -> str:
    settings = request.app.state.settings
    return (settings.public_api_url or str(request.base_url)).rstrip("/") + "/scim/v2"


def user_resource(request, person: DirectoryUser) -> dict:
    raw = dict(person.scim_resource or {})
    given = (raw.get("name") or {}).get("givenName")
    family = (raw.get("name") or {}).get("familyName")
    resource = {
        "schemas": [USER_SCHEMA, ENTERPRISE],
        "id": str(person.id),
        "userName": raw.get("userName") or person.email,
        "name": {
            k: v
            for k, v in {
                "givenName": given,
                "familyName": family,
                "formatted": person.name,
            }.items()
            if v
        },
        "displayName": person.name,
        "emails": [{"value": person.email, "type": "work", "primary": True}],
        "active": person.status == "active",
        "title": person.title,
        ENTERPRISE: {"department": person.department} if person.department else {},
        "groups": [{"display": g} for g in person.groups or []],
        "meta": {
            "resourceType": "User",
            "created": person.first_seen_at.isoformat() if person.first_seen_at else None,
            "lastModified": person.last_seen_at.isoformat() if person.last_seen_at else None,
            "location": f"{_base(request)}/Users/{person.id}",
        },
    }
    if raw.get("externalId"):
        resource["externalId"] = raw["externalId"]
    return {k: v for k, v in resource.items() if v is not None}


def group_resource(request, group: DirectoryGroup) -> dict:
    return {
        "schemas": [GROUP_SCHEMA],
        "id": str(group.id),
        "displayName": group.display_name,
        **({"externalId": group.external_id} if group.external_id else {}),
        "members": [{"value": m} for m in group.member_ids or []],
        "meta": {
            "resourceType": "Group",
            "created": group.created_at.isoformat() if group.created_at else None,
            "location": f"{_base(request)}/Groups/{group.id}",
        },
    }


def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _apply_user_fields(person: DirectoryUser, raw: dict) -> None:
    """Project a (possibly partial-merged) SCIM user onto the directory row."""

    emails = raw.get("emails") or []
    primary = next((e for e in emails if e.get("primary")), emails[0] if emails else None)
    email = (primary or {}).get("value") or raw.get("userName") or ""
    if "@" not in email:
        raise ScimError(400, "A user needs a userName or email address", "invalidValue")
    name = raw.get("name") or {}
    person.email = email.strip().lower()
    person.name = (
        raw.get("displayName")
        or name.get("formatted")
        or " ".join(p for p in (name.get("givenName"), name.get("familyName")) if p)
        or None
    )
    person.title = raw.get("title")
    person.department = (raw.get(ENTERPRISE) or {}).get("department")
    person.status = "active" if _truthy(raw.get("active", True)) else "suspended"
    person.scim_resource = raw
    person.last_seen_at = datetime.now(UTC)


async def _settle(request, session, connection, people) -> None:
    """Map, invite, or deprovision after a change, and email any new invitations."""

    await session.flush()
    result = SyncResult()
    settings = request.app.state.settings
    await reconcile(session, connection, people, result, ttl_hours=settings.invitation_ttl_hours)
    await deliver_pending(session, request.app.state.email_service, settings, result)
    connection.last_sync_at = datetime.now(UTC)


async def _person(session, connection, user_id: str) -> DirectoryUser:
    try:
        uid = UUID(user_id)
    except ValueError as exc:
        raise ScimError(404, "User not found") from exc
    person = await session.get(DirectoryUser, uid)
    if person is None or person.connection_id != connection.id or person.status == "removed":
        raise ScimError(404, "User not found")
    return person


async def _group(session, connection, group_id: str) -> DirectoryGroup:
    try:
        gid = UUID(group_id)
    except ValueError as exc:
        raise ScimError(404, "Group not found") from exc
    group = await session.get(DirectoryGroup, gid)
    if group is None or group.connection_id != connection.id:
        raise ScimError(404, "Group not found")
    return group


async def _refresh_groups(session, connection, user_ids: set[str]) -> list[DirectoryUser]:
    """Recompute ``groups`` for people whose memberships changed; return them."""

    if not user_ids:
        return []
    ids = []
    for value in user_ids:
        try:
            ids.append(UUID(value))
        except ValueError:
            continue
    groups = list(
        await session.scalars(
            select(DirectoryGroup).where(DirectoryGroup.connection_id == connection.id)
        )
    )
    people = list(
        await session.scalars(
            select(DirectoryUser).where(
                DirectoryUser.connection_id == connection.id, DirectoryUser.id.in_(ids)
            )
        )
    )
    for person in people:
        person.groups = sorted(
            g.display_name for g in groups if str(person.id) in (g.member_ids or [])
        )
    return people


def _parse_filter(value: str | None) -> tuple[str, str] | None:
    if not value:
        return None
    match = FILTER.match(value)
    if not match:
        raise ScimError(400, f"Unsupported filter: {value}", "invalidFilter")
    return match.group(1).strip().lower(), match.group(2).replace('\\"', '"')


def _page(request, resources):
    start = max(int(request.query_params.get("startIndex", 1) or 1), 1)
    count = min(max(int(request.query_params.get("count", 100) or 100), 0), 500)
    window = resources[start - 1 : start - 1 + count]
    return scim(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": len(resources),
            "startIndex": start,
            "itemsPerPage": len(window),
            "Resources": window,
        }
    )


def handles_errors(fn):
    from functools import wraps

    @wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ScimError as exc:
            return error(exc)
        except ValueError as exc:
            return error(ScimError(400, str(exc), "invalidValue"))

    return wrapper


# ------------------------------------------------------------------------------ discovery


@router.get("/ServiceProviderConfig")
async def service_provider_config():
    return scim(
        {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
            "patch": {"supported": True},
            "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
            "filter": {"supported": True, "maxResults": 500},
            "changePassword": {"supported": False},
            "sort": {"supported": False},
            "etag": {"supported": False},
            "authenticationSchemes": [
                {
                    "type": "oauthbearertoken",
                    "name": "Bearer token",
                    "description": "Token generated in Aegis → Organization → Directory",
                    "primary": True,
                }
            ],
        }
    )


@router.get("/ResourceTypes")
async def resource_types():
    return scim(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": 2,
            "Resources": [
                {
                    "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"],
                    "id": "User",
                    "name": "User",
                    "endpoint": "/Users",
                    "schema": USER_SCHEMA,
                    "schemaExtensions": [{"schema": ENTERPRISE, "required": False}],
                },
                {
                    "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"],
                    "id": "Group",
                    "name": "Group",
                    "endpoint": "/Groups",
                    "schema": GROUP_SCHEMA,
                },
            ],
        }
    )


@router.get("/Schemas")
async def schemas():
    return scim({"schemas": [LIST_SCHEMA], "totalResults": 0, "Resources": []})


# ---------------------------------------------------------------------------------- users


@router.get("/Users")
@handles_errors
async def list_users(request: Request):
    async with scim_session(request) as (session, connection):
        query = select(DirectoryUser).where(
            DirectoryUser.connection_id == connection.id, DirectoryUser.status != "removed"
        )
        parsed = _parse_filter(request.query_params.get("filter"))
        people = list(await session.scalars(query.order_by(DirectoryUser.first_seen_at)))
        if parsed:
            attribute, value = parsed
            value = value.lower()
            if attribute == "username":
                people = [
                    p
                    for p in people
                    if ((p.scim_resource or {}).get("userName") or p.email).lower() == value
                ]
            elif attribute == "externalid":
                people = [
                    p
                    for p in people
                    if str((p.scim_resource or {}).get("externalId", "")).lower() == value
                ]
            elif attribute.startswith("emails"):
                people = [p for p in people if p.email == value]
            else:
                raise ScimError(400, f"Unsupported filter attribute {attribute}", "invalidFilter")
        return _page(request, [user_resource(request, p) for p in people])


@router.post("/Users")
@handles_errors
async def create_user(request: Request):
    raw = await request.json()
    async with scim_session(request) as (session, connection):
        user_name = str(raw.get("userName") or "").strip().lower()
        existing = await session.scalar(
            select(DirectoryUser).where(
                DirectoryUser.connection_id == connection.id,
                DirectoryUser.status != "removed",
                func.lower(DirectoryUser.scim_resource["userName"].astext) == user_name,
            )
        )
        if existing is not None:
            raise ScimError(409, "A user with this userName already exists", "uniqueness")
        person_id = uuid4()
        person = DirectoryUser(
            id=person_id,
            organization_id=connection.organization_id,
            connection_id=connection.id,
            external_id=str(person_id),
            email="",
            groups=[],
            first_seen_at=datetime.now(UTC),
        )
        _apply_user_fields(person, raw)
        session.add(person)
        await _settle(request, session, connection, [person])
        return scim(user_resource(request, person), 201)


@router.get("/Users/{user_id}")
@handles_errors
async def get_user(user_id: str, request: Request):
    async with scim_session(request) as (session, connection):
        return scim(user_resource(request, await _person(session, connection, user_id)))


@router.put("/Users/{user_id}")
@handles_errors
async def replace_user(user_id: str, request: Request):
    raw = await request.json()
    async with scim_session(request) as (session, connection):
        person = await _person(session, connection, user_id)
        _apply_user_fields(person, raw)
        await _settle(request, session, connection, [person])
        return scim(user_resource(request, person))


def _set_path(raw: dict, path: str, value) -> None:
    lowered = path.lower()
    if lowered.startswith(ENTERPRISE.lower() + ":"):
        raw.setdefault(ENTERPRISE, {})[path.split(":")[-1]] = value
    elif lowered.startswith("emails"):
        raw["emails"] = [{"value": value, "type": "work", "primary": True}]
    elif lowered.startswith("name."):
        raw.setdefault("name", {})[path.split(".", 1)[1]] = value
    else:
        raw[path] = value


@router.patch("/Users/{user_id}")
@handles_errors
async def patch_user(user_id: str, request: Request):
    body = await request.json()
    async with scim_session(request) as (session, connection):
        person = await _person(session, connection, user_id)
        raw = dict(person.scim_resource or {})
        for op in body.get("Operations") or []:
            kind = str(op.get("op", "")).lower()
            path = op.get("path")
            value = op.get("value")
            if kind not in {"add", "replace", "remove"}:
                raise ScimError(400, f"Unsupported operation {kind}", "invalidSyntax")
            if kind == "remove":
                if path:
                    raw.pop(path, None)
                continue
            if path:
                _set_path(raw, path, value)
            elif isinstance(value, dict):
                for key, item in value.items():
                    _set_path(raw, key, item)
        _apply_user_fields(person, raw)
        await _settle(request, session, connection, [person])
        return scim(user_resource(request, person))


@router.delete("/Users/{user_id}")
@handles_errors
async def delete_user(user_id: str, request: Request):
    async with scim_session(request) as (session, connection):
        person = await _person(session, connection, user_id)
        person.status = "removed"
        await _settle(request, session, connection, [person])
        return Response(status_code=204)


# --------------------------------------------------------------------------------- groups


@router.get("/Groups")
@handles_errors
async def list_groups(request: Request):
    async with scim_session(request) as (session, connection):
        groups = list(
            await session.scalars(
                select(DirectoryGroup)
                .where(DirectoryGroup.connection_id == connection.id)
                .order_by(DirectoryGroup.created_at)
            )
        )
        parsed = _parse_filter(request.query_params.get("filter"))
        if parsed:
            attribute, value = parsed
            if attribute == "displayname":
                groups = [g for g in groups if g.display_name.lower() == value.lower()]
            elif attribute == "externalid":
                groups = [g for g in groups if (g.external_id or "") == value]
            else:
                raise ScimError(400, f"Unsupported filter attribute {attribute}", "invalidFilter")
        return _page(request, [group_resource(request, g) for g in groups])


@router.post("/Groups")
@handles_errors
async def create_group(request: Request):
    raw = await request.json()
    async with scim_session(request) as (session, connection):
        name = str(raw.get("displayName") or "").strip()
        if not name:
            raise ScimError(400, "displayName is required", "invalidValue")
        duplicate = await session.scalar(
            select(DirectoryGroup).where(
                DirectoryGroup.connection_id == connection.id,
                DirectoryGroup.display_name == name,
            )
        )
        if duplicate is not None:
            raise ScimError(409, "A group with this displayName already exists", "uniqueness")
        members = [str(m.get("value")) for m in raw.get("members") or [] if m.get("value")]
        group = DirectoryGroup(
            organization_id=connection.organization_id,
            connection_id=connection.id,
            display_name=name,
            external_id=raw.get("externalId"),
            member_ids=members,
            created_at=datetime.now(UTC),
        )
        session.add(group)
        await session.flush()
        people = await _refresh_groups(session, connection, set(members))
        await _settle(request, session, connection, people)
        return scim(group_resource(request, group), 201)


@router.get("/Groups/{group_id}")
@handles_errors
async def get_group(group_id: str, request: Request):
    async with scim_session(request) as (session, connection):
        return scim(group_resource(request, await _group(session, connection, group_id)))


@router.put("/Groups/{group_id}")
@handles_errors
async def replace_group(group_id: str, request: Request):
    raw = await request.json()
    async with scim_session(request) as (session, connection):
        group = await _group(session, connection, group_id)
        before = set(group.member_ids or [])
        group.display_name = raw.get("displayName") or group.display_name
        group.member_ids = [str(m["value"]) for m in raw.get("members") or [] if m.get("value")]
        await session.flush()
        people = await _refresh_groups(session, connection, before | set(group.member_ids))
        await _settle(request, session, connection, people)
        return scim(group_resource(request, group))


MEMBER_FILTER = re.compile(r'members\[value eq "([^"]+)"\]', re.IGNORECASE)


@router.patch("/Groups/{group_id}")
@handles_errors
async def patch_group(group_id: str, request: Request):
    body = await request.json()
    async with scim_session(request) as (session, connection):
        group = await _group(session, connection, group_id)
        before = set(group.member_ids or [])
        members = list(group.member_ids or [])
        for op in body.get("Operations") or []:
            kind = str(op.get("op", "")).lower()
            path = op.get("path") or ""
            value = op.get("value")
            values = (
                [str(v.get("value")) for v in value or [] if isinstance(v, dict)]
                if (isinstance(value, list))
                else []
            )
            if path.lower() == "members":
                if kind == "add":
                    members += [v for v in values if v not in members]
                elif kind == "remove":
                    members = [m for m in members if m not in values] if values else []
                elif kind == "replace":
                    members = values
            elif MEMBER_FILTER.match(path) and kind == "remove":
                target = MEMBER_FILTER.match(path).group(1)
                members = [m for m in members if m != target]
            elif path.lower() == "displayname" and kind == "replace":
                group.display_name = str(value)
            elif not path and isinstance(value, dict):
                group.display_name = value.get("displayName") or group.display_name
                if "members" in value:
                    members = [str(m["value"]) for m in value["members"] or [] if m.get("value")]
            else:
                raise ScimError(400, f"Unsupported group operation {kind} {path}", "invalidPath")
        group.member_ids = members
        await session.flush()
        people = await _refresh_groups(session, connection, before | set(members))
        await _settle(request, session, connection, people)
        return scim(group_resource(request, group))


@router.delete("/Groups/{group_id}")
@handles_errors
async def delete_group(group_id: str, request: Request):
    async with scim_session(request) as (session, connection):
        group = await _group(session, connection, group_id)
        affected = set(group.member_ids or [])
        await session.delete(group)
        await session.flush()
        people = await _refresh_groups(session, connection, affected)
        await _settle(request, session, connection, people)
        return Response(status_code=204)
