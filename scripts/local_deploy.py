"""Persistent, loopback-only local deployment with separate database roles."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local" / "deploy"
PYTHON = ROOT / ".venv" / "bin" / "python"
COMPOSE = [
    "docker",
    "compose",
    "--project-name",
    "aegis-onecmd",
    "--env-file",
    str(STATE / "compose.env"),
    "-f",
    str(ROOT / "compose.local.yml"),
]


def run(command, *, env=None, cwd=ROOT):
    subprocess.run([str(arg) for arg in command], cwd=cwd, env=env, check=True)


def write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(value)
    path.chmod(0o600)


def settings():
    path = STATE / "settings.json"
    if not path.exists():
        write_private(
            path,
            json.dumps(
                {
                    "db_password": secrets.token_hex(24),
                    "runtime_password": secrets.token_hex(24),
                    "fuseki_password": secrets.token_hex(24),
                    "jwt_secret": secrets.token_hex(32),
                    "encryption_key": secrets.token_hex(32),
                    "owner_password": secrets.token_urlsafe(20),
                },
                indent=2,
            )
            + "\n",
        )
    config = json.loads(path.read_text())
    ports = {
        "PG": 55532,
        "FUSEKI": 53030,
        "VALKEY": 56379,
        "NATS": 54222,
        "NATS_HTTP": 58222,
        "MAILPIT_SMTP": 51025,
        "MAILPIT_UI": 58025,
    }
    compose_env = {f"AEGIS_LOCAL_{name}_PORT": str(port) for name, port in ports.items()}
    compose_env.update(
        AEGIS_LOCAL_DB_PASSWORD=config["db_password"],
        AEGIS_LOCAL_FUSEKI_PASSWORD=config["fuseki_password"],
    )
    write_private(STATE / "compose.env", "".join(f"{k}={v}\n" for k, v in compose_env.items()))
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": f"postgresql+asyncpg://aegis_app:{config['runtime_password']}@127.0.0.1:55532/aegis",
            "AEGIS_LOCAL_ADMIN_URL": f"postgresql+asyncpg://aegis:{config['db_password']}@127.0.0.1:55532/aegis",
            "AEGIS_LOCAL_RUNTIME_PASSWORD": config["runtime_password"],
            "AEGIS_LOCAL_OWNER_PASSWORD": config["owner_password"],
            "FUSEKI_URL": "http://127.0.0.1:53030",
            "FUSEKI_ADMIN_USERNAME": "admin",
            "FUSEKI_ADMIN_PASSWORD": config["fuseki_password"],
            "VALKEY_URL": "redis://127.0.0.1:56379/0",
            "NATS_URL": "nats://127.0.0.1:54222",
            "AEGIS_NATS_AUDIT_STREAM": "AEGIS_AUDIT",
            "AEGIS_JWT_SECRET": config["jwt_secret"],
            "AEGIS_SECRET_ENCRYPTION_KEY": config["encryption_key"],
            "AEGIS_ALLOW_CONSOLE_EMAIL": "true",
            "AEGIS_LOCAL_HTTP": "true",
            "AEGIS_API_URL": "http://127.0.0.1:8080",
            "NEXT_PUBLIC_AEGIS_API_URL": "http://127.0.0.1:8080",
            "AEGIS_CORS_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
        }
    )
    # The local profile never accidentally selects a paid classifier from the parent shell.
    for name in ("AEGIS_CLASSIFIER_MODEL", "AEGIS_OUTPUT_CLASSIFIER_MODEL"):
        env.pop(name, None)
    for name in tuple(env):
        if name.startswith("AEGIS_SMTP_") or name == "OTEL_EXPORTER_OTLP_ENDPOINT":
            env.pop(name, None)
    # Email goes to the local Mailpit inbox (http://localhost:58025) unless a Resend key is
    # configured in .local/deploy/email.env, in which case invitations are really delivered.
    env.update(
        {
            "AEGIS_SMTP_HOST": "127.0.0.1",
            "AEGIS_SMTP_PORT": str(ports["MAILPIT_SMTP"]),
            "AEGIS_SMTP_USE_TLS": "false",
            "AEGIS_EMAIL_FROM": "Aegis Local <invites@aegis.local>",
            "AEGIS_DASHBOARD_URL": "http://localhost:3000",
            "AEGIS_PUBLIC_API_URL": "http://127.0.0.1:8080",
            "AEGIS_DIRECTORY_SYNC_INTERVAL_SECONDS": "900",
            "AEGIS_LOCAL_SEED_OWNER": "0" if config.get("seed_owner") is False else "1",
        }
    )
    for name in (
        "RESEND_API_KEY",
        "AEGIS_EMAIL_PROVIDER",
        "AEGIS_EMAIL_REPLY_TO",
    ) + DIRECTORY_KEYS:
        env.pop(name, None)
    # Only ai.env may opt this stack into paid model calls.
    for name in (
        *AI_SETTINGS,
        "GEMINI_API_KEY",
        "AEGIS_CLASSIFIER_MODEL",
        "AEGIS_CLASSIFIER_FALLBACK_MODEL",
        "AEGIS_OUTPUT_SEMANTIC_CLASSIFIER",
    ):
        env.pop(name, None)
    for name in ("AEGIS_SIGNUP_MODE", "AEGIS_PLATFORM_ADMIN_EMAILS"):
        env.pop(name, None)
    for file in ("email.env", "directory.env", "platform.env"):
        env.update(private_env(STATE / file))
    env.update(private_env(STATE / "ai.env", AI_SETTINGS))
    if not env.get("AEGIS_CLASSIFIER_PROVIDER"):
        if env.get("TYPESAFE_API_KEY"):
            env["AEGIS_CLASSIFIER_PROVIDER"] = "jev"
        elif any(env.get(key) for key in MODEL_KEYS.values()):
            env["AEGIS_CLASSIFIER_PROVIDER"] = "auto"
        else:
            env["AEGIS_CLASSIFIER_PROVIDER"] = "pattern"
    return env


MODEL_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GOOGLE_API_KEY",
}
AI_SETTINGS = {
    *MODEL_KEYS.values(),
    "TYPESAFE_API_KEY",
    "AEGIS_CLASSIFIER_PROVIDER",
    "AEGIS_CLASSIFIER_FALLBACK",
    "AEGIS_TYPESAFE_MODEL",
}


def without_ai_settings(env):
    return {name: value for name, value in env.items() if name not in AI_SETTINGS}


def classifier_summary(env):
    """Validate before starting services. Never print user-supplied values."""
    provider = env["AEGIS_CLASSIFIER_PROVIDER"]
    if provider == "auto":
        provider = next((p for p, key in MODEL_KEYS.items() if env.get(key)), None)
        if not provider:
            raise RuntimeError(
                "auto needs an Anthropic, OpenAI or Google key in .local/deploy/ai.env"
            )
    if provider == "pattern":
        return "pattern (local rules)"
    key = {"jev": "TYPESAFE_API_KEY", **MODEL_KEYS}.get(provider)
    if not key:
        raise RuntimeError("Invalid AEGIS_CLASSIFIER_PROVIDER in .local/deploy/ai.env")
    if not env.get(key):
        raise RuntimeError(f"{provider} needs {key} in .local/deploy/ai.env")
    if provider == "jev":
        fallback = env.get("AEGIS_CLASSIFIER_FALLBACK", "openai")
        if fallback not in {"openai", "none"}:
            raise RuntimeError(
                "Use openai or none for AEGIS_CLASSIFIER_FALLBACK in .local/deploy/ai.env"
            )
        if fallback == "openai" and env.get("OPENAI_API_KEY"):
            return "jev (OpenAI fallback)"
        return "jev (no fallback)"
    return provider


DIRECTORY_KEYS = (
    "AEGIS_GOOGLE_CLIENT_ID",
    "AEGIS_GOOGLE_CLIENT_SECRET",
    "AEGIS_MICROSOFT_CLIENT_ID",
    "AEGIS_MICROSOFT_CLIENT_SECRET",
)
PRIVATE_ENV_KEYS = {
    "RESEND_API_KEY",
    "AEGIS_EMAIL_FROM",
    "AEGIS_EMAIL_REPLY_TO",
    "AEGIS_EMAIL_PROVIDER",
    *DIRECTORY_KEYS,
    "AEGIS_SIGNUP_MODE",
    "AEGIS_PLATFORM_ADMIN_EMAILS",
}


def private_env(path, allowed=PRIVATE_ENV_KEYS):
    """Read KEY=VALUE lines from an optional, user-private file of provider credentials."""

    if not path.exists():
        return {}
    if path.stat().st_mode & 0o077:
        path.chmod(0o600)
    values = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#") and key in allowed and value.strip():
            values[key] = value.strip().strip('"').strip("'")
    return values


def fingerprint(pid):
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, check=False
    )
    return result.stdout.strip()


def live(name):
    path = STATE / f"{name}.json"
    if not path.exists():
        return None
    info = json.loads(path.read_text())
    if fingerprint(info["pid"]) == info["started"] and info["started"]:
        return info["pid"]
    path.unlink()
    return None


def wait_http(url, *, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=3) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            pass
        time.sleep(1)
    raise RuntimeError(f"Service did not become ready: {url}. See {STATE}/*.log")


def start(name, command, env, cwd=ROOT):
    if live(name):
        print(f"{name}: already running", flush=True)
        return
    port = 8080 if name == "api" else 3000
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            raise RuntimeError(
                f"Port {port} is occupied by another process; it was not stopped."
            ) from exc
    with (STATE / f"{name}.log").open("a") as log:
        process = subprocess.Popen(
            [str(arg) for arg in command],
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    write_private(
        STATE / f"{name}.json",
        json.dumps({"pid": process.pid, "started": fingerprint(process.pid)}),
    )


def stop_apps():
    for name in ("dashboard", "api"):
        pid = live(name)
        if pid:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(50):
                if not fingerprint(pid):
                    break
                time.sleep(0.1)
        (STATE / f"{name}.json").unlink(missing_ok=True)


def prerequisites():
    for executable in ("docker", "npm"):
        if not shutil.which(executable):
            raise RuntimeError(f"Install {executable} before running ./aegis-local")
    result = subprocess.run(
        ["docker", "info"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("Docker is unavailable. Start Docker Desktop and rerun ./aegis-local.")
    if not PYTHON.exists():
        run([sys.executable, "-m", "venv", ROOT / ".venv"])
    check = subprocess.run(
        [str(PYTHON), "-c", "import aegis, asyncpg, uvicorn, pytest, ruff"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if check.returncode:
        run([PYTHON, "-m", "pip", "install", "-e", ".[dev,openai-agents,claude-agent]"])
    if not (ROOT / "dashboard/node_modules/.package-lock.json").exists():
        run(["npm", "ci"], cwd=ROOT / "dashboard")


def up(env):
    classifier = classifier_summary(env)
    api_env = env
    env = without_ai_settings(env)
    prerequisites()
    print("Starting PostgreSQL, Fuseki, Valkey, and NATS…", flush=True)
    run(COMPOSE + ["up", "-d", "--wait", "--wait-timeout", "180"], env=env)
    wait_http("http://127.0.0.1:53030/$/ping", timeout=180)
    run([PYTHON, "-m", "scripts.local_database", "prepare"], env=env)
    backup = STATE / "backups" / (time.strftime("%Y%m%d-%H%M%S") + ".dump")
    backup.parent.mkdir(exist_ok=True)
    with backup.open("wb") as stream:
        backup.chmod(0o600)
        subprocess.run(
            COMPOSE
            + [
                "exec",
                "-T",
                "postgres",
                "pg_dump",
                "-U",
                "aegis",
                "-d",
                "aegis",
                "--format=custom",
            ],
            cwd=ROOT,
            env=env,
            stdout=stream,
            check=True,
        )
    migration_env = env | {"DATABASE_URL": env["AEGIS_LOCAL_ADMIN_URL"]}
    run([PYTHON, "-m", "alembic", "upgrade", "head"], env=migration_env)
    run([PYTHON, "-m", "scripts.local_database", "grant-and-seed"], env=env)
    # Stop only launcher-owned apps before replacing the dashboard build.
    stop_apps()
    run(["npm", "run", "build"], env=env, cwd=ROOT / "dashboard")
    start(
        "api",
        [PYTHON, "-m", "uvicorn", "aegis.api.app:app", "--host", "127.0.0.1", "--port", "8080"],
        api_env,
    )
    wait_http("http://127.0.0.1:8080/healthz")
    start(
        "dashboard",
        [
            ROOT / "dashboard/node_modules/.bin/next",
            "start",
            "--hostname",
            "127.0.0.1",
            "--port",
            "3000",
        ],
        env,
        ROOT / "dashboard",
    )
    wait_http("http://localhost:3000/login")
    print(
        "\nAegis is running: http://localhost:3000\nAPI: http://127.0.0.1:8080/docs\n"
        + (
            f"Local owner login: {STATE / 'access.json'}\n"
            if env["AEGIS_LOCAL_SEED_OWNER"] == "1"
            else "Create the first owner at http://localhost:3000/signup\n"
        )
        + f"Action classifier: {classifier} (configure in .local/deploy/ai.env)\n"
        + "Email inbox (Mailpit): http://localhost:58025"
        + (" (Resend delivery is on)" if env.get("RESEND_API_KEY") else "")
        + f"\nLogs: {STATE}\n"
        "Verify: ./aegis-local verify   Stop: ./aegis-local down",
        flush=True,
    )


def verify(env):
    env = without_ai_settings(env)
    wait_http("http://127.0.0.1:8080/healthz", timeout=5)
    wait_http("http://localhost:3000/login", timeout=5)
    if env["AEGIS_LOCAL_SEED_OWNER"] == "1":
        run([PYTHON, "-m", "scripts.local_verify"], env=env)
    else:
        print("Skipping live owner checks: the local owner account is disabled (--no-seed).")
    # Acceptance tests get a fresh disposable database, never the running dashboard's data.
    import uuid

    database = "aegis_verify_" + uuid.uuid4().hex
    test_env = env | {"AEGIS_LOCAL_TEST_DATABASE": database}
    run([PYTHON, "-m", "scripts.local_database", "create-test"], env=test_env)
    try:
        test_admin = env["AEGIS_LOCAL_ADMIN_URL"].rsplit("/", 1)[0] + "/" + database
        test_runtime = env["DATABASE_URL"].rsplit("/", 1)[0] + "/" + database
        run(
            [PYTHON, "-m", "alembic", "upgrade", "head"],
            env=test_env | {"DATABASE_URL": test_admin},
        )
        run([PYTHON, "-m", "scripts.local_database", "grant-test"], env=test_env)
        run(
            [PYTHON, "-m", "pytest", "tests/", "-q"],
            env=test_env
            | {
                "DATABASE_URL": test_admin,
                "KERNEL_TEST_DATABASE_URL": test_runtime,
                "TEST_DATABASE_URL": test_runtime,
            },
        )
        run(
            [
                PYTHON,
                "-m",
                "ruff",
                "check",
                "aegis",
                "tests",
                "scripts/local_deploy.py",
                "scripts/local_database.py",
                "scripts/local_verify.py",
            ],
            env=env,
        )
        run(["npm", "run", "lint"], env=env, cwd=ROOT / "dashboard")
    finally:
        run([PYTHON, "-m", "scripts.local_database", "drop-test"], env=test_env)
    print("Local verification passed. API and dashboard remain running.", flush=True)


def dispatch():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", nargs="?", default="up", choices=["up", "verify", "down", "status"]
    )
    parser.add_argument(
        "--verify", action="store_true", help="Run full verification after startup"
    )
    seed = parser.add_mutually_exclusive_group()
    seed.add_argument(
        "--no-seed",
        action="store_true",
        help="Don't create the owner@aegis.local account; sign up from /signup instead (sticky)",
    )
    seed.add_argument("--seed", action="store_true", help="Re-enable the local owner account")
    args = parser.parse_args()
    os.chdir(ROOT)
    STATE.mkdir(parents=True, exist_ok=True)
    STATE.chmod(0o700)
    if args.no_seed or args.seed:
        settings()  # create settings.json on first run
        path = STATE / "settings.json"
        config = json.loads(path.read_text())
        config["seed_owner"] = bool(args.seed)
        write_private(path, json.dumps(config, indent=2) + "\n")
    env = settings()
    try:
        if args.command == "up":
            up(env)
            if args.verify:
                verify(env)
        elif args.command == "verify":
            verify(env)
        elif args.command == "down":
            stop_apps()
            run(COMPOSE + ["stop"], env=env)
            print("Stopped. PostgreSQL and Fuseki data are preserved.")
        else:
            for name in ("api", "dashboard"):
                print(f"{name}: {'running' if live(name) else 'stopped'}")
            run(COMPOSE + ["ps"], env=env)
    except (RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"Local deployment failed: {exc}", file=sys.stderr)
        sys.exit(1)


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "launcher.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another Aegis local command is running.", file=sys.stderr)
            sys.exit(1)
        dispatch()
