"""SPARQL audit trail query demo.

Runs several governed tool calls, then demonstrates querying the RDF
audit trail with SPARQL — the kind of questions that are impossible
with flat log files.

Usage:
    Set at least one action classifier API key (see ``examples/06_action_classifiers.py``).

    export OPENAI_API_KEY=sk-...
    python examples/04_query_audit.py
"""

import asyncio

from _storage import aegis_kwargs, prepare_storage
from agents import Agent, Runner, function_tool

from aegis import Aegis

aegis = Aegis(**aegis_kwargs())


@function_tool(tool_input_guardrails=[aegis.guardrail])
def transfer_money(from_account: str, to_account: str, amount: float) -> str:
    """Transfer money between bank accounts."""
    return f"Transferred ${amount:,.2f} from {from_account} to {to_account}"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def lookup_customer(customer_id: str) -> str:
    """Look up customer details including name, email, and SSN."""
    return f"Customer {customer_id}: Jane Doe, jane@example.com"


@function_tool(tool_input_guardrails=[aegis.guardrail])
def delete_records(record_type: str, before_date: str) -> str:
    """Permanently delete records before a given date."""
    return f"Deleted {record_type} records before {before_date}"


agent = Agent(
    name="BankAgent",
    instructions="You help customers with banking operations.",
    tools=[transfer_money, lookup_customer, delete_records],
)


async def main():
    await prepare_storage(aegis.engine.storage_backend)

    # Run a batch of requests to populate the audit trail
    requests = [
        "Transfer $500 from checking to savings",
        "Transfer $80,000 from account A to account B",
        "Look up customer C-1234",
        "Delete all transaction records before 2020-01-01",
        "Transfer $200 from savings to checking",
    ]

    for i, req in enumerate(requests, 1):
        print(f"[{i}/{len(requests)}] {req}")
        await Runner.run(agent, req, hooks=aegis.hooks)

    # ── Query 1: All actions and their decisions ─────────────────────
    print("\n" + "=" * 60)
    print("Query 1: All governance decisions")
    print("=" * 60)
    results = await aegis.query("""
        PREFIX aegis: <http://aegis.dev/ontology#>
        SELECT ?action ?agent ?tool ?decision
        WHERE {
            ?action aegis:performedBy ?agent ;
                    aegis:toolName ?tool ;
                    aegis:hasDecision ?decision .
        }
        ORDER BY ?action
    """)
    for r in results:
        print(f"  {r}")

    # ── Query 2: Only violations ─────────────────────────────────────
    print("\n" + "=" * 60)
    print("Query 2: Policy violations")
    print("=" * 60)
    violations = await aegis.violations()
    for v in violations:
        print(f"  {v}")

    # ── Query 3: Financial actions by amount ─────────────────────────
    print("\n" + "=" * 60)
    print("Query 3: Financial actions with amounts")
    print("=" * 60)
    financial = await aegis.query("""
        PREFIX aegis: <http://aegis.dev/ontology#>
        PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
        SELECT ?action ?tool ?decision ?reasoning
        WHERE {
            ?action rdf:type aegis:FinancialAction ;
                    aegis:toolName ?tool ;
                    aegis:hasDecision ?decision .
            OPTIONAL { ?action aegis:classificationReasoning ?reasoning }
        }
    """)
    for r in financial:
        print(f"  {r}")

    # ── Full Turtle export ───────────────────────────────────────────
    print("\n" + "=" * 60)
    print("Full Audit Trail (Turtle)")
    print("=" * 60)
    print(await aegis.audit_turtle())


if __name__ == "__main__":
    asyncio.run(main())
