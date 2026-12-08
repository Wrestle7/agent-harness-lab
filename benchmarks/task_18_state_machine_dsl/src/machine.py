"""层次有限状态机执行引擎。"""

from __future__ import annotations

from typing import Any

from src.hierarchy import ancestor_chain, compute_exit_and_enter_paths
from src.models import StateDef, TransitionDef


class StateMachine:
    def __init__(
        self,
        *,
        states: list[StateDef],
        transitions: list[TransitionDef],
        initial: str,
        context: dict[str, Any] | None = None,
    ) -> None:
        self._states: dict[str, StateDef] = {s.name: s for s in states}
        if initial not in self._states:
            raise ValueError(f"Unknown initial state: {initial}")
        self._transitions = list(transitions)
        self.current = initial
        self.context: dict[str, Any] = dict(context or {})

    def _find_transition(self, event: str) -> TransitionDef | None:
        for tr in self._transitions:
            if tr.source == self.current and tr.event == event:
                return tr
        return None

    def send(self, event: str) -> bool:
        """发送事件尝试触发状态转移，成功返回 True，未匹配或 Guard 拒绝返回 False。"""
        tr = self._find_transition(event)
        if tr is None:
            return False

        exit_path, enter_path = compute_exit_and_enter_paths(self._states, self.current, tr.target)
        for st_name in exit_path:
            hook = self._states[st_name].on_exit
            if hook is not None:
                hook(self.context)

        if tr.guard is not None and not tr.guard(self.context):
            return False

        if tr.action is not None:
            tr.action(self.context)

        self.current = tr.target
        for st_name in enter_path:
            hook = self._states[st_name].on_enter
            if hook is not None:
                hook(self.context)
        return True
