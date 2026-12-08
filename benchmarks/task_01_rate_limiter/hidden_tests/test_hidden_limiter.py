"""Hidden holdout tests for task_01_rate_limiter (anti-hardcoding & sliding boundary stress)."""

from src.limiter import SlidingWindowRateLimiter


def test_hidden_burst_and_exact_expiry_sequence() -> None:
    lim = SlidingWindowRateLimiter(max_requests=4, window_seconds=2.5)
    for t in (100.0, 100.5, 101.0, 101.5):
        assert lim.allow("tenant_z", t) is True
    assert lim.allow("tenant_z", 102.49) is False
    # At 102.5, 100.0 expires exactly -> 1 slot opens
    assert lim.allow("tenant_z", 102.5) is True
    assert lim.remaining("tenant_z", 102.5) == 0
    # At 103.5, 100.5 & 101.0 have expired -> remaining should be 2
    snap = lim.snapshot("tenant_z", 103.5)
    assert snap.used == 2
    assert snap.remaining == 2
