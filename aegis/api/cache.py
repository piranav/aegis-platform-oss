"""Valkey-backed cache and in-memory fallback for tests."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from secrets import token_urlsafe
from typing import Any, Protocol


class CacheBackend(Protocol):
    async def get_json(self, key: str) -> dict[str, Any] | None: ...

    async def set_json(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None: ...

    async def delete(self, *keys: str) -> None: ...

    async def sliding_window(self, key: str, limit: int, window_seconds: int) -> bool: ...

    async def aclose(self) -> None: ...


class InMemoryCache:
    """Async cache with TTL semantics, useful when Valkey is not configured."""

    def __init__(self, clock: Any | None = None) -> None:
        self._clock = clock or time.monotonic
        self._values: dict[str, tuple[float, dict[str, Any]]] = {}
        self._windows: defaultdict[str, list[float]] = defaultdict(list)

    async def get_json(self, key: str) -> dict[str, Any] | None:
        from aegis.api.request_context import record_cache_lookup

        value = self._values.get(key)
        if value is None:
            record_cache_lookup(hit=False, key=key)
            return None
        expires_at, payload = value
        if expires_at <= self._clock():
            self._values.pop(key, None)
            record_cache_lookup(hit=False, key=key)
            return None
        record_cache_lookup(hit=True, key=key)
        return dict(payload)

    async def set_json(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None:
        self._values[key] = (self._clock() + ttl_seconds, dict(value))

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self._values.pop(key, None)
            self._windows.pop(key, None)

    async def sliding_window(self, key: str, limit: int, window_seconds: int) -> bool:
        now = self._clock()
        cutoff = now - window_seconds
        window = [item for item in self._windows[key] if item > cutoff]
        if len(window) >= limit:
            self._windows[key] = window
            return False
        window.append(now)
        self._windows[key] = window
        return True

    async def aclose(self) -> None:
        return None


class ValkeyCache:
    """Redis/Valkey implementation for cache and sliding-window rate limiting."""

    def __init__(self, url: str) -> None:
        from redis.asyncio import Redis

        self._client = Redis.from_url(url, decode_responses=True)

    async def get_json(self, key: str) -> dict[str, Any] | None:
        from aegis.api.request_context import record_cache_lookup

        value = await self._client.get(key)
        if value is None:
            record_cache_lookup(hit=False, key=key)
            return None
        record_cache_lookup(hit=True, key=key)
        return json.loads(value)

    async def set_json(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None:
        await self._client.set(key, json.dumps(value, default=str), ex=ttl_seconds)

    async def delete(self, *keys: str) -> None:
        if keys:
            await self._client.delete(*keys)

    async def sliding_window(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.time()
        cutoff = now - window_seconds
        member = f"{now}:{token_urlsafe(8)}"
        async with self._client.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(key, 0, cutoff)
            pipe.zadd(key, {member: now})
            pipe.zcard(key)
            pipe.expire(key, window_seconds)
            _removed, _added, count, _expiry = await pipe.execute()
        return int(count) <= limit

    async def aclose(self) -> None:
        await self._client.aclose()
