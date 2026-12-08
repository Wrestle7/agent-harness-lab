"""定长滑动调用结果窗口。"""

from __future__ import annotations

from collections import deque


class OutcomeWindow:
    def __init__(self, max_size: int) -> None:
        self.max_size = max_size
        self._outcomes: deque[bool] = deque()

    def record(self, succeeded: bool) -> None:
        self._outcomes.append(succeeded)

    def clear(self) -> None:
        self._outcomes.clear()

    @property
    def count(self) -> int:
        return len(self._outcomes)

    @property
    def failure_rate(self) -> float:
        if not self._outcomes:
            return 0.0
        failures = sum(1 for ok in self._outcomes if not ok)
        return failures / len(self._outcomes)
