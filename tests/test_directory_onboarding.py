"""Directory onboarding: emailed invitations, Google Workspace, Microsoft 365, SCIM, and CSV.

Google, Microsoft Graph, and Resend are served by an in-process mock transport so the whole
flow (connect, sync, map, invite email, accept, deprovision) runs against real PostgreSQL.
Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

import base64
import json
import re
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from aegis.api.email import EmailService
from aegis.api.secrets import SecretCipher
from tests.test_kernel_integration import (  # noqa: F401
    URL,
    company_grants,
    platform,
    setup_teams,
    team_grants,
)

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)
TENANT = "11111111-2222-3333-4444-555555555555"


def _id_token(claims):
    encode = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{encode({'alg': 'RS256'})}.{encode(claims)}.sig"


class FakeProviders:
    """Google OAuth + Admin SDK, Entra token + Graph, and Resend, all in memory."""

    def __init__(self):
        self.emails = []
        self.google_users = [
            {
                "id": "g1",
                "primaryEmail": "ana@acme.test",
                "name": {"fullName": "Ana Eng"},
                "orgUnitPath": "/Engineering/Platform",
                "organizations": [{"department": "Engineering", "title": "SRE"}],
            },
            {
                "id": "g2",
                "primaryEmail": "bo@acme.test",
                "name": {"fullName": "Bo Finance"},
                "orgUnitPath": "/Finance",
            },
            {
                "id": "g3",
                "primaryEmail": "cy@acme.test",
                "name": {"fullName": "Cy Gone"},
                "suspended": True,
            },
        ]
        self.google_groups = {"eng@acme.test": ["g1"]}
        self.graph_users = [
            {
                "id": "m1",
                "displayName": "Dee Ops",
                "mail": "dee@contoso.test",
                "accountEnabled": True,
                "department": "Operations",
                "userType": "Member",
            },
            {
                "id": "m2",
                "displayName": "Guest",
                "mail": "guest@else.test",
                "accountEnabled": True,
                "userType": "Guest",
            },
        ]
        self.google_hd = "acme.test"
        self.directory_forbidden = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "api.resend.com":
            self.emails.append(json.loads(request.content))
            return httpx.Response(200, json={"id": f"email_{len(self.emails)}"})
        if url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                if form["code"] != ["good-code"]:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(
                    200,
                    json={
                        "access_token": "ya29",
                        "refresh_token": "1//refresh",
                        "scope": "openid email "
                        "https://www.googleapis.com/auth/admin.directory.user.readonly "
                        "https://www.googleapis.com/auth/admin.directory.group.readonly",
                        "id_token": _id_token({"email": "admin@acme.test", "hd": self.google_hd}),
                    },
                )
            assert form["refresh_token"] == ["1//refresh"]
            return httpx.Response(200, json={"access_token": "ya29"})
        if url.host == "admin.googleapis.com":
            if self.directory_forbidden:
                return httpx.Response(403, json={"error": {"message": "Not Authorized"}})
            assert request.headers["authorization"] == "Bearer ya29"
            path = url.path.removeprefix("/admin/directory/v1")
            if path == "/users":
                # Exercise pagination: one user per page.
                index = int(url.params.get("pageToken", 0))
                body = {"users": self.google_users[index : index + 1]}
                if index + 1 < len(self.google_users):
                    body["nextPageToken"] = str(index + 1)
                return httpx.Response(200, json=body)
            if path == "/groups":
                return httpx.Response(
                    200,
                    json={"groups": [{"id": e, "email": e} for e in self.google_groups]},
                )
            group = path.split("/")[2]
            members = [{"id": m, "type": "USER"} for m in self.google_groups[group]]
            return httpx.Response(200, json={"members": members})
        if url.host == "login.microsoftonline.com":
            assert url.path == f"/{TENANT}/oauth2/v2.0/token"
            return httpx.Response(200, json={"access_token": "graph-token"})
        if url.host == "graph.microsoft.com":
            if url.path == "/v1.0/users":
                return httpx.Response(200, json={"value": self.graph_users})
            if url.path == "/v1.0/groups":
                return httpx.Response(200, json={"value": [{"id": "grp", "displayName": "Ops"}]})
            return httpx.Response(200, json={"value": [{"id": "m1"}]})
        raise AssertionError(f"Unexpected request {request.method} {url}")


@pytest.fixture
def onboarding(platform):  # noqa: F811
    client = platform[0]
    fake = FakeProviders()
    transport = httpx.MockTransport(fake)
    app = client.app
    app.state.settings = replace(
        app.state.settings,
        resend_api_key="re_test",
        email_from="Aegis <invites@aegis.test>",
        google_client_id="google-client",
        google_client_secret="google-secret",
        microsoft_client_id="ms-client",
        microsoft_client_secret="ms-secret",
        dashboard_url="https://app.aegis.test",
        public_api_url="https://api.aegis.test",
    )
    app.state.email_service = EmailService(app.state.settings, transport=transport)
    app.state.secret_cipher = SecretCipher("directory-test-key")
    app.state.directory_transport = transport
    # Organization signup is invite-only by default; these tests exercise signup directly.
    app.state.settings = replace(app.state.settings, signup_mode="open")
    return platform, fake


def token_from(email):
    match = re.search(r"/invite#([\w-]+)", email["text"])
    assert match, email["text"]
    return match.group(1)


def connect_google(c, admin):
    started = c.post("/v1/directory/google/connect", headers=admin)
    assert started.status_code == 200, started.text
    query = parse_qs(urlparse(started.json()["authorize_url"]).query)
    assert query["client_id"] == ["google-client"]
    assert query["redirect_uri"] == ["https://app.aegis.test/directory/callback/google"]
    assert query["access_type"] == ["offline"]
    return query["state"][0]


def test_manual_invitation_is_emailed_previewed_accepted_and_revocable(onboarding):
    (c, admin, _, _, _, _), fake = onboarding
    _, _, _, team_a, _, _, _ = setup_teams(onboarding[0])
    created = c.post(
        "/v1/invitations",
        headers=admin,
        json={
            "email": "New.Person@Acme.test",
            "grants": team_grants(team_a, ("agents.create", "rules.edit")),
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["emailed"] is True and created.json()["status"] == "sent"
    email = fake.emails[-1]
    assert email["to"] == ["new.person@acme.test"]
    assert email["from"] == "Aegis <invites@aegis.test>"
    assert email["subject"] == "Join Kernel acceptance on AEGIS"
    assert "Create agents (Team A), Edit rules (Team A)" in email["text"]
    assert "Accept invitation" in email["html"]
    token = token_from(email)

    preview = c.get("/v1/invitations/preview", params={"token": token})
    assert preview.status_code == 200, preview.text
    assert preview.json()["email"] == "new.person@acme.test"
    assert preview.json()["access"] == "Create agents (Team A), Edit rules (Team A)"
    assert preview.json()["admin"] is False
    assert preview.json()["account_exists"] is False

    # Resending rotates the link: the first one stops working.
    invitation_id = created.json()["id"]
    resent = c.post(f"/v1/invitations/{invitation_id}/resend", headers=admin)
    assert resent.status_code == 200, resent.text
    new_token = token_from(fake.emails[-1])
    assert new_token != token
    assert c.get("/v1/invitations/preview", params={"token": token}).status_code == 404
    pending = c.get("/v1/invitations", headers=admin).json()
    assert [i["email"] for i in pending] == ["new.person@acme.test"]

    accepted = c.post(
        "/v1/invitations/accept",
        json={"token": new_token, "email": "new.person@acme.test", "password": "A-long-passw0rd"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["user"]["role"] == "member"
    granted = next(
        m
        for m in c.get("/v1/memberships", headers=admin).json()
        if m["email"] == "new.person@acme.test"
    )
    assert {(g["permission"], g["scope"], g["unit_id"]) for g in granted["grants"]} == {
        ("agents.create", "team", team_a),
        ("rules.edit", "team", team_a),
    }
    assert c.get("/v1/invitations/preview", params={"token": new_token}).status_code == 404

    # Revoked invitations can't be accepted.
    other = c.post(
        "/v1/invitations",
        headers=admin,
        json={"email": "nope@acme.test", "grants": company_grants("rules.view")},
    ).json()
    assert c.delete(f"/v1/invitations/{other['id']}", headers=admin).json()["status"] == "revoked"
    rejected = c.post(
        "/v1/invitations/accept",
        json={"token": other["token"], "email": "nope@acme.test", "password": "A-long-passw0rd"},
    )
    assert rejected.status_code == 400


def test_failed_delivery_still_creates_a_shareable_invitation(onboarding):
    (c, admin, _, root, _, _), fake = onboarding
    app = c.app
    app.state.email_service = EmailService(
        app.state.settings,
        transport=httpx.MockTransport(
            lambda r: httpx.Response(403, json={"message": "Domain is not verified"})
        ),
    )
    created = c.post(
        "/v1/invitations",
        headers=admin,
        json={"email": "x@acme.test", "grants": company_grants("rules.view")},
    )
    assert created.status_code == 201
    assert created.json()["status"] == "delivery_failed"
    assert "Domain is not verified" in created.json()["delivery_error"]
    assert created.json()["link"].startswith("https://app.aegis.test/invite#")


def test_google_workspace_connect_map_invite_and_deprovision(onboarding):
    (c, admin, _, root, _, _), fake = onboarding
    _, _, _, team_a, _, _, _ = setup_teams(onboarding[0])
    state = connect_google(c, admin)
    done = c.post(
        "/v1/directory/google/complete", headers=admin, json={"state": state, "code": "good-code"}
    )
    assert done.status_code == 200, done.text
    connection = done.json()
    assert connection["external_tenant"] == "acme.test"
    assert connection["last_sync_summary"]["added"] == 3
    assert fake.emails == [], "auto-invite is off until IT turns it on"
    # The state is single use.
    replay = c.post(
        "/v1/directory/google/complete", headers=admin, json={"state": state, "code": "good-code"}
    )
    assert replay.status_code == 502

    people = {p["email"]: p for p in c.get("/v1/directory/users", headers=admin).json()}
    assert people["ana@acme.test"]["groups"] == ["eng@acme.test"]
    assert people["ana@acme.test"]["org_unit_path"] == "/Engineering/Platform"
    assert people["cy@acme.test"]["status"] == "suspended"
    assert {p["state"] for p in people.values()} == {"not_invited"}

    updated = c.patch(
        f"/v1/directory/connections/{connection['id']}",
        headers=admin,
        json={
            "auto_invite": True,
            "deprovision": True,
            "default_access_none": True,
            "rules": [
                {
                    "field": "group",
                    "value": "ENG@acme.test",
                    "access": {"grants": team_grants(team_a, ("agents.create",))},
                },
                {
                    "field": "org_unit",
                    "value": "/Finance",
                    "access": {"grants": company_grants("activity.view")},
                },
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    # Unknown permissions and impossible scopes are rejected.
    bad_rule = c.patch(
        f"/v1/directory/connections/{connection['id']}",
        headers=admin,
        json={
            "rules": [
                {
                    "field": "group",
                    "value": "x",
                    "access": {"grants": team_grants(team_a, ("people.manage",))},
                }
            ]
        },
    )
    assert bad_rule.status_code == 422

    synced = c.post(f"/v1/directory/connections/{connection['id']}/sync", headers=admin)
    assert synced.status_code == 200 and synced.json()["ok"], synced.text
    assert synced.json()["summary"]["invited"] == 2
    assert synced.json()["summary"]["emailed"] == 2
    sent = {e["to"][0]: e for e in fake.emails}
    assert set(sent) == {"ana@acme.test", "bo@acme.test"}
    assert "Create agents (Team A)" in sent["ana@acme.test"]["text"]
    assert "View activity (company-wide)" in sent["bo@acme.test"]["text"]
    assert "Hi Ana Eng," in sent["ana@acme.test"]["text"]
    # Syncing again doesn't spam people who already have a pending invitation.
    again = c.post(f"/v1/directory/connections/{connection['id']}/sync", headers=admin).json()
    assert again["summary"].get("invited", 0) == 0 and len(fake.emails) == 2

    accepted = c.post(
        "/v1/invitations/accept",
        json={
            "token": token_from(sent["ana@acme.test"]),
            "email": "ana@acme.test",
            "password": "A-long-passw0rd",
        },
    )
    assert accepted.status_code == 200, accepted.text
    member = next(
        m for m in c.get("/v1/memberships", headers=admin).json() if m["email"] == "ana@acme.test"
    )
    assert [(g["permission"], g["unit_id"]) for g in member["grants"]] == [
        ("agents.create", team_a)
    ]

    # Ana is suspended in Google and Bo leaves: Ana's membership is suspended, Bo's link revoked.
    fake.google_users[0]["suspended"] = True
    fake.google_users.pop(1)
    synced = c.post(f"/v1/directory/connections/{connection['id']}/sync", headers=admin).json()
    assert synced["summary"]["deactivated"] == 1
    assert synced["summary"]["removed"] == 1
    assert synced["summary"]["invitations_revoked"] == 1
    member = next(
        m for m in c.get("/v1/memberships", headers=admin).json() if m["email"] == "ana@acme.test"
    )
    assert member["active"] is False
    assert c.get("/v1/invitations", headers=admin).json() == []


def test_google_errors_are_reported_and_state_is_bound_to_the_admin(onboarding):
    (c, admin, developer, root, person, _), fake = onboarding
    state = connect_google(c, admin)
    # Another member of the org can't finish the admin's flow (and isn't an admin anyway).
    assert (
        c.post(
            "/v1/directory/google/complete",
            headers=developer,
            json={"state": state, "code": "good-code"},
        ).status_code
        == 403
    )
    fake.google_hd = None
    personal = c.post(
        "/v1/directory/google/complete", headers=admin, json={"state": state, "code": "good-code"}
    )
    assert personal.status_code == 502 and "personal Gmail" in personal.json()["detail"]

    fake.google_hd = "acme.test"
    state = connect_google(c, admin)
    connection = c.post(
        "/v1/directory/google/complete", headers=admin, json={"state": state, "code": "good-code"}
    ).json()
    fake.directory_forbidden = True
    failed = c.post(f"/v1/directory/connections/{connection['id']}/sync", headers=admin).json()
    assert failed["ok"] is False and "administrator" in failed["error"]
    listed = c.get("/v1/directory/connections", headers=admin).json()
    assert listed[0]["status"] == "error" and listed[0]["last_error"]

    assert c.delete(f"/v1/directory/connections/{connection['id']}", headers=admin).json()["ok"]
    assert c.get("/v1/directory/connections", headers=admin).json() == []
    assert c.get("/v1/directory/users", headers=admin).json() == []


def test_microsoft_365_admin_consent_and_sync(onboarding):
    (c, admin, _, root, _, _), fake = onboarding
    started = c.post("/v1/directory/microsoft/connect", headers=admin).json()
    url = urlparse(started["authorize_url"])
    assert url.path == "/organizations/v2.0/adminconsent"
    state = parse_qs(url.query)["state"][0]
    done = c.post(
        "/v1/directory/microsoft/complete",
        headers=admin,
        json={"state": state, "tenant": TENANT, "admin_consent": "True"},
    )
    assert done.status_code == 200, done.text
    assert done.json()["display_name"] == "contoso.test"
    people = c.get("/v1/directory/users", headers=admin).json()
    assert [(p["email"], p["groups"], p["department"]) for p in people] == [
        ("dee@contoso.test", ["Ops"], "Operations")
    ], "guests are excluded"

    selected = c.post(
        "/v1/directory/users/invite",
        headers=admin,
        json={"ids": [people[0]["id"]], "grants": company_grants("subscriptions.manage")},
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["summary"] == {"invited": 1, "emailed": 1}
    assert fake.emails[-1]["to"] == ["dee@contoso.test"]
    assert "Manage subscriptions (company-wide)" in fake.emails[-1]["text"]

    declined = c.post(
        "/v1/directory/microsoft/complete",
        headers=admin,
        json={"state": state, "error": "access_denied", "error_description": "Admin declined"},
    )
    assert declined.status_code == 400 and declined.json()["detail"] == "Admin declined"


def test_scim_provisioning_from_okta_and_entra(onboarding):
    (c, admin, _, root, _, _), fake = onboarding
    _, _, _, team_a, _, _, _ = setup_teams(onboarding[0])
    created = c.post("/v1/directory/scim", headers=admin, json={"display_name": "Okta"})
    assert created.status_code == 201, created.text
    assert created.json()["scim_base_url"] == "https://api.aegis.test/scim/v2"
    connection_id = created.json()["connection"]["id"]
    scim = {"authorization": f"Bearer {created.json()['token']}"}
    c.patch(
        f"/v1/directory/connections/{connection_id}",
        headers=admin,
        json={
            "auto_invite": True,
            "deprovision": True,
            "default_access_none": True,
            "rules": [
                {
                    "field": "group",
                    "value": "Engineering",
                    "access": {"grants": team_grants(team_a, ("agents.create",))},
                }
            ],
        },
    )
    assert c.get("/scim/v2/Users", headers={"authorization": "Bearer nope"}).status_code == 401
    assert c.get("/scim/v2/ServiceProviderConfig").json()["patch"]["supported"] is True

    user = {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
        "userName": "eve@acme.test",
        "externalId": "00u1",
        "name": {"givenName": "Eve", "familyName": "Lin"},
        "emails": [{"value": "eve@acme.test", "primary": True, "type": "work"}],
        "active": True,
    }
    made = c.post("/scim/v2/Users", headers=scim, json=user)
    assert made.status_code == 201, made.text
    assert made.headers["content-type"].startswith("application/scim+json")
    eve = made.json()["id"]
    assert c.post("/scim/v2/Users", headers=scim, json=user).status_code == 409
    found = c.get("/scim/v2/Users", headers=scim, params={"filter": 'userName eq "EVE@acme.test"'})
    assert found.json()["totalResults"] == 1 and found.json()["Resources"][0]["id"] == eve
    assert fake.emails == [], "unmapped people aren't invited"

    group = c.post(
        "/scim/v2/Groups",
        headers=scim,
        json={"displayName": "Engineering", "members": [{"value": eve}]},
    )
    assert group.status_code == 201, group.text
    assert [e["to"] for e in fake.emails] == [["eve@acme.test"]]
    assert "Create agents (Team A)" in fake.emails[0]["text"]

    accepted = c.post(
        "/v1/invitations/accept",
        json={
            "token": token_from(fake.emails[0]),
            "email": "eve@acme.test",
            "password": "A-long-passw0rd",
        },
    )
    assert accepted.status_code == 200, accepted.text

    # Entra deactivates with a string-valued replace on "active".
    patched = c.patch(
        f"/scim/v2/Users/{eve}",
        headers=scim,
        json={
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": [{"op": "Replace", "path": "active", "value": "False"}],
        },
    )
    assert patched.status_code == 200 and patched.json()["active"] is False
    member = next(
        m for m in c.get("/v1/memberships", headers=admin).json() if m["email"] == "eve@acme.test"
    )
    assert member["active"] is False

    # Okta-style group membership removal and user deletion.
    removed = c.patch(
        f"/scim/v2/Groups/{group.json()['id']}",
        headers=scim,
        json={"Operations": [{"op": "remove", "path": f'members[value eq "{eve}"]'}]},
    )
    assert removed.status_code == 200 and removed.json()["members"] == []
    assert c.delete(f"/scim/v2/Users/{eve}", headers=scim).status_code == 204
    assert c.get(f"/scim/v2/Users/{eve}", headers=scim).status_code == 404

    rotated = c.post(f"/v1/directory/connections/{connection_id}/rotate-token", headers=admin)
    assert c.get("/scim/v2/Users", headers=scim).status_code == 401
    fresh = {"authorization": f"Bearer {rotated.json()['token']}"}
    assert c.get("/scim/v2/Users", headers=fresh).status_code == 200


def test_csv_import_invites_admins_and_mapped_people(onboarding):
    (c, admin, _, root, _, _), fake = onboarding
    content = (
        "Email,Name,Department,Admin\n"
        "fay@acme.test,Fay,IT,yes\n"
        "gus@acme.test,Gus,Sales,\n"
        "bad-row,,,\n"
        "hal@acme.test,Hal,,maybe\n"
    )
    imported = c.post("/v1/directory/csv/import", headers=admin, json={"csv": content})
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert [e["row"] for e in body["errors"]] == [4, 5]
    assert body["summary"]["invited"] == 2 and body["summary"]["emailed"] == 2
    sent = {e["to"][0]: e["text"] for e in fake.emails}
    assert "Your access: Admin." in sent["fay@acme.test"]
    assert "View rules (company-wide)" in sent["gus@acme.test"], "others get the default access"
    invitations = {i["email"]: i for i in c.get("/v1/invitations", headers=admin).json()}
    assert invitations["fay@acme.test"]["source"] == "csv"
    assert invitations["fay@acme.test"]["admin"] is True
    # Importing without inviting just records the people.
    c.post(
        "/v1/directory/csv/import",
        headers=admin,
        json={"csv": "email\njo@acme.test\n", "invite": False},
    )
    people = {p["email"]: p["state"] for p in c.get("/v1/directory/users", headers=admin).json()}
    assert people["jo@acme.test"] == "not_invited"


def test_signup_verification_code_can_be_resent_after_a_cooldown(onboarding, monkeypatch):
    (c, _, _, _, _, _), fake = onboarding
    email = "founder@newco.test"
    start = c.post(
        "/v1/auth/signup/start",
        json={"email": email, "password": "Newco-pass-1", "organization_name": "NewCo"},
    )
    assert start.status_code == 201, start.text
    first = re.search(r"\b(\d{6})\b", fake.emails[-1]["text"]).group(1)
    assert fake.emails[-1]["subject"].startswith("Your AEGIS verification code")

    too_soon = c.post("/v1/auth/signup/resend", json={"email": email})
    assert too_soon.status_code == 429 and int(too_soon.headers["retry-after"]) > 0

    monkeypatch.setattr("aegis.api.routes.RESEND_COOLDOWN_SECONDS", 0)
    resent = c.post("/v1/auth/signup/resend", json={"email": email})
    assert resent.status_code == 200, resent.text
    second = re.search(r"\b(\d{6})\b", fake.emails[-1]["text"]).group(1)
    assert len(fake.emails) == 2
    # Unknown addresses get the same answer and no email.
    assert c.post("/v1/auth/signup/resend", json={"email": "who@else.test"}).status_code == 200
    assert len(fake.emails) == 2
    if first != second:
        stale = c.post("/v1/auth/signup/verify", json={"email": email, "code": first})
        assert stale.status_code == 400, "the old code stops working"
    verified = c.post("/v1/auth/signup/verify", json={"email": email, "code": second})
    assert verified.status_code == 200, verified.text
    # Verified accounts can't request codes, but the response doesn't say so.
    assert c.post("/v1/auth/signup/resend", json={"email": email}).status_code == 200
    assert len(fake.emails) == 2


def test_signup_and_new_invitee_passwords_follow_the_policy(onboarding):
    (c, admin, _, root, _, _), fake = onboarding
    weak = c.post(
        "/v1/auth/signup/start",
        json={"email": "boss@newco.test", "password": "password1", "organization_name": "NewCo"},
    )
    assert weak.status_code == 422 and "uppercase" in weak.json()["detail"]
    blank_org = c.post(
        "/v1/auth/signup/start",
        json={"email": "boss@newco.test", "password": "Str0ng-pass", "organization_name": "   "},
    )
    assert blank_org.status_code == 422
    assert fake.emails == [], "no code is sent for an invalid signup"

    invite = c.post(
        "/v1/invitations",
        headers=admin,
        json={"email": "joiner@acme.test", "grants": company_grants("rules.view")},
    ).json()
    body = {"token": invite["token"], "email": "joiner@acme.test"}
    rejected = c.post("/v1/invitations/accept", json={**body, "password": "password12"})
    assert rejected.status_code == 422
    accepted = c.post("/v1/invitations/accept", json={**body, "password": "Join3r-pass"})
    assert accepted.status_code == 200, accepted.text


def test_onboarding_needs_no_provider_key_and_customer_key_routes_are_gone(onboarding):
    (c, admin, _, _, _, _), _ = onboarding
    for path in ("/v1/settings/classifier-credentials", "/v1/settings/classifier-default"):
        assert c.post(
            path, headers=admin, json={"provider": "openai", "api_key": "x" * 20}
        ).status_code in (404, 405)
    assert c.get("/v1/settings/classifier-credentials", headers=admin).status_code in (404, 405)

    skipped = c.post("/v1/onboarding/complete", headers=admin, json={})
    assert skipped.status_code == 201, skipped.text
    assert skipped.json()["user"]["onboarding_complete"] is True
    assert skipped.json()["agent"] is None and skipped.json()["key"] is None

    with_agent = c.post(
        "/v1/onboarding/complete", headers=admin, json={"agent_name": "first-agent"}
    )
    assert with_agent.status_code == 201, with_agent.text
    assert with_agent.json()["agent"]["name"] == "first-agent"
    assert with_agent.json()["key"]["api_key"].startswith("aegk_")
    # Customers aren't offered models from their own keys; the platform decides.
    assert c.get("/v1/chat/model-options", headers=admin).json() == []
