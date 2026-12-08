"""异步工作流节点定义与运行报告模型。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class NodeStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


NodeFn = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class RetryConfig:
    max_retries: int = 0  # 允许的“额外重试”次数（0 表示只跑 1 次不重试，2 表示最多共跑 3 次）
    base_delay_sec: float = 0.0
    retryable_exceptions: tuple[type[BaseException], ...] = (Exception,)


@dataclass(frozen=True)
class NodeSpec:
    name: str
    fn: NodeFn
    deps: tuple[str, ...] = ()
    retry: RetryConfig = field(default_factory=RetryConfig)
    allow_failure: bool = False


@dataclass
class NodeResult:
    name: str
    status: NodeStatus
    attempts: int = 0
    output: Any = None
    error: BaseException | None = None


@dataclass
class WorkflowReport:
    results: dict[str, NodeResult]
    execution_order: list[str]
