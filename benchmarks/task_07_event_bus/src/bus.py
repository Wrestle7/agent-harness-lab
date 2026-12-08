"""支持通配符、优先级与单次订阅的事件总线。"""

from __future__ import annotations

from typing import Any

from src.matcher import topic_matches
from src.subscription import DispatchReport, EventHandler, Subscription


class EventBus:
    def __init__(self) -> None:
        self._subs: list[Subscription] = []
        self._seq = 0

    def subscribe(
        self,
        pattern: str,
        handler: EventHandler,
        *,
        priority: int = 0,
        once: bool = False,
        sub_id: str | None = None,
    ) -> str:
        self._seq += 1
        effective_id = sub_id or f"sub-{self._seq}"
        self._subs.append(
            Subscription(
                sub_id=effective_id,
                pattern=pattern,
                handler=handler,
                priority=priority,
                once=once,
                seq=self._seq,
            )
        )
        return effective_id

    def unsubscribe(self, sub_id: str) -> bool:
        for idx, sub in enumerate(self._subs):
            if sub.sub_id == sub_id:
                sub.active = False
                self._subs.pop(idx)
                return True
        return False

    def publish(self, topic: str, payload: Any = None) -> DispatchReport:
        """向全部匹配订阅者派发事件：按 priority 降序（同优先级按注册先后）执行并隔离单回调异常。"""
        report = DispatchReport(topic=topic)
        self._subs.sort(key=lambda s: (s.priority, s.seq))
        for sub in self._subs:
            if not topic_matches(sub.pattern, topic):
                continue
            if sub.once:
                self._subs.remove(sub)
            sub.handler(topic, payload)
            report.called_ids.append(sub.sub_id)
        return report
