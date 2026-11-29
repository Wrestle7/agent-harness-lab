"""Tests for SlidingWindowRateLimiter."""

from __future__ import annotations

from src.limiter import SlidingWindowRateLimiter


def test_enforces_exact_max_requests() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=3, window_seconds=10.0)
    assert limiter.allow("alice", 1.0) is True
    assert limiter.allow("alice", 2.0) is True
    assert limiter.allow("alice", 3.0) is True
    assert limiter.allow("alice", 4.0) is False
    assert limiter.remaining("alice", 4.0) == 0


def test_exact_window_boundary_expires_old_event() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=5.0)
    assert limiter.allow("bob", 10.0) is True
    assert limiter.allow("bob", 12.0) is True
    assert limiter.allow("bob", 14.9) is False
    # At t=15.0, event at t=10.0 is exactly 5.0s old and must be expired
    assert limiter.allow("bob", 15.0) is True
    assert limiter.remaining("bob", 15.0) == 0


def test_users_are_isolated() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=10.0)
    assert limiter.allow("u1", 0.0) is True
    assert limiter.allow("u1", 1.0) is False
    assert limiter.allow("u2", 1.0) is True


def test_snapshot_reflects_usage_after_expiry() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=5.0)
    limiter.allow("u1", 0.0)
    limiter.allow("u1", 2.0)
    snap = limiter.snapshot("u1", 5.0)
    assert snap.used == 1
    assert snap.remaining == 1
