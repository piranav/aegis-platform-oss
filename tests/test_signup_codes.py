"""Invite-only organization signup with platform-issued codes.

Set KERNEL_TEST_DATABASE_URL to an isolated, migrated PostgreSQL database.
"""

import re
from dataclasses import replace
from uuid import uuid4

import pytest

from aegis.api.signup_codes import generate_code, normalize
from tests.test_directory_onboarding import onboarding  # noqa: F401
from tests.test_kernel_integration import URL, platform  # noqa: F401

pytestmark = pytest.mark.skipif(
    not URL, reason="Set KERNEL_TEST_DATABASE_URL to run governance acceptance tests"
)


def test_codes_are_readable_and_forgiving_to_type():
    code = generate_code()
    assert re.fullmatch(r"AEG-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}", code)
    assert normalize(code) == normalize(code.lower().replace("-", " "))


@pytest.fixture
def invite_only(onboarding):  # noqa: F811
    (c, admin, *_), fake = onboarding
    me = c.get("/v1/auth/me", headers=admin).json()["email"]
    c.app.state.settings = replace(
        c.app.state.settings, signup_mode="invite", platform_admin_emails=(me,)
    )
    return c, admin, fake


TAG = uuid4().hex[:8]  # the test database is shared across tests


def signup(c, email, code=None, org="NewCo"):
    body = {"email": email, "password": "Str0ng-pass!", "organization_name": org}
    if code is not None:
        body["invite_code"] = code
    return c.post("/v1/auth/signup/start", json=body)


def test_signup_requires_a_valid_code(invite_only):
    c, admin, fake = invite_only
    assert c.get("/v1/auth/signup/config").json() == {"signup_mode": "invite"}
    assert signup(c, f"a-{TAG}@newco.test").status_code == 403
    assert signup(c, f"a-{TAG}@newco.test", "AEG-XXXX-XXXX-XXXX").status_code == 403
    assert fake.emails == [], "no verification email without a valid code"

    issued = c.post(
        "/v1/platform/signup-codes",
        headers=admin,
        json={"email": f"Founder-{TAG}@NewCo.test", "label": "Forum"},
    )
    assert issued.status_code == 201, issued.text
    code = issued.json()["code"]
    assert issued.json()["emailed"] is True
    invite = fake.emails[-1]
    assert invite["to"] == [f"founder-{TAG}@newco.test".lower()] and code in invite["text"]
    assert f"/signup?code={code}" in invite["text"]

    # Locked to the invited email.
    assert signup(c, f"someone-{TAG}@else.test", code).status_code == 403
    started = signup(c, f"founder-{TAG}@newco.test", code.lower().replace("-", ""))
    assert started.status_code == 201, started.text
    # Restarting the same signup doesn't use the code up.
    assert signup(c, f"founder-{TAG}@newco.test", code).status_code == 201

    listed = c.get("/v1/platform/signup-codes", headers=admin).json()
    assert listed[0]["uses"] == 1 and listed[0]["status"] == "used"
    assert listed[0]["redeemed_by"] == [f"founder-{TAG}@newco.test"]
    assert code not in str(listed), "only a hint of the code is ever shown again"


def test_shared_codes_limits_expiry_and_revocation(invite_only):
    c, admin, _ = invite_only
    shared = c.post(
        "/v1/platform/signup-codes", headers=admin, json={"max_uses": 2, "send_email": False}
    ).json()
    assert signup(c, f"one-{TAG}@a.test", shared["code"], "Alpha Co").status_code == 201
    assert signup(c, f"two-{TAG}@b.test", shared["code"], "Beta Co").status_code == 201
    assert signup(c, f"three-{TAG}@c.test", shared["code"], "Gamma Co").status_code == 403

    revoked = c.post("/v1/platform/signup-codes", headers=admin, json={"send_email": False})
    revoked = revoked.json()
    assert (
        c.delete(f"/v1/platform/signup-codes/{revoked['id']}", headers=admin).json()["status"]
        == "revoked"
    )
    assert signup(c, f"four-{TAG}@d.test", revoked["code"], "Delta Co").status_code == 403


def test_only_platform_admins_issue_codes_and_open_mode_skips_them(invite_only):
    c, admin, _ = invite_only
    c.app.state.settings = replace(c.app.state.settings, platform_admin_emails=("x@y.test",))
    assert c.post("/v1/platform/signup-codes", headers=admin, json={}).status_code == 403
    assert c.get("/v1/platform/me", headers=admin).json()["is_platform_admin"] is False
    c.app.state.settings = replace(c.app.state.settings, signup_mode="open")
    assert signup(c, f"free-{TAG}@open.test").status_code == 201
