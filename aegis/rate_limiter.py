"""In-memory sliding-window rate limiter."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable
from threading import Lock
from time import monotonic


class RateLimiter:
    """Sliding-window rate limiter for action types."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or monotonic
        self._windows: defaultdict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> bool:
        """Return True if within limit, False if exceeded."""
        now = self._clock()
        cutoff = now - window_seconds

        with self._lock:
            window = self._windows[key]
            while window and window[0] <= cutoff:
                window.popleft()

            if len(window) >= limit:
                return False

            window.append(now)
            return True
