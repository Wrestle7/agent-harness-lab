"""事件订阅元数据与派发结果契约。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


EventHandler = Callable[[str, Any], None]


@dataclass
class Subscription:
    sub_id: str
    pattern: str
    handler: EventHandler
    priority: int = 0
    once: bool = False
    seq: int = 0
    active: bool = True


@dataclass
class DispatchReport:
    topic: str
    called_ids: list[str] = field(default_factory=list)
    errors: dict[str, Exception] = field(default_factory=dict)
