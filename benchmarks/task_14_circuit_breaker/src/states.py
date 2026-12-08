"""熔断器状态与异常定义。"""

from __future__ import annotations

from enum import StrEnum


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(RuntimeError):
    """熔断器处于 OPEN 或半开探测名额已满时拒绝请求。"""
