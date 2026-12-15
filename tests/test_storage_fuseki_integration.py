"""Optional Fuseki integration test gated by FUSEKI_URL."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from rdflib import Literal

from aegis.namespaces import AEGIS
from aegis.storage import FusekiBackend
from aegis.storage.graphs import TENANT_AUDIT_GRAPH


@pytest.mark.skipif(not os.getenv("FUSEKI_URL"), reason="FUSEKI_URL is not set")
async def test_fuseki_backend_round_trip_against_live_server(repo_root) -> None:
    tenant_id = uuid4()
    backend = FusekiBackend(
        os.environ["FUSEKI_URL"],
        ontology_dir=repo_root / "aegis" / "ontology",
        policies_dir=repo_root / "policies",
    )
    try:
        await backend.provision_tenant(tenant_id)
        await backend.write_triples(
            tenant_id,
            TENANT_AUDIT_GRAPH,
            [(AEGIS.action_1, AEGIS.toolName, Literal("send_email"))],
        )
        rows = await backend.sparql_query(
            tenant_id,
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?tool WHERE {
              GRAPH <http://aegis.dev/graph/tenant/audit> {
                ?action aegis:toolName ?tool .
              }
            }
            """,
        )
        assert rows == [{"tool": "send_email"}]
    finally:
        await backend.delete_tenant(tenant_id)
        await backend.aclose()
