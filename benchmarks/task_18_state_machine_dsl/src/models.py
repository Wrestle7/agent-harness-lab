"""层次状态机状态、转移与回调模型。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


GuardFn = Callable[[dict[str, Any]], bool]
HookFn = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class StateDef:
    name: str
    parent: str | None = None
    on_enter: HookFn | None = None
    on_exit: HookFn | None = None


@dataclass(frozen=True)
class TransitionDef:
    source: str
    event: str
    target: str
    guard: GuardFn | None = None
    action: HookFn | None = None
