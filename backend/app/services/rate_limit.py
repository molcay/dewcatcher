from __future__ import annotations

import time
from collections import deque


class SlidingWindowLimiter:
    """In-memory per-key sliding-window limiter.

    The control plane runs as a single instance, so process-local counters are
    sufficient and avoid a database write on every request.
    """

    def __init__(self, *, limit: int, window_seconds: float, max_keys: int = 10_000) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        hits = self._hits[key]
        cutoff = now - self.window_seconds
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if not hits:
            self._hits.pop(key, None)
        return hits

    def _evict_if_needed(self, now: float, incoming_key: str) -> None:
        if len(self._hits) < self._max_keys or incoming_key in self._hits:
            return
        for key in list(self._hits):
            if not self._prune(key, now):
                if len(self._hits) < self._max_keys:
                    return
        # Fall back to dropping the oldest insertion if every bucket is active.
        oldest = next(iter(self._hits), None)
        if oldest is not None:
            self._hits.pop(oldest, None)

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        """Return (allowed, retry_after_seconds) and record an allowed hit."""
        current = time.monotonic() if now is None else now
        hits = self._hits.get(key)
        if hits is not None:
            hits = self._prune(key, current)
        if not hits:
            self._evict_if_needed(current, key)
            hits = self._hits.setdefault(key, deque())
        if len(hits) >= self.limit:
            oldest = hits[0]
            retry_after = max(0.0, oldest + self.window_seconds - current)
            return False, retry_after
        hits.append(current)
        return True, 0.0

    def peek(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        """Check whether a key is currently blocked without recording a hit."""
        current = time.monotonic() if now is None else now
        hits = self._hits.get(key)
        if hits is None:
            return True, 0.0
        hits = self._prune(key, current)
        if not hits or len(hits) < self.limit:
            return True, 0.0
        oldest = hits[0]
        return False, max(0.0, oldest + self.window_seconds - current)

    def record(self, key: str, *, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        hits = self._hits.get(key)
        if hits is not None:
            hits = self._prune(key, current)
        if not hits:
            self._evict_if_needed(current, key)
            hits = self._hits.setdefault(key, deque())
        hits.append(current)

    def clear(self, key: str) -> None:
        self._hits.pop(key, None)

    def reset(self) -> None:
        self._hits.clear()
