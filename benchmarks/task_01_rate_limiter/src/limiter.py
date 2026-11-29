"""Per-user sliding window rate limiter."""

from __future__ import annotations

from collections import defaultdict, deque

from src.models import QuotaSnapshot


class SlidingWindowRateLimiter:
    """Allow at most `max_requests` per user within a rolling window of `window_seconds`.

    Timestamps older than or equal to `now - window_seconds` are considered expired.
    """

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.max_requests = max_requests
        self.window_seconds = float(window_seconds)
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def _evict_expired(self, user_id: str, now: float) -> deque[float]:
        bucket = self._events[user_id]
        while bucket and (now - bucket[0]) > self.window_seconds:
            bucket.popleft()
        return bucket

    def allow(self, user_id: str, now: float) -> bool:
        """Record request if within quota and return True; otherwise reject and return False."""
        bucket = self._evict_expired(user_id, now)
        if len(bucket) > self.max_requests:
            return False
        bucket.append(now)
        return True

    def remaining(self, user_id: str, now: float) -> int:
        """Return remaining request allowance at timestamp `now`."""
        bucket = self._evict_expired(user_id, now)
        return max(0, self.max_requests - len(bucket))

    def snapshot(self, user_id: str, now: float) -> QuotaSnapshot:
        """Return structured quota snapshot for observability."""
        bucket = self._evict_expired(user_id, now)
        used = len(bucket)
        return QuotaSnapshot(
            user_id=user_id,
            used=used,
            limit=self.max_requests,
            remaining=max(0, self.max_requests - used),
            window_seconds=self.window_seconds,
        )
