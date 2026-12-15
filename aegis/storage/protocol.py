"""Storage protocol for tenant-scoped RDF graph backends."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from rdflib import Graph


class StorageBackend(Protocol):
    async def load_graph(self, tenant_id: UUID, graph: str) -> Graph: ...

    async def write_triples(self, tenant_id: UUID, graph: str, triples: list[tuple]) -> None: ...

    async def replace_graph(self, tenant_id: UUID, graph: str, triples: list[tuple]) -> None: ...

    async def sparql_query(self, tenant_id: UUID, query: str) -> list[dict]: ...

    async def sparql_update(self, tenant_id: UUID, update: str) -> None: ...

    async def provision_tenant(self, tenant_id: UUID) -> str: ...

    async def delete_tenant(self, tenant_id: UUID) -> None: ...
