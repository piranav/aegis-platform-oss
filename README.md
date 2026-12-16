# Aegis

Aegis lets teams apply shared rules to AI agents and coding assistants. An application sends a proposed tool call to the gateway. Aegis classifies the action, checks the rules for the agent and its team, and records the decision. The caller can then run an allowed tool and submit its result for screening before showing it to the model.

| Goal | Start here |
| --- | --- |
| Run the API, policy engine and dashboard | [Local setup](#run-locally) |
| Write, check and apply rules | [Rule DSL guide and examples](docs/RULE_DSL.md) |
| Connect a Python application, OpenAI Agents or Claude Agent SDK | [Python SDK](https://github.com/piranav/aegis-sdk) |
| Manage Claude Code or Codex | [Assistant setup](docs/CODING_ASSISTANT_GOVERNANCE.md) and [plugin installation](https://github.com/piranav/aegis-sdk/tree/main/plugins/aegis) |
| Operate an instance | [Deployment](docs/PRODUCTION_DEPLOYMENT.md) and [security](SECURITY.md) |

## Prerequisites and API keys

**You can run Aegis locally without buying an API key.** The launcher generates
local passwords and signing and encryption secrets. You can sign in, register
agents, test policies, inspect audit events and screen results with local
detectors. The default keyword rules are for development and demos. They
cannot judge meaning like a model, and the Assistant needs a model provider.

| What you want to do | Credential | Where to get it |
| --- | --- | --- |
| Classify actions and screen results with Jev | `TYPESAFE_API_KEY` | [TypeSafe console](https://console.typesafe.ai/) |
| Use OpenAI for classification, Jev action fallback or the Assistant | `OPENAI_API_KEY` | [OpenAI API keys](https://platform.openai.com/api-keys) |
| Use Claude for classification or the Assistant | `ANTHROPIC_API_KEY` | [Claude API keys](https://platform.claude.com/keys/api-keys) |
| Use Gemini for classification | `GOOGLE_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) |
| Deliver real email instead of using the local inbox | `RESEND_API_KEY` | [Resend](https://resend.com/api-keys) and [email settings](docs/LOCAL_DEPLOYMENT.md) |
| Connect a Python agent to Aegis | `AEGIS_API_KEY` | Register the agent under **Agents** in your dashboard and save its one-time key |

**Choose only the services you need.** For local model access, copy
[`ai.env.example`](ai.env.example) to `.local/deploy/ai.env` and fill in the
keys you want. A Jev key alone enables Jev. Adding an OpenAI key also enables
action fallback unless you disable it. Read the [local setup and cost example](docs/LOCAL_DEPLOYMENT.md#model-keys-and-costs)
before sending real tool data. For production, configure [the server environment](docs/PRODUCTION_DEPLOYMENT.md#production-model-keys).

Keep platform keys on the server. An agent uses its own Aegis key and supplies
its own model credentials for inference. Claude Code and Codex plugins use
[an invitation code](docs/CODING_ASSISTANT_GOVERNANCE.md).

## Run locally

Use macOS or Linux with Git, Python 3.11+, Node.js 22+ (24 recommended), npm and Docker Compose. Start Docker, then run these commands from the checkout.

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
