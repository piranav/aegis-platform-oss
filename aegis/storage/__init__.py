"""Storage backends for Aegis RDF graphs."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from aegis.storage.fuseki import FusekiBackend
from aegis.storage.graphs import (
    AEGIS_ONTOLOGY_GRAPH,
    AEGIS_SHAPES_GRAPH,
    TENANT_AGENTS_GRAPH,
    TENANT_AUDIT_GRAPH,
    TENANT_NAMED_GRAPHS,
    TENANT_ONTOLOGY_GRAPH,
    TENANT_SHAPES_GRAPH,
)
from aegis.storage.memory import MemoryBackend
from aegis.storage.protocol import StorageBackend


def create_storage_backend(
    storage: Literal["memory", "fuseki"],
    *,
    url: str | None = None,
    ontology_dir: str | Path | None = None,
    policies_dir: str | Path | None = None,
) -> StorageBackend:
    if storage == "memory":
        return MemoryBackend()
    if storage == "fuseki":
        if url is None:
            raise ValueError("url is required when storage='fuseki'")
        return FusekiBackend(url, ontology_dir=ontology_dir, policies_dir=policies_dir)
    raise ValueError(f"Unsupported storage backend: {storage}")


__all__ = [
    "AEGIS_ONTOLOGY_GRAPH",
    "AEGIS_SHAPES_GRAPH",
    "FusekiBackend",
    "MemoryBackend",
    "StorageBackend",
    "TENANT_AGENTS_GRAPH",
    "TENANT_AUDIT_GRAPH",
    "TENANT_NAMED_GRAPHS",
    "TENANT_ONTOLOGY_GRAPH",
    "TENANT_SHAPES_GRAPH",
    "create_storage_backend",
]
