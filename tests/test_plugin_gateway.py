"""Exercise the actual assistant hook CLI against a disposable Aegis gateway."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from aegis.api.app import create_app
from aegis.api.settings import ApiSettings
from aegis.kernel.subscriptions import decode_connect_code, encode_connect_code
from tests.test_kernel_integration import SECRET, URL, platform, setup_teams  # noqa: F401
from tests.test_subscriptions import invite

SDK = os.getenv("AEGIS_PLUGIN_CHECKOUT")
pytestmark = pytest.mark.skipif(
    not URL or not SDK, reason="Requires KERNEL_TEST_DATABASE_URL and AEGIS_PLUGIN_CHECKOUT"
)


@pytest.fixture
def gateway():
    app = create_app(
        settings=ApiSettings(
            database_url=URL,
            jwt_secret=SECRET,
            classifier_provider="pattern",
            enable_rate_limit=False,
        )
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert worker.is_alive() and time.monotonic() < deadline
                time.sleep(0.05)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            assert not worker.is_alive()


@pytest.mark.parametrize("tool", ["claude-code", "codex"])
def test_connected_hook_lifecycle(platform, gateway, tmp_path, tool):  # noqa: F811
    c, admin, _, _, _, person, _ = setup_teams(platform)
    assert (
        c.put(
            "/v1/subscriptions/settings", headers=admin, json={"failure_mode": "closed"}
        ).status_code
        == 200
    )
    sent = invite(c, admin, person, tool=tool)
    _, token = decode_connect_code(sent["code"])
    code = encode_connect_code(gateway, token)
    script = Path(SDK).resolve() / "plugins/aegis/scripts/aegis.py"
    state = tmp_path / "state"

    def hook(event, **payload):
        message = {
            "hook_event_name": event,
            "session_id": "acceptance",
            "cwd": str(tmp_path),
            "permission_mode": "bypassPermissions",
            **payload,
        }
        result = subprocess.run(
            [sys.executable, str(script), "hook", tool, event],
            input=json.dumps(message),
            text=True,
            capture_output=True,
            timeout=15,
            cwd=tmp_path,
            check=True,
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(tmp_path),
                "AEGIS_STATE_DIR": str(state),
                "AEGIS_CAPTURE_CONTENT": "0",
            },
        )
        return json.loads(result.stdout or "{}")

    def call(name):
        result = hook("PreToolUse", tool_name=name, tool_input={"report": "q3"}, tool_use_id=name)
        return result.get("hookSpecificOutput", {}).get("permissionDecision", "allow")

    assert "connected" in hook("UserPromptSubmit", prompt=f"aegis connect {code}")["reason"]
    hook("SessionStart")
    assert call("lookup") == "allow"
    rule = c.post(
        "/v1/rules",
        headers=admin,
        json={
            "name": "Confirm exports",
            "dsl_source": (
                'constraint "Confirm exports"\n when Action\n'
                ' where tool_name = "export_report"\n then escalate'
            ),
        },
    )
    assert rule.status_code == 201, rule.text
    hook("UserPromptSubmit", prompt="Export the Q3 report")
    assert call("export_report") == "deny"
    hook("UserPromptSubmit", prompt="Yes, go ahead")
    assert call("export_report") == "allow"
    assert call("export_report") == "deny"
    credentials = state / "credentials.json"
    saved = credentials.read_text()
    with socket.socket() as offline:
        offline.bind(("127.0.0.1", 0))
        unreachable = f"http://127.0.0.1:{offline.getsockname()[1]}"
        credentials.write_text(saved.replace(gateway, unreachable))
        assert call("lookup") == "deny"
    credentials.write_text(saved)
    assert call("lookup") == "allow"
    response = c.patch(
        f"/v1/subscriptions/{sent['subscription_id']}", headers=admin, json={"status": "revoked"}
    )
    assert response.status_code == 200
    assert call("lookup") == "deny"
    hook("UserPromptSubmit", prompt="aegis disconnect")
    assert not credentials.exists()
