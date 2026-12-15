"""In-memory StorageBackend implementation for tests and embedded mode."""

from __future__ import annotations

import threading
from collections import defaultdict
from pathlib import Path
from uuid import UUID

from rdflib import Graph

from aegis.storage.graphs import (
    AEGIS_ONTOLOGY_GRAPH,
    AEGIS_SHAPES_GRAPH,
    TENANT_NAMED_GRAPHS,
)


class MemoryBackend:
    """Tenant-scoped RDF store backed by rdflib graphs."""

    def __init__(self) -> None:
        self._graphs: defaultdict[UUID, dict[str, Graph]] = defaultdict(dict)
        self._lock = threading.Lock()

    async def load_graph(self, tenant_id: UUID, graph: str) -> Graph:
        with self._lock:
            source = self._get_graph(tenant_id, graph)
            loaded = Graph()
            loaded += source
            return loaded

    async def write_triples(self, tenant_id: UUID, graph: str, triples: list[tuple]) -> None:
        with self._lock:
            target = self._get_graph(tenant_id, graph)
            for triple in triples:
                target.add(triple)

    async def replace_graph(self, tenant_id: UUID, graph: str, triples: list[tuple]) -> None:
        with self._lock:
            target = Graph()
            for triple in triples:
                target.add(triple)
            self._graphs[tenant_id][graph] = target

    async def sparql_query(self, tenant_id: UUID, query: str) -> list[dict]:
        with self._lock:
            union = Graph()
            for graph in self._graphs[tenant_id].values():
                union += graph
            results = union.query(query)
            return [{str(var): str(val) for var, val in zip(results.vars, row)} for row in results]

    async def sparql_update(self, tenant_id: UUID, update: str) -> None:
        with self._lock:
            union = self._get_graph(tenant_id, TENANT_NAMED_GRAPHS[-2])
            union.update(update)

    async def provision_tenant(self, tenant_id: UUID) -> str:
        with self._lock:
            for graph in TENANT_NAMED_GRAPHS:
                self._get_graph(tenant_id, graph)
        return f"tenant-{tenant_id}"

    async def delete_tenant(self, tenant_id: UUID) -> None:
        with self._lock:
            self._graphs.pop(tenant_id, None)

    def seed_tenant_from_files(
        self,
        tenant_id: UUID,
        *,
        ontology_dir: str | Path | None = None,
        policies_dir: str | Path | None = None,
    ) -> None:
        """Seed base ontology and shapes into the memory backend."""
        ontology_dir = (
            Path(ontology_dir) if ontology_dir else Path(__file__).parents[1] / "ontology"
        )
        policies_dir = (
            Path(policies_dir)
            if policies_dir is not None
            else ontology_dir.parent.parent / "policies"
        )

        ontology = Graph()
        ontology.parse(ontology_dir / "governance.ttl", format="turtle")

        shapes = Graph()
        shapes.parse(ontology_dir / "shapes.ttl", format="turtle")
        if policies_dir.exists():
            for ttl_file in sorted(policies_dir.rglob("*.ttl")):
                shapes.parse(ttl_file, format="turtle")

        with self._lock:
            for graph in TENANT_NAMED_GRAPHS:
                self._get_graph(tenant_id, graph)
            self._graphs[tenant_id][AEGIS_ONTOLOGY_GRAPH] = ontology
            self._graphs[tenant_id][AEGIS_SHAPES_GRAPH] = shapes

    def _get_graph(self, tenant_id: UUID, graph: str) -> Graph:
        if graph not in self._graphs[tenant_id]:
            self._graphs[tenant_id][graph] = Graph()
        return self._graphs[tenant_id][graph]
