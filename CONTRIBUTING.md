# Contributing to Aegis

Use a source checkout. The engine resolves policies and ontology assets relative to the repository. Run the following from its root with Python 3.11 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -U pip setuptools wheel
python -m pip install -e '.[dev,security,openai-agents,claude-agent]'
ruff check aegis scripts examples tests
ruff format --check aegis scripts examples tests
python -m pytest -q -rs
pip-audit --skip-editable
(cd dashboard && npm ci && npm run lint && npm run build && npm audit)
```

The default tests skip database acceptance cases. Use an isolated, disposable PostgreSQL database. Run `python -m alembic upgrade head` with a migration role in `DATABASE_URL`. Follow the [CI role grants](.github/workflows/ci.yml) and point both `KERNEL_TEST_DATABASE_URL` and `TEST_DATABASE_URL` at that database as the restricted application role. Rerun pytest and check the skip summary. Never use production data.

## Working across repositories

The [SDK repository](https://github.com/piranav/aegis-sdk) houses the Python client and both assistant plugins. The platform pins a published Git commit in `pyproject.toml`. For local integration testing after installing both projects' dependencies, run `python -m pip install --no-deps -e ../aegis-sdk` in the platform environment. Reinstall the platform with the command above to restore its dependency pin. Test both checkouts before updating the pin to a reviewed upstream commit.

## Pull requests

Describe the affected workflow, include a regression test and record the checks you ran. For schema changes, add a migration and verify tenant isolation with a restricted role. For dashboard changes include screenshots with synthetic data. Keep secrets, generated logs and customer exports out of diffs. Use the [private reporting process](SECURITY.md) for security findings.

## Assistant acceptance tests

Set `AEGIS_PLUGIN_CHECKOUT` to the absolute path of the matching SDK repository
and use the disposable PostgreSQL setup above. Run
`python -m pytest tests/test_plugin_gateway.py -q` to exercise both clients
through their real hook entry points against a loopback API. The tests use temporary
profiles and synthetic prompts. They require no external model credentials.
