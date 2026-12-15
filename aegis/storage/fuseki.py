"""Apache Jena Fuseki StorageBackend implementation."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

import httpx
from rdflib import Graph

from aegis.storage.graphs import (
    AEGIS_ONTOLOGY_GRAPH,
    AEGIS_SHAPES_GRAPH,
    TENANT_AGENTS_GRAPH,
    TENANT_AUDIT_GRAPH,
    TENANT_NAMED_GRAPHS,
    TENANT_ONTOLOGY_GRAPH,
    TENANT_SHAPES_GRAPH,
)


def _fuseki_operation_from_url(url: str) -> str:
    if "/sparql" in url:
        return "query"
    if "/update" in url:
        return "update"
    if "/data" in url:
        return "data"
    if "/$/datasets" in url:
        return "provision"
    return "other"


class FusekiBackend:
    """SPARQL 1.1 over HTTP storage backend for per-tenant Fuseki datasets."""

    def __init__(
        self,
        url: str,
        *,
        admin_username: str | None = None,
        admin_password: str | None = None,
        client: httpx.AsyncClient | None = None,
        ontology_dir: str | Path | None = None,
        policies_dir: str | Path | None = None,
        max_retries: int = 3,
    ) -> None:
        self.url = url.rstrip("/")
        self.admin_username = admin_username or os.getenv("FUSEKI_ADMIN_USERNAME")
        self.admin_password = admin_password or os.getenv("FUSEKI_ADMIN_PASSWORD")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=100,
                keepalive_expiry=60,
            )
        )
        self._ontology_dir = (
            Path(ontology_dir) if ontology_dir else Path(__file__).parents[1] / "ontology"
        )
        self._policies_dir = (
            Path(policies_dir)
            if policies_dir is not None
            else self._ontology_dir.parent.parent / "policies"
        )
        self._max_retries = max_retries

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def load_graph(self, tenant_id: UUID, graph: str) -> Graph:
        try:
            response = await self._request(
                "GET",
                self._dataset_url(tenant_id, "data"),
                tenant_id=tenant_id,
                params={"graph": graph},
                headers={"Accept": "text/turtle"},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404 and graph in OPTIONAL_EMPTY_GRAPHS:
                return Graph()
            raise
        loaded = Graph()
        if response.text.strip():
            loaded.parse(data=response.text, format="turtle")
        return loaded

    async def write_triples(self, tenant_id: UUID, graph: str, triples: list[tuple]) -> None:
        data = Graph()
        for triple in triples:
            data.add(triple)
        await self._put_graph(tenant_id, graph, data, append=True)

    async def replace_graph(self, tenant_id: UUID, graph: str, triples: list[tuple]) -> None:
        data = Graph()
        for triple in triples:
            data.add(triple)
        await self._put_graph(tenant_id, graph, data, append=False)

    async def sparql_query(self, tenant_id: UUID, query: str) -> list[dict]:
        response = await self._request(
            "POST",
            self._dataset_url(tenant_id, "sparql"),
            tenant_id=tenant_id,
            content=urlencode([("query", query), *self._dataset_graph_params()]),
            headers={
                "Accept": "application/sparql-results+json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        payload = response.json()
        vars_ = payload.get("head", {}).get("vars", [])
        rows: list[dict] = []
        for binding in payload.get("results", {}).get("bindings", []):
            rows.append({var: binding[var].get("value", "") for var in vars_ if var in binding})
        return rows

    async def sparql_update(self, tenant_id: UUID, update: str) -> None:
        await self._request(
            "POST",
            self._dataset_url(tenant_id, "update"),
            tenant_id=tenant_id,
            data={"update": update},
        )

    async def provision_tenant(self, tenant_id: UUID) -> str:
        dataset = self._dataset_name(tenant_id)
        try:
            await self._request(
                "POST",
                f"{self.url}/$/datasets",
                tenant_id=tenant_id,
                data={"dbName": dataset, "dbType": "tdb2"},
                auth=self._admin_auth(),
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 409:
                raise

        create_graphs = "\n".join(
            f"CREATE SILENT GRAPH <{graph}>;" for graph in TENANT_NAMED_GRAPHS
        )
        await self.sparql_update(tenant_id, create_graphs)
        await self._put_graph(tenant_id, AEGIS_ONTOLOGY_GRAPH, self._base_ontology_graph())
        await self._put_graph(tenant_id, AEGIS_SHAPES_GRAPH, self._base_shapes_graph())
        return dataset

    async def delete_tenant(self, tenant_id: UUID) -> None:
        from aegis.api.request_context import record_fuseki_request

        start = time.perf_counter()
        try:
            response = await self._client.delete(
                f"{self.url}/$/datasets/{self._dataset_name(tenant_id)}",
                auth=self._admin_auth(),
            )
            if response.status_code == 404:
                return
            response.raise_for_status()
        finally:
            record_fuseki_request(
                tenant_id=tenant_id,
                operation="delete_dataset",
                elapsed_seconds=time.perf_counter() - start,
            )

    async def _put_graph(
        self,
        tenant_id: UUID,
        graph: str,
        data: Graph,
        *,
        append: bool = False,
    ) -> None:
        serialized = data.serialize(format="nt")
        method = "POST" if append else "PUT"
        await self._request(
            method,
            self._dataset_url(tenant_id, "data"),
            tenant_id=tenant_id,
            params={"graph": graph},
            content=serialized,
            headers={"Content-Type": "application/n-triples"},
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        tenant_id: UUID | None = None,
        **kwargs,
    ) -> httpx.Response:
        from aegis.api.request_context import record_fuseki_request

        if "auth" not in kwargs:
            auth = self._admin_auth()
            if auth is not None:
                kwargs["auth"] = auth
        last_exc: Exception | None = None
        start = time.perf_counter()
        try:
            for attempt in range(self._max_retries + 1):
                try:
                    response = await self._client.request(method, url, **kwargs)
                    if response.status_code < 500:
                        response.raise_for_status()
                        return response
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code < 500 or attempt == self._max_retries:
                        raise
                    last_exc = exc
                except httpx.TransportError as exc:
                    if attempt == self._max_retries:
                        raise
                    last_exc = exc

                await asyncio.sleep(0.1 * (2**attempt))

            if last_exc is not None:
                raise last_exc
            raise RuntimeError("Fuseki request failed without an exception")
        finally:
            if tenant_id is not None:
                record_fuseki_request(
                    tenant_id=tenant_id,
                    operation=_fuseki_operation_from_url(url),
                    elapsed_seconds=time.perf_counter() - start,
                )

    def _base_ontology_graph(self) -> Graph:
        graph = Graph()
        graph.parse(self._ontology_dir / "governance.ttl", format="turtle")
        return graph

    def _base_shapes_graph(self) -> Graph:
        graph = Graph()
        graph.parse(self._ontology_dir / "shapes.ttl", format="turtle")
        if self._policies_dir.exists():
            for ttl_file in sorted(self._policies_dir.rglob("*.ttl")):
                graph.parse(ttl_file, format="turtle")
        return graph

    def _dataset_url(self, tenant_id: UUID, endpoint: str) -> str:
        return f"{self.url}/{self._dataset_name(tenant_id)}/{endpoint}"

    @staticmethod
    def _dataset_name(tenant_id: UUID) -> str:
        return f"tenant-{tenant_id}"

    def _admin_auth(self) -> tuple[str, str] | None:
        if self.admin_username is None or self.admin_password is None:
            return None
        return (self.admin_username, self.admin_password)

    @staticmethod
    def _dataset_graph_params() -> list[tuple[str, str]]:
        return [
            *[("default-graph-uri", graph) for graph in TENANT_NAMED_GRAPHS],
            *[("named-graph-uri", graph) for graph in TENANT_NAMED_GRAPHS],
        ]


OPTIONAL_EMPTY_GRAPHS = {
    TENANT_ONTOLOGY_GRAPH,
    TENANT_SHAPES_GRAPH,
    TENANT_AUDIT_GRAPH,
    TENANT_AGENTS_GRAPH,
}
