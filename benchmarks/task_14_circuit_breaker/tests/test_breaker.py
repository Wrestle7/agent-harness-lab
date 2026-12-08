"""熔断器滑动窗口、最小样本门槛、半开并发探测与恢复测试。"""

import pytest

from src.breaker import CircuitBreaker
from src.states import BreakerState, CircuitOpenError


def test_min_calls_and_sliding_window_eviction() -> None:
    now = [0.0]
    cb = CircuitBreaker(window_size=4, min_calls=4, failure_rate_threshold=0.5, clock=lambda: now[0])

    # 样本数未达 min_calls=4 前，哪怕第 1 次就失败（100%）也不能提前熔断
    cb.record_failure()
    assert cb.state == BreakerState.CLOSED

    cb.record_success()
    cb.record_success()
    cb.record_success()
    assert cb.state == BreakerState.CLOSED  # 4 次里 1 失败 = 25%

    # 第 5 次失败后，最早的第 1 次失败被滑出窗口（window_size=4），窗口内为 [T, T, T, F] = 25% 仍闭合
    cb.record_failure()
    assert cb.state == BreakerState.CLOSED

    # 再失败 1 次 -> [T, T, F, F] = 50% >= 0.5 -> 打开熔断
    cb.record_failure()
    assert cb.state == BreakerState.OPEN


def test_half_open_probe_limit_and_recovery_to_closed() -> None:
    now = [10.0]
    cb = CircuitBreaker(
        window_size=4,
        min_calls=2,
        failure_rate_threshold=0.5,
        recovery_timeout_sec=5.0,
        half_open_max_probes=2,
        clock=lambda: now[0],
    )
    cb.record_failure()
    cb.record_failure()
    assert cb.state == BreakerState.OPEN
    assert cb.allow_request() is False

    # 冷却时间到期自动转 HALF_OPEN（直接读 state 也应反映最新状态）
    now[0] = 15.0
    assert cb.state == BreakerState.HALF_OPEN

    # 半开态最多允许 2 个并发/总探测请求，第 3 个必须拒绝
    assert cb.allow_request() is True
    assert cb.allow_request() is True
    assert cb.allow_request() is False

    cb.record_success()
    assert cb.state == BreakerState.HALF_OPEN
    cb.record_success()
    assert cb.state == BreakerState.CLOSED
