"""Tests for the in-memory sliding-window rate limiter."""

from __future__ import annotations

from aegis.rate_limiter import RateLimiter


def test_rate_limiter_allows_until_limit_then_blocks() -> None:
    now = 1000.0
    limiter = RateLimiter(clock=lambda: now)

    assert limiter.check("agent:aegis:EmailAction", 2, 60) is True
    assert limiter.check("agent:aegis:EmailAction", 2, 60) is True
    assert limiter.check("agent:aegis:EmailAction", 2, 60) is False


def test_rate_limiter_evicts_expired_entries() -> None:
    current = [1000.0]
    limiter = RateLimiter(clock=lambda: current[0])

    assert limiter.check("agent:aegis:EmailAction", 1, 60) is True
    assert limiter.check("agent:aegis:EmailAction", 1, 60) is False

    current[0] = 1060.1

    assert limiter.check("agent:aegis:EmailAction", 1, 60) is True


def test_rate_limiter_isolates_keys() -> None:
    now = 1000.0
    limiter = RateLimiter(clock=lambda: now)

    assert limiter.check("agent-1:aegis:EmailAction", 1, 60) is True
    assert limiter.check("agent-1:aegis:EmailAction", 1, 60) is False
    assert limiter.check("agent-2:aegis:EmailAction", 1, 60) is True
