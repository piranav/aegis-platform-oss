# Aegis

Aegis lets teams apply shared rules to AI agents and coding assistants. An application sends a proposed tool call to the gateway. Aegis classifies the action, checks the rules for the agent and its team, and records the decision. The caller can then run an allowed tool and submit its result for screening before showing it to the model.

| Goal | Start here |
| --- | --- |
| Run the API, policy engine and dashboard | [Local setup](#run-locally) |
| Connect a Python application, OpenAI Agents or Claude Agent SDK | [Python SDK](https://github.com/piranav/aegis-sdk) |
| Manage Claude Code or Codex | [Assistant setup](docs/CODING_ASSISTANT_GOVERNANCE.md) and [plugin installation](https://github.com/piranav/aegis-sdk/tree/main/plugins/aegis) |
| Operate an instance | [Deployment](docs/PRODUCTION_DEPLOYMENT.md) and [security](SECURITY.md) |

## Run locally

Use macOS or Linux with Git, Python 3.11+, Node.js 22+, npm and Docker Compose. Start Docker, then run these commands from the checkout.

```sh
./aegis-local --verify
./aegis-local status
```

Open [the dashboard](http://localhost:3000) with the local owner credentials in
`.local/deploy/access.json`. The [API reference](http://127.0.0.1:8080/docs) and
[development inbox](http://localhost:58025) run on the same machine. The default
pattern classifier works without model keys. See [local deployment](docs/LOCAL_DEPLOYMENT.md)
for ports, provider configuration, signup and logs. Stop with `./aegis-local down` to keep your data.

## Check a decision

Register an agent under **Agents** and store its one-time key in the
`AEGIS_API_KEY` environment variable. Use a test agent without access to real customer data.

```sh
export AEGIS_API_URL=http://127.0.0.1:8080
.venv/bin/python examples/13_gateway_client.py
```

Look up the printed audit ID in **Audit**. An input denial or escalation should stop
execution. A result denial should prevent the caller from returning the result.
Screening cannot reverse side effects. For full framework examples see
[OpenAI Agents](examples/14_openai_agents_dashboard_gateway.py) and
[Claude Agent SDK](examples/15_claude_agent_dashboard_gateway.py). These examples
also require the corresponding model provider credentials.

## How it works

- The [organization kernel](docs/KERNEL_GOVERNANCE.md) resolves membership, grants and inherited rules. See [signup codes](docs/SIGNUP_CODES.md) and [directory onboarding](docs/DIRECTORY_ONBOARDING.md).
- [Classification](docs/ACTION_CLASSIFICATION.md) maps tool calls to the action taxonomy. The [constraint registry](docs/CONSTRAINT_REGISTRY.md) checks rules with Z3 before publication. The validator uses SHACL and [built-in policy packs](policies/aegis-builtin/README.md).
- [Result screening](docs/RESULT_SCREENING.md) checks tool output. PostgreSQL stores tenant metadata and Fuseki stores RDF audit data. Valkey and NATS support the running services.
- [Session telemetry](docs/SESSION_TELEMETRY.md), [token usage](docs/TOKENOMICS.md) and [inventory](docs/AGENT_INVENTORY.md) describe what ran and which tools and models were involved.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for tests, database setup and working with the SDK.
Report sensitive issues privately following [SECURITY.md](SECURITY.md).
Released under the [MIT license](LICENSE).
