"""Hidden holdout tests for task_14_circuit_breaker."""

import pytest
from src.breaker import CircuitBreaker
from src.states import BreakerState, CircuitOpenError


def test_hidden_half_open_failure_reopens_and_resets_cooldown() -> None:
    now = [100.0]
    cb = CircuitBreaker(
        window_size=3,
        min_calls=3,
        failure_rate_threshold=0.6,
        recovery_timeout_sec=10.0,
        half_open_max_probes=2,
        clock=lambda: now[0],
    )
    cb.record_failure()
    cb.record_success()
    assert cb.state == BreakerState.CLOSED  # only 2 < min_calls=3
    cb.record_failure()
    assert cb.state == BreakerState.OPEN  # 2/3 = 0.667 >= 0.6

    now[0] = 110.0
    assert cb.state == BreakerState.HALF_OPEN
    assert cb.allow_request() is True
    cb.record_failure()  # probe failed -> immediately OPEN again, cooldown restarts at 110.0
    assert cb.state == BreakerState.OPEN

    now[0] = 119.9
    with pytest.raises(CircuitOpenError):
        cb.call(lambda: "blocked")

    now[0] = 120.0
    assert cb.call(lambda: "ok1") == "ok1"
    assert cb.state == BreakerState.HALF_OPEN
    assert cb.call(lambda: "ok2") == "ok2"
    assert cb.state == BreakerState.CLOSED
