"""熔断器状态机：CLOSED -> OPEN -> HALF_OPEN -> CLOSED。"""

from __future__ import annotations

from collections.abc import Callable

from src.states import BreakerState, CircuitOpenError
from src.window import OutcomeWindow


class CircuitBreaker:
    def __init__(
        self,
        *,
        window_size: int = 10,
        min_calls: int = 4,
        failure_rate_threshold: float = 0.5,
        recovery_timeout_sec: float = 30.0,
        half_open_max_probes: int = 2,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.min_calls = min_calls
        self.failure_rate_threshold = failure_rate_threshold
        self.recovery_timeout_sec = recovery_timeout_sec
        self.half_open_max_probes = half_open_max_probes
        self._clock = clock or (lambda: 0.0)

        self._state = BreakerState.CLOSED
        self._opened_at: float = 0.0
        self._half_open_inflight: int = 0
        self._half_open_successes: int = 0
        self._window = OutcomeWindow(window_size)

    @property
    def state(self) -> BreakerState:
        return self._state

    def allow_request(self) -> bool:
        now = self._clock()
        if self._state == BreakerState.OPEN:
            if now - self._opened_at >= self.recovery_timeout_sec:
                self._state = BreakerState.HALF_OPEN
                self._half_open_inflight = 0
                self._half_open_successes = 0
            else:
                return False

        if self._state == BreakerState.HALF_OPEN:
            self._half_open_inflight += 1
            return True

        return True

    def record_success(self) -> None:
        if self._state == BreakerState.HALF_OPEN:
            self._half_open_inflight = max(0, self._half_open_inflight - 1)
            self._half_open_successes += 1
            if self._half_open_successes >= self.half_open_max_probes:
                self._state = BreakerState.CLOSED
                self._window.clear()
            return

        self._window.record(True)

    def record_failure(self) -> None:
        if self._state == BreakerState.HALF_OPEN:
            self._half_open_inflight = max(0, self._half_open_inflight - 1)
            self._state = BreakerState.OPEN
            self._opened_at = self._clock()
            return

        self._window.record(False)
        if self._window.failure_rate >= self.failure_rate_threshold:
            self._state = BreakerState.OPEN
            self._opened_at = self._clock()

    def call(self, fn: Callable[[], object]) -> object:
        if not self.allow_request():
            raise CircuitOpenError(f"Circuit breaker is {self._state.value}")
        try:
            res = fn()
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return res
