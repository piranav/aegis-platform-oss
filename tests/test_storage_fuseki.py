"""Tests for Fuseki StorageBackend HTTP behavior."""

from __future__ import annotations

from urllib.parse import parse_qs
from uuid import UUID

import httpx
import pytest
from rdflib import Literal

from aegis.namespaces import AEGIS
from aegis.storage import FusekiBackend
from aegis.storage.graphs import AEGIS_ONTOLOGY_GRAPH, AEGIS_SHAPES_GRAPH, TENANT_AUDIT_GRAPH

TENANT_ID = UUID("00000000-0000-0000-0000-000000000456")


def _backend(handler) -> FusekiBackend:
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    return FusekiBackend("http://fuseki:3030", client=client, max_retries=0)


async def test_fuseki_load_graph_uses_graph_store_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="@prefix aegis: <http://aegis.dev/ontology#> .")

    backend = _backend(handler)
    await backend.load_graph(TENANT_ID, TENANT_AUDIT_GRAPH)

    assert seen[0].method == "GET"
    assert str(seen[0].url).startswith(f"http://fuseki:3030/tenant-{TENANT_ID}/data")
    assert seen[0].url.params["graph"] == TENANT_AUDIT_GRAPH


async def test_fuseki_load_graph_treats_missing_optional_graph_as_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    backend = _backend(handler)
    graph = await backend.load_graph(TENANT_ID, TENANT_AUDIT_GRAPH)

    assert len(graph) == 0


async def test_fuseki_write_triples_posts_ntriples_to_named_graph() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    backend = _backend(handler)
    await backend.write_triples(
        TENANT_ID,
        TENANT_AUDIT_GRAPH,
        [(AEGIS.action_1, AEGIS.toolName, Literal("send_email"))],
    )

    assert seen[0].method == "POST"
    assert str(seen[0].url).startswith(f"http://fuseki:3030/tenant-{TENANT_ID}/data")
    assert seen[0].url.params["graph"] == TENANT_AUDIT_GRAPH
    assert seen[0].headers["content-type"] == "application/n-triples"
    assert b"send_email" in seen[0].content


async def test_fuseki_sparql_query_parses_json_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == f"http://fuseki:3030/tenant-{TENANT_ID}/sparql"
        body = parse_qs(request.content.decode())
        assert TENANT_AUDIT_GRAPH in body["default-graph-uri"]
        assert TENANT_AUDIT_GRAPH in body["named-graph-uri"]
        return httpx.Response(
            200,
            json={
                "head": {"vars": ["tool"]},
                "results": {"bindings": [{"tool": {"type": "literal", "value": "send_email"}}]},
            },
        )

    backend = _backend(handler)
    rows = await backend.sparql_query(TENANT_ID, "SELECT ?tool WHERE {}")

    assert rows == [{"tool": "send_email"}]


async def test_fuseki_provision_creates_dataset_and_seeds_base_graphs() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    backend = _backend(handler)
    dataset = await backend.provision_tenant(TENANT_ID)

    assert dataset == f"tenant-{TENANT_ID}"
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "http://fuseki:3030/$/datasets"
    assert seen[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(seen[0].content.decode()) == {"dbName": [dataset], "dbType": ["tdb2"]}
    graph_params = [request.url.params.get("graph") for request in seen]
    assert AEGIS_ONTOLOGY_GRAPH in graph_params
    assert AEGIS_SHAPES_GRAPH in graph_params


async def test_fuseki_retries_5xx_but_not_4xx(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep_calls: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr("aegis.storage.fuseki.asyncio.sleep", fake_sleep)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(500, request=request)
        return httpx.Response(200, json={"head": {"vars": []}, "results": {"bindings": []}})

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    backend = FusekiBackend("http://fuseki:3030", client=client, max_retries=1)

    assert await backend.sparql_query(TENANT_ID, "SELECT * WHERE {}") == []
    assert attempts == 2
    assert sleep_calls == [0.1]

    async def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    backend = FusekiBackend(
        "http://fuseki:3030",
        client=httpx.AsyncClient(transport=httpx.MockTransport(not_found)),
        max_retries=1,
    )
    with pytest.raises(httpx.HTTPStatusError):
        await backend.sparql_query(TENANT_ID, "SELECT * WHERE {}")
