"""Shared explicit storage setup for examples."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

import httpx

from aegis.storage import FusekiBackend, MemoryBackend

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def memory_backend() -> MemoryBackend:
    backend = MemoryBackend()
    backend.seed_tenant_from_files(
        TENANT_ID,
        ontology_dir=PROJECT_ROOT / "aegis" / "ontology",
        policies_dir=PROJECT_ROOT / "policies",
    )
    return backend


async def prepare_storage(backend: FusekiBackend | MemoryBackend | None = None) -> None:
    """Provision Fuseki examples when FUSEKI_URL is configured."""
    backend = backend or storage_backend()
    if isinstance(backend, FusekiBackend):
        try:
            await backend.provision_tenant(TENANT_ID)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 409:
                raise


def storage_backend() -> FusekiBackend | MemoryBackend:
    fuseki_url = os.getenv("FUSEKI_URL")
    if fuseki_url:
        return FusekiBackend(
            fuseki_url,
            admin_username=os.getenv("FUSEKI_ADMIN_USERNAME"),
            admin_password=os.getenv("FUSEKI_ADMIN_PASSWORD"),
            ontology_dir=PROJECT_ROOT / "aegis" / "ontology",
            policies_dir=PROJECT_ROOT / "policies",
        )
    return memory_backend()


def aegis_kwargs() -> dict:
    backend = storage_backend()
    return {
        "storage": "fuseki" if isinstance(backend, FusekiBackend) else "memory",
        "tenant_id": TENANT_ID,
        "storage_backend": backend,
    }


def engine_kwargs() -> dict:
    backend = storage_backend()
    return {
        "storage_backend": backend,
        "tenant_id": TENANT_ID,
    }
