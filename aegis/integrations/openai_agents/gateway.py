"""Compatibility imports for the public SDK's gateway guardrails."""

from aegis_sdk.integrations.openai_agents.gateway import (
    make_aegis_gateway_guardrail,
    make_aegis_gateway_output_guardrail,
)

__all__ = ["make_aegis_gateway_guardrail", "make_aegis_gateway_output_guardrail"]
