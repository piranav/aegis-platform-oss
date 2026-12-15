"""Tests for the in-memory StorageBackend."""

from __future__ import annotations

from uuid import UUID

from rdflib import Literal, URIRef

from aegis.namespaces import AEGIS
from aegis.storage import MemoryBackend
from aegis.storage.graphs import (
    AEGIS_ONTOLOGY_GRAPH,
    TENANT_AUDIT_GRAPH,
)

TENANT_ID = UUID("00000000-0000-0000-0000-000000000123")


async def test_memory_backend_provisions_and_deletes_tenant() -> None:
    backend = MemoryBackend()

    dataset = await backend.provision_tenant(TENANT_ID)
    assert dataset == f"tenant-{TENANT_ID}"

    await backend.write_triples(
        TENANT_ID,
        TENANT_AUDIT_GRAPH,
        [(AEGIS.action_1, AEGIS.toolName, Literal("send_email"))],
    )
    assert len(await backend.load_graph(TENANT_ID, TENANT_AUDIT_GRAPH)) == 1

    await backend.delete_tenant(TENANT_ID)
    assert len(await backend.load_graph(TENANT_ID, TENANT_AUDIT_GRAPH)) == 0


async def test_memory_backend_queries_across_tenant_graphs() -> None:
    backend = MemoryBackend()
    await backend.write_triples(
        TENANT_ID,
        TENANT_AUDIT_GRAPH,
        [(AEGIS.action_1, AEGIS.toolName, Literal("send_email"))],
    )

    rows = await backend.sparql_query(
        TENANT_ID,
        """
        PREFIX aegis: <http://aegis.dev/ontology#>
        SELECT ?tool WHERE { ?action aegis:toolName ?tool }
        """,
    )

    assert rows == [{"tool": "send_email"}]


async def test_memory_backend_sparql_update_targets_audit_graph() -> None:
    backend = MemoryBackend()

    await backend.sparql_update(
        TENANT_ID,
        """
        PREFIX aegis: <http://aegis.dev/ontology#>
        INSERT DATA { aegis:action_1 aegis:toolName "transfer" }
        """,
    )

    graph = await backend.load_graph(TENANT_ID, TENANT_AUDIT_GRAPH)
    assert (AEGIS.action_1, AEGIS.toolName, Literal("transfer")) in graph


async def test_memory_backend_seeds_local_ontology(repo_root) -> None:
    backend = MemoryBackend()
    backend.seed_tenant_from_files(
        TENANT_ID,
        ontology_dir=repo_root / "aegis" / "ontology",
        policies_dir=repo_root / "policies",
    )

    ontology = await backend.load_graph(TENANT_ID, AEGIS_ONTOLOGY_GRAPH)
    assert (URIRef(AEGIS.Action), None, None) in ontology
