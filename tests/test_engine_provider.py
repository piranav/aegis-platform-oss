"""First runtime evaluation must provision persistent shared tenant graphs."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from aegis.api.engine import EngineProvider
from aegis.api.settings import ApiSettings


async def test_persistent_tenant_provisioned_once_across_policy_revisions():
    backend = AsyncMock()
    provider = EngineProvider(ApiSettings(classifier_provider="pattern"), storage_backend=backend)
    tenant = uuid4()
    first = await provider.get_engine(tenant, revision=1)
    assert await provider.get_engine(tenant, revision=1) is first
    assert await provider.get_engine(tenant, revision=2) is not first
    backend.provision_tenant.assert_awaited_once_with(tenant)


async def test_failed_provisioning_does_not_cache_an_unusable_engine():
    backend = AsyncMock()
    backend.provision_tenant.side_effect = [RuntimeError("storage unavailable"), "dataset"]
    provider = EngineProvider(ApiSettings(classifier_provider="pattern"), storage_backend=backend)
    tenant = uuid4()
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await provider.get_engine(tenant, revision=1)
    assert tenant not in provider._engines
    assert await provider.get_engine(tenant, revision=1)
    assert backend.provision_tenant.await_count == 2
