"""Thread-safe per-client sliding-window rate limiter (#144)."""

from __future__ import annotations

import math
import threading
import time
from collections import deque


class RateLimiter:
    """Bounded sliding-window rate limiter returning remaining quota and Retry-After seconds."""

    def __init__(self, *, max_requests: int = 120, window_seconds: int = 60) -> None:
        if max_requests < 1 or window_seconds < 1:
            raise ValueError("max_requests and window_seconds must be positive")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, client_key: str, *, now_epoch: float | None = None) -> tuple[bool, int, int]:
        now = float(now_epoch if now_epoch is not None else time.monotonic())
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.setdefault(client_key or "anonymous", deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, math.ceil(q[0] + self.window_seconds - now))
                return False, 0, retry_after
            q.append(now)
            remaining = max(0, self.max_requests - len(q))
            return True, remaining, 0
