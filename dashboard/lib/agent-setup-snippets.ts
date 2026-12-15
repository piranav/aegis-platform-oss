import type { AgentFramework } from "@/types/domain";

interface AgentSetupSnippetInput {
  framework: AgentFramework;
  apiUrl: string;
  apiKey: string;
  agentName: string;
}

export function agentSetupSnippetTitle(framework: AgentFramework) {
  if (framework === "claude") return "Claude Agent SDK setup";
  if (framework === "openai-agents") return "OpenAI Agents setup";
  return "Custom agent setup";
}

export function buildAgentSetupSnippet({
  framework,
  apiUrl,
  apiKey,
  agentName
}: AgentSetupSnippetInput) {
  const env = `# Install the public SDK from github.com/piranav/aegis-sdk (see its README).
export AEGIS_API_URL=${apiUrl}
export AEGIS_API_KEY=${apiKey}`;
  const pyAgentName = JSON.stringify(agentName);

  if (framework === "claude") {
    return `${env}

from claude_agent_sdk import ClaudeSDKClient

from aegis_sdk import AegisGatewayClient, AegisTelemetry, bind_session
from aegis_sdk.integrations.claude_agent import AegisClaudeGatewayProvider

aegis_client = AegisGatewayClient.from_env()
provider = AegisClaudeGatewayProvider(
    aegis_client,
    telemetry=AegisTelemetry.from_client(aegis_client),  # sessions, models, tokens
)

options = provider.get_options(
    model="claude-sonnet-4-5",
    max_turns=3,
    system_prompt="You are " + ${pyAgentName} + ".",
    # tools=[...],
    # mcp_servers={...},
    # allowed_tools=[...],
)

async def main():
    with bind_session(customer_id="your-customer-id"):
        async with ClaudeSDKClient(options=options) as client:
            await client.query("Run the governed workflow.")
            async for message in provider.instrument(client.receive_response()):
                print(message)`;
  }

  if (framework === "openai-agents") {
    return `${env}

from agents import Runner

from aegis_sdk import AegisGatewayClient, AegisTelemetry, bind_session
from aegis_sdk.integrations.openai_agents import (
    AegisRunHooks,
    make_aegis_gateway_guardrail,
    make_aegis_gateway_output_guardrail,
)

aegis_client = AegisGatewayClient.from_env()
input_guardrail = make_aegis_gateway_guardrail(aegis_client)
output_guardrail = make_aegis_gateway_output_guardrail(aegis_client)
hooks = AegisRunHooks(telemetry=AegisTelemetry.from_client(aegis_client))

# Attach to each function_tool:
# tool_input_guardrails=[input_guardrail]
# tool_output_guardrails=[output_guardrail]

# Report each run as a session, attributed to your customer:
# with bind_session(customer_id="your-customer-id"):
#     result = await Runner.run(agent, prompt, hooks=hooks)`;
  }

  return `${env}

from aegis_sdk import ActionContext, AegisGatewayClient

with AegisGatewayClient.from_env() as aegis:
    input_decision = aegis.evaluate(
        ActionContext(
            agent_name=${pyAgentName},
            tool_name="lookup_balance",
            tool_args={"account_id": "acct_123"},
        )
    )
    result_decision = aegis.evaluate_result(
        input_decision.audit_id,
        "Customer acct_123 balance is $10.00.",
        {"source": "agent-runtime"},
    )`;
}
